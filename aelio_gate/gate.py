from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field

from aelio.constraints import _OPS, _VALUE_RE, Rule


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

    def __init__(self, rules: list[Rule]):
        self.rules = rules
        self._sessions: dict[str, SessionState] = {}
        self._store_lock = threading.Lock()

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

    # ------------------------------------------------------------- pre-call

    def filter_tools(self, session_id: str, tools: list[str]) -> list[str]:
        """Remove tools whose sequence rules are unmet — the model never sees
        the option, the gentler intervention."""
        s = self.session(session_id)
        with s.lock:
            s.offered.update(tools)
            out = []
            for t in tools:
                if any(self._sequence_block(r, s, t) for r in self.rules):
                    continue
                out.append(t)
            return out

    def _sequence_block(self, r: Rule, s: SessionState, tool: str) -> bool:
        p = r.params
        if r.type == "precedence" and p["before"] == tool:
            return p["require"] not in s.sequence
        if r.type in ("prohibition", "not_succession") and p["never"] == tool:
            return p["after"] in s.sequence
        return False

    # ------------------------------------------------------------ post-call

    def check_call(self, session_id: str, tool: str, args: dict | None = None,
                   ts_ns: int | None = None, trace_id: str | None = None) -> Decision:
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
            d = self._decide(s, tool, args, ts)
            # How long the gate itself took. This is the first question every
            # technical evaluation asks, and Aelio is the only one who can
            # answer it — there is no upstream to blame for not knowing.
            latency_us = (time.perf_counter_ns() - t0) / 1000.0
            rec = self._decision_record(s, tool, d, ts)
            rec["trace_id"] = trace_id
            rec["latency_us"] = latency_us
            s.decisions.append(rec)
            return d

    def _decide(self, s: SessionState, tool: str, args: dict, ts: int) -> Decision:
        for r in self.rules:
            p = r.params
            if self._sequence_block(r, s, tool):
                if r.type == "precedence":
                    return Decision("block", r.id,
                                    f"{tool} requires {p['require']} earlier in this case.",
                                    f"Call {p['require']} first.")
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
                    ts_ns: int | None = None) -> None:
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
        return span

    def _inventory_span(self, s: SessionState) -> dict | None:
        """The tool surface this session was offered, as one span.

        Downstream this is what turns "4 of 12 tools never fired" from a guess
        into a measurement: the traces alone only ever show the tools that ran.
        """
        if not s.offered:
            return None
        ts = str(s.decisions[0]["ts"] if s.decisions else _now_ns())
        return {
            "name": "aelio.gate.inventory",
            "startTimeUnixNano": ts, "endTimeUnixNano": ts,
            "attributes": [
                {"key": "aelio.gate.tools_offered",
                 "value": {"stringValue": json.dumps(sorted(s.offered))}},
                {"key": "session.id", "value": {"stringValue": s.session_id}},
            ],
        }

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
