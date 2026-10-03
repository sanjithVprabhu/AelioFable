from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field

from aelio.constraints import _OPS, _VALUE_RE, Rule
from aelio.policycore import (FactStore, evaluate_rule, mcp_completed, mcp_structured,
                              normalize_resource, predicate_passes)

#: Scope used when a legacy precedence rule declares no resource argument. It is
#: an explicit "whole task" scope, labelled as such, never a missing-value wildcard.
TASK_SCOPE = "task:*"

GUARANTEES = {
    "verified_scoped": "business predicate checked on a structured result, scoped to the "
                       "same task and resource",
    "completed_scoped": "prerequisite completed without error for the same task and resource; "
                        "no business predicate is checked",
    "completed_in_task": "legacy session-order rule: prerequisite completed without error "
                         "earlier in the task; not verified authorization for a resource",
}


def translate(rule: Rule) -> dict | None:
    """Explicit compatibility translation of a legacy precedence rule to the shared form."""
    if rule.type != "precedence":
        return None
    p = rule.params
    arg = p.get("resource")
    success = p.get("success")
    guarantee = "verified_scoped" if (arg and success) else \
        "completed_scoped" if arg else "completed_in_task"
    # A fact is valid only for the rule definition it was checked against: any edit
    # to what the rule requires makes earlier facts unable to authorize.
    meaning = json.dumps({"require": p["require"], "before": p["before"], "resource": arg,
                          "resource_kind": p.get("resource_kind"), "success": success},
                         sort_keys=True, default=str)
    version = hashlib.sha256(meaning.encode()).hexdigest()[:12]
    return {"type": "requires_predicate", "tool": p["before"], "rule_id": rule.id,
            "rule_version": f"{rule.id}@{version}",
            "predicate": f"{p['require']}:{'success' if success else 'completed'}",
            "max_age_s": p.get("max_age_s"), "require_tool": p["require"],
            "resource_arg": arg, "resource_kind": p.get("resource_kind") or arg,
            "success": success, "guarantee": guarantee}


@dataclass
class SessionState:
    session_id: str
    sequence: list[str] = field(default_factory=list)          # tool activities so far
    facts: dict[str, tuple[float, int]] = field(default_factory=dict)  # name -> (value, ts_ns)
    fact_ts: dict[str, int] = field(default_factory=dict)      # tool -> last-run ts_ns
    tokens: int = 0
    # Every tool the upstream server ever offered this session, withheld or
    # not. The gate is the only component that sees the full inventory, so it
    # is the only one that can tell you which tools never fire.
    offered: set[str] = field(default_factory=set)
    # Observe mode: tools enforcement would have withheld from a listing.
    would_withhold: set[str] = field(default_factory=set)
    decisions: list[dict] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def consecutive_run(self, tool: str) -> int:
        n = 0
        for a in reversed(self.sequence):
            if a != tool:
                break
            n += 1
        return n


@dataclass
class Decision:
    verdict: str                 # allow | warn | block
    rule_id: str | None = None
    message: str | None = None
    suggestion: str | None = None

    @property
    def blocked(self) -> bool:
        return self.verdict == "block"

    def error_payload(self) -> dict:
        """The structured, recoverable error returned to the model on a block."""
        return {"error": "constraint_violation", "rule": self.rule_id,
                "message": self.message, "recoverable": True,
                "suggestion": self.suggestion}


def _now_ns() -> int:
    return time.time_ns()


class Gate:
    """Holds per-session state and applies constraint rules at dispatch time."""

    def __init__(self, rules: list[Rule], facts: FactStore | None = None,
                 schema_version: str | None = None):
        self.rules = rules
        self.facts = facts or FactStore(":memory:")
        self.schema_version = schema_version
        self.prereqs = [t for t in (translate(r) for r in rules) if t]
        self._sessions: dict[str, SessionState] = {}
        self._store_lock = threading.Lock()

    def capabilities(self) -> list[dict]:
        """What each prerequisite rule actually guarantees, and restart continuity."""
        return [{"rule": t["rule_id"], "tool": t["tool"], "requires": t["require_tool"],
                 "guarantee": t["guarantee"], "meaning": GUARANTEES[t["guarantee"]],
                 "restart_continuity": self.facts.durable} for t in self.prereqs]

    def _resource(self, t: dict, args: dict) -> str | None:
        if not t["resource_arg"]:
            return TASK_SCOPE
        return normalize_resource(t["resource_kind"], (args or {}).get(t["resource_arg"]))

    def _has_for(self, t: dict):
        return lambda task, resource, predicate, max_age_s: self.facts.has(
            task, resource, predicate, max_age_s, self.schema_version, t["rule_version"])

    def session(self, session_id: str) -> SessionState:
        with self._store_lock:
            if session_id not in self._sessions:
                self._sessions[session_id] = SessionState(session_id)
            return self._sessions[session_id]

    def reset_session(self, session_id: str) -> None:
        """Forget one session's enforcement state, keeping its audit record.

        Sequence, facts and token counts are what rules are evaluated against,
        so they must not outlive the conversation they describe: carrying them
        forward makes `verify_eligibility` performed for one customer satisfy a
        precedence rule for the next. The decisions already made stay — they
        are the audit trail, and an audit trail you can erase is not one.
        """
        s = self.session(session_id)
        with s.lock:
            s.sequence.clear()
            s.facts.clear()
            s.fact_ts.clear()
            s.tokens = 0
        self.facts.revoke(task_id=session_id, reason="session reset")

    # ------------------------------------------------------------- pre-call

    def filter_tools(self, session_id: str, tools: list[str],
                     task_id: str | None = None) -> list[str]:
        """Remove tools whose prerequisites are unmet anywhere in the task — the
        model never sees the option. A direct `tools/call` is still re-checked
        with its resource, so withholding is a convenience, not the control."""
        s = self.session(session_id)
        task = task_id or session_id
        with s.lock:
            s.offered.update(tools)
            return [t for t in tools if not self._withhold(s, task, t)]

    def would_withhold(self, session_id: str, tools: list[str],
                       task_id: str | None = None) -> list[str]:
        """Observe mode: what enforcement would withhold, without editing anything."""
        s = self.session(session_id)
        task = task_id or session_id
        with s.lock:
            s.offered.update(tools)
            would = [t for t in tools if self._withhold(s, task, t)]
            s.would_withhold.update(would)
            return would

    def _withhold(self, s: SessionState, task: str, tool: str) -> bool:
        for t in self.prereqs:
            if t["tool"] == tool and not self.facts.any_for_task(task, t["predicate"],
                                                                 t["rule_version"]):
                return True
        for r in self.rules:
            if r.type in ("prohibition", "not_succession") and r.params["never"] == tool \
                    and r.params["after"] in s.sequence:
                return True
        return False

    def _sequence_block(self, r: Rule, s: SessionState, tool: str) -> bool:
        p = r.params
        if r.type in ("prohibition", "not_succession") and p["never"] == tool:
            return p["after"] in s.sequence
        return False

    # ------------------------------------------------------------ post-call

    def check_call(self, session_id: str, tool: str, args: dict | None = None,
                   ts_ns: int | None = None, trace_id: str | None = None,
                   run_id: str | None = None, task_id: str | None = None) -> Decision:
        """Decide on one tool call.

        `trace_id` is the OTel trace the call is being made inside. Passing it
        lets the decision's audit span join that trace, so the decision lands
        on the same case as the tool calls it governed. Optional: the gate
        never depends on a tracing library.
        """
        s = self.session(session_id)
        args = args or {}
        ts = ts_ns if ts_ns is not None else _now_ns()
        with s.lock:
            t0 = time.perf_counter_ns()
            d = self._decide(s, tool, args, ts, task_id or session_id)
            # How long the gate itself took. This is the first question every
            # technical evaluation asks, and Aelio is the only one who can
            # answer it — there is no upstream to blame for not knowing.
            latency_us = (time.perf_counter_ns() - t0) / 1000.0
            rec = self._decision_record(s, tool, d, ts)
            rec["trace_id"] = trace_id
            rec["run_id"] = run_id
            rec["latency_us"] = latency_us
            s.decisions.append(rec)
            return d

    def _decide(self, s: SessionState, tool: str, args: dict, ts: int,
                task: str | None = None) -> Decision:
        for t in self.prereqs:
            if t["tool"] != tool:
                continue
            v = evaluate_rule(t, task_id=task, tool=tool, resource=self._resource(t, args),
                              calls_so_far=0, has_fact=self._has_for(t))
            if not v.ok:
                scope = (f" for {t['resource_arg']}={args.get(t['resource_arg'])!r}"
                         if t["resource_arg"] else "")
                why = (f"{tool} has no {t['resource_arg']} argument: the prerequisite "
                       f"cannot be checked" if v.unknown and t["resource_arg"] else
                       f"{tool} requires a successful {t['require_tool']}{scope} earlier in "
                       f"this task.")
                return Decision("block", t["rule_id"], why, f"Call {t['require_tool']} "
                                f"successfully{scope} first.")
        for r in self.rules:
            p = r.params
            if self._sequence_block(r, s, tool):
                return Decision("block", r.id,
                                f"{tool} must never follow {p['after']}.",
                                "This action is not available any more in this case.")
            if r.type == "value":
                m = _VALUE_RE.match(p["assert"])
                lhs, op, rhs = m.group(1), m.group(2), m.group(3)
                lt, la = lhs.split(".", 1)
                vals = dict(((f"{tool}.{k}", float(v)) for k, v in args.items()
                             if isinstance(v, (int, float)) and not isinstance(v, bool)))
                if lt == tool and f"{tool}.{la}" in vals:
                    rhs_val = vals.get(rhs, s.facts.get(rhs, (None, 0))[0])
                    if rhs_val is not None and not _OPS[op](vals[f"{tool}.{la}"], rhs_val):
                        return Decision("block", r.id,
                                        f"{p['assert']} violated "
                                        f"({vals[f'{tool}.{la}']} vs {rhs_val}).",
                                        "Adjust the arguments to satisfy the constraint.")
            if r.type == "freshness" and p["before"] == tool:
                src = p["fact"].split(".")[0]
                last = s.fact_ts.get(src)
                if last is None or ts - last > p["max_age"] * 1_000_000_000:
                    return Decision("block", r.id,
                                    f"{p['fact']} is stale or unread "
                                    f"(freshness {p['max_age']}s required before {tool}).",
                                    f"Call {src} again, then retry.")
            if r.type == "cost":
                if "per_case_tokens" in p and s.tokens > p["per_case_tokens"]:
                    return Decision("block", r.id,
                                    f"case token ceiling {p['per_case_tokens']:,} exceeded "
                                    f"({s.tokens:,} used).",
                                    "Summarise and finish, or escalate to a human.")
                if "max_tool_repeats" in p and s.consecutive_run(tool) >= p["max_tool_repeats"]:
                    return Decision("block", r.id,
                                    f"{tool} already ran {s.consecutive_run(tool)} times "
                                    "in a row.",
                                    "Try a different approach; repeating will not help.")
        return Decision("allow")

    # ------------------------------------------------------------ recording

    def record_tool(self, session_id: str, tool: str, args: dict | None = None,
                    ts_ns: int | None = None, task_id: str | None = None) -> None:
        """Legacy: a call completed without error (no result to check).

        Satisfies only prerequisites that declare no business predicate."""
        self._completed(session_id, tool, args, ts_ns)
        task = task_id or session_id
        for t in self.prereqs:
            if t["require_tool"] == tool and not t["success"]:
                self.facts.record(task, self._resource(t, args or {}), tool, t["predicate"],
                                  self.schema_version, t["rule_version"])

    def record_result(self, session_id: str, tool: str, args: dict | None, msg: dict,
                      task_id: str | None = None, run_id: str | None = None,
                      trace_id: str | None = None) -> str:
        """Record one upstream tools/call response. Returns the outcome class.

        Facts come only from completed calls (no RPC error, no `isError`), and,
        where a rule declares one, a structured result passing its predicate."""
        args = args or {}
        task = task_id or session_id
        completed = mcp_completed(msg)
        structured = mcp_structured(msg) if completed else None
        outcome = "rpc_error" if isinstance(msg, dict) and "error" in msg else \
            "is_error" if not completed else "completed"
        if completed:
            self._completed(session_id, tool, args, None)
        for t in self.prereqs:
            if t["require_tool"] != tool or not completed:
                continue
            resource = self._resource(t, args)
            if t["success"]:
                if structured is None:
                    outcome = "malformed_or_prose"
                    continue
                if not predicate_passes(t["success"], structured):
                    outcome = "business_false"
                    continue
            self.facts.record(task, resource, tool, t["predicate"], self.schema_version,
                              t["rule_version"], run_id, trace_id)
        self.facts.receipt(task, None, tool, outcome, run_id=run_id, trace_id=trace_id)
        return outcome

    def _completed(self, session_id, tool, args, ts_ns) -> None:
        s = self.session(session_id)
        ts = ts_ns if ts_ns is not None else _now_ns()
        with s.lock:
            s.sequence.append(tool)
            s.fact_ts[tool] = ts
            for k, v in (args or {}).items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    s.facts[f"{tool}.{k}"] = (float(v), ts)

    def record_llm(self, session_id: str, in_tokens: int, out_tokens: int) -> None:
        s = self.session(session_id)
        with s.lock:
            s.tokens += in_tokens + out_tokens

    def _decision_record(self, s: SessionState, tool: str, d: Decision, ts: int) -> dict:
        return {"ts": ts, "session": s.session_id, "tool": tool,
                "verdict": d.verdict, "rule": d.rule_id, "message": d.message,
                "latency_us": 0.0}

    @staticmethod
    def _span(rec: dict) -> dict:
        span = {
            "name": "aelio.gate.decision",
            "startTimeUnixNano": str(rec["ts"]), "endTimeUnixNano": str(rec["ts"]),
            "attributes": [
                {"key": "aelio.gate.verdict", "value": {"stringValue": rec["verdict"]}},
                {"key": "aelio.gate.rule", "value": {"stringValue": rec["rule"] or ""}},
                {"key": "aelio.gate.message", "value": {"stringValue": rec["message"] or ""}},
                {"key": "gen_ai.tool.name", "value": {"stringValue": rec["tool"]}},
                {"key": "session.id", "value": {"stringValue": rec["session"]}},
                {"key": "aelio.gate.latency_us",
                 "value": {"doubleValue": float(rec.get("latency_us") or 0.0)}},
            ],
        }
        if rec.get("trace_id"):
            span["traceId"] = rec["trace_id"]
        if rec.get("run_id"):
            span["attributes"] += [
                {"key": "aelio.run_id", "value": {"stringValue": rec["run_id"]}},
                {"key": "aelio.session_id", "value": {"stringValue": rec["session"]}}]
        return span

    def _inventory_span(self, s: SessionState) -> dict | None:
        """The tool surface this session was offered, as one span.

        Downstream this is what turns "4 of 12 tools never fired" from a guess
        into a measurement: the traces alone only ever show the tools that ran.
        """
        if not s.offered:
            return None
        ts = str(s.decisions[0]["ts"] if s.decisions else _now_ns())
        attrs = [{"key": "aelio.gate.tools_offered",
                  "value": {"stringValue": json.dumps(sorted(s.offered))}},
                 {"key": "session.id", "value": {"stringValue": s.session_id}}]
        if s.would_withhold:
            attrs.append({"key": "aelio.gate.tools_would_withhold",
                          "value": {"stringValue": json.dumps(sorted(s.would_withhold))}})
        return {"name": "aelio.gate.inventory", "startTimeUnixNano": ts,
                "endTimeUnixNano": ts, "attributes": attrs}

    def decision_spans(self, session_id: str) -> list[dict]:
        """Every gate decision as an OTel-shaped span — enforcement writes its
        own audit record — plus the tool inventory it was offered."""
        s = self.session(session_id)
        with s.lock:
            spans = [self._span(rec) for rec in s.decisions]
            inv = self._inventory_span(s)
        return spans + ([inv] if inv else [])

    def all_decision_spans(self) -> list[dict]:
        """Decision spans across every session held by this gate."""
        with self._store_lock:
            sessions = list(self._sessions)
        return [span for sid in sessions for span in self.decision_spans(sid)]

    def decisions_otlp(self) -> dict:
        """The audit record as one OTLP document, ready to POST to aelio
        intake so enforcement re-enters the analysis stream."""
        return {"resourceSpans": [{
            "resource": {"attributes": [
                {"key": "service.name", "value": {"stringValue": "aelio-gate"}}]},
            "scopeSpans": [{"scope": {"name": "aelio-gate"},
                            "spans": self.all_decision_spans()}],
        }]}
