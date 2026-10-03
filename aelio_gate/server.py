"""A real MCP server: sit between a harness and its tool server, over stdio.

    harness  <--stdio-->  aelio-gate  <--stdio-->  upstream MCP server

Every JSON-RPC message is relayed verbatim except the two that matter:

  * `tools/list` — the upstream's answer is filtered on the way back, so tools
    whose preconditions are unmet never reach the model's schema.
  * `tools/call` — checked before it is forwarded. A blocked call never
    reaches the tool server; the harness gets a structured, recoverable error
    as the tool result.

Dropping this in is one line of MCP config: point the harness at
`aelio-gate --spec rules.yaml -- <the command it used to run>`.
"""
from __future__ import annotations

import json
import secrets
import subprocess
import sys
import threading
import time
from typing import IO

from aelio.constraints import Rule

from .gate import Gate


#: Where a harness may hand us the id of the conversation a call belongs to.
#: MCP puts caller-defined data in `params._meta`, and namespaces its keys.
DEFAULT_META_KEY = "aelio/session"
#: Optional correlation: the run a call belongs to, and its W3C trace context.
RUN_META_KEY = "aelio/run"
#: The task a call belongs to (prerequisite scope); defaults to the conversation.
TASK_META_KEY = "aelio/task"
TRACEPARENT_META_KEY = "traceparent"


def _trace_id(meta: dict) -> str | None:
    tp = meta.get(TRACEPARENT_META_KEY) if isinstance(meta, dict) else None
    parts = str(tp or "").split("-")
    if len(parts) == 4 and len(parts[1]) == 32:
        return parts[1].lower()
    return None


def _error_result(mid, payload: dict) -> dict:
    """A blocked call, returned as a tool result the model can read and act on
    rather than a JSON-RPC error the harness would treat as a crash."""
    return {"jsonrpc": "2.0", "id": mid, "result": {
        "isError": True,
        "content": [{"type": "text", "text": json.dumps(payload)}]}}


class StdioGateServer:
    """Relay MCP traffic, enforcing rules per *conversation*.

    Scoping is the subtle part. Rule state — has `verify_eligibility` run, how
    many times in a row has this tool been called — describes one conversation
    and is wrong applied to the next. But `tools/call` carries no conversation
    id of its own, so the id has to come from somewhere:

      1. `params._meta["aelio/session"]`, when the harness passes one. Correct,
         and the only option that stays correct when conversations interleave.
      2. Otherwise a process-scoped id that is rotated on every MCP
         `initialize`, so at least a new client session starts clean.

    Under (2), two conversations inside one MCP session share state, and the
    gate says so at startup rather than quietly under-enforcing. Pass
    `require_session=True` to refuse calls that carry no conversation id — the
    setting for a deployment that has to be able to prove enforcement held.
    """

    def __init__(self, gate: Gate, upstream_cmd: list[str], session_id: str = "mcp",
                 log: IO[str] | None = None, meta_key: str = DEFAULT_META_KEY,
                 require_session: bool = False, observe: bool = False,
                 export_url: str | None = None):
        self.gate = gate
        self.observe = observe
        self.export_url = export_url
        self.unscoped: list[dict] = []       # refused calls that carried no conversation id
        self.session_id = session_id
        self.meta_key = meta_key
        self.require_session = require_session
        self.cmd = upstream_cmd
        self.log = log
        self._pending_list: dict = {}        # tools/list request id -> session
        self._lock = threading.Lock()
        self._epoch = 0                      # bumped on each MCP initialize
        self.saw_explicit_session = False
        self.proc: subprocess.Popen | None = None
        self.blocked = 0
        self.allowed = 0
        self.would_withhold: list[dict] = []
        self.outcomes: list[dict] = []

    # --------------------------------------------------------- session scope

    @property
    def _fallback_session(self) -> str:
        """The process-scoped id, distinct per MCP `initialize`."""
        return self.session_id if self._epoch == 0 else f"{self.session_id}#{self._epoch}"

    def session_for(self, params: dict) -> str | None:
        """The conversation this message belongs to, or None if unknowable."""
        meta = params.get("_meta")
        if isinstance(meta, dict):
            sid = meta.get(self.meta_key)
            if isinstance(sid, (str, int)) and str(sid):
                self.saw_explicit_session = True
                return str(sid)
        return None if self.require_session else self._fallback_session

    # ------------------------------------------------------------- plumbing

    def _note(self, msg: str) -> None:
        if self.log:
            self.log.write(f"[aelio-gate] {msg}\n")
            self.log.flush()

    @staticmethod
    def _send(stream: IO[str], msg: dict) -> None:
        stream.write(json.dumps(msg) + "\n")
        stream.flush()

    # ------------------------------------------------------ message handling

    def on_client_message(self, msg: dict) -> dict | None:
        """Returns a response to answer directly, or None to forward upstream."""
        method = msg.get("method")
        params = msg.get("params") or {}

        if method == "initialize":
            # A fresh MCP handshake is unambiguously a fresh client session, so
            # nothing the previous one established may satisfy a rule now.
            with self._lock:
                self._epoch += 1
            self.gate.reset_session(self._fallback_session)
            self._note(f"initialize · enforcement state reset "
                       f"(session {self._fallback_session})")
            return None

        if method == "tools/list" and msg.get("id") is not None:
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            with self._lock:
                self._pending_list[msg["id"]] = (self.session_for(params),
                                                 meta.get(TASK_META_KEY))
            return None
        if method != "tools/call":
            return None

        tool = params.get("name", "")
        args = params.get("arguments") or {}
        sid = self.session_for(params)
        if sid is None:
            # require_session: refusing is the whole point — an allow we cannot
            # scope to a conversation is an allow we cannot stand behind.
            self.blocked += 1
            self._note(f"BLOCK {tool} · no conversation id in params._meta"
                       f"[{self.meta_key!r}] and --require-session is set")
            self.unscoped.append({"ts": time.time_ns(), "session": "", "tool": tool,
                                  "verdict": "block", "rule": "AELIO-SESSION",
                                  "message": "no conversation id supplied",
                                  "trace_id": _trace_id(params.get("_meta") or {}),
                                  "run_id": None})
            return _error_result(msg.get("id"), {
                "error": "constraint_violation", "rule": "AELIO-SESSION",
                "message": (f"no conversation id supplied; pass one as "
                            f"params._meta[{self.meta_key!r}]"),
                "recoverable": False, "suggestion": None})

        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        run = meta.get(RUN_META_KEY)
        task = meta.get(TASK_META_KEY)
        decision = self.gate.check_call(sid, tool, args, trace_id=_trace_id(meta),
                                        run_id=str(run) if run else None,
                                        task_id=str(task) if task else None)
        if not decision.blocked:
            return None                       # allowed: forward, record on success
        if self.observe:
            # observe mode: the decision is recorded as what enforcement would
            # have done, and the call goes through unchanged
            s = self.gate.session(sid)
            with s.lock:
                s.decisions[-1]["verdict"] = "would_block"
            self._note(f"OBSERVE {tool} · would block: {decision.rule_id}")
            return None
        self.blocked += 1
        self._note(f"BLOCK {tool} · {decision.rule_id}: {decision.message}")
        return _error_result(msg.get("id"), decision.error_payload())

    def on_upstream_message(self, msg: dict, inflight: dict) -> dict:
        """Filter tools/list results; record tool calls that succeeded."""
        mid = msg.get("id")
        if mid is not None:
            with self._lock:
                was_list = mid in self._pending_list
                list_sid, list_task = self._pending_list.pop(mid, (None, None))
            if was_list and isinstance(msg.get("result"), dict):
                tools = msg["result"].get("tools") or []
                names = [t.get("name", "") for t in tools if isinstance(t, dict)]
                sid = list_sid or self._fallback_session
                if self.observe:
                    # observation never edits what the agent is offered: the full
                    # upstream inventory (order, schemas, metadata, cursor) passes
                    would = self.gate.would_withhold(sid, names, list_task)
                    self.would_withhold.append({"session": sid, "tools": would})
                    if would:
                        self._note(f"OBSERVE tools/list: would withhold {', '.join(would)}")
                    return msg
                # filtered for the conversation that asked, not for the process
                allowed = set(self.gate.filter_tools(sid, names, list_task))
                kept = [t for t in tools if isinstance(t, dict) and t.get("name") in allowed]
                if len(kept) != len(tools):
                    withheld = sorted(set(names) - allowed)
                    self._note(f"tools/list: {len(kept)}/{len(tools)} offered "
                               f"(withheld: {', '.join(withheld)})")
                msg["result"]["tools"] = kept
            call = inflight.pop(mid, None)
            if call:
                # recorded against the session the call was *checked* against,
                # so a check and its record can never disagree
                sid, tool, args, task, run, trace = (tuple(call) + (None,) * 6)[:6]
                outcome = self.gate.record_result(sid, tool, args, msg, task_id=task,
                                                  run_id=run, trace_id=trace)
                self.outcomes.append({"tool": tool, "outcome": outcome})
                if "result" in msg:
                    self.allowed += 1
        return msg

    # ------------------------------------------------------------- the loop

    def run(self, stdin: IO[str] | None = None, stdout: IO[str] | None = None) -> int:
        stdin = stdin or sys.stdin
        stdout = stdout or sys.stdout
        self.proc = subprocess.Popen(
            self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, bufsize=1)
        assert self.proc.stdin and self.proc.stdout
        inflight: dict = {}      # request id -> (session, tool, args) awaiting result
        self._note(f"proxying {' '.join(self.cmd)} · {len(self.gate.rules)} rules · "
                   f"{'observe' if self.observe else 'enforce'} · facts "
                   f"{'durable at ' + self.gate.facts.path if self.gate.facts.durable else 'in memory (no restart continuity)'}")
        for cap in self.gate.capabilities():
            self._note(f"rule {cap['rule']}: {cap['meaning']}")
        if self.require_session:
            self._note(f"conversation scope: required · "
                       f"params._meta[{self.meta_key!r}]")
        else:
            self._note(
                f"conversation scope: params._meta[{self.meta_key!r}] when the "
                f"harness sends it, else one id per MCP session. Without it, "
                f"sequence rules do not reset between conversations inside a "
                f"session — pass --require-session to refuse unscoped calls.")

        def pump_upstream():
            for line in self.proc.stdout:            # type: ignore[union-attr]
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    stdout.write(line + "\n")
                    stdout.flush()
                    continue
                self._send(stdout, self.on_upstream_message(msg, inflight))

        t = threading.Thread(target=pump_upstream, daemon=True)
        t.start()

        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            direct = self.on_client_message(msg)
            if direct is not None:
                self._send(stdout, direct)
                continue
            if msg.get("method") == "tools/call" and msg.get("id") is not None:
                p = msg.get("params") or {}
                meta = p.get("_meta") if isinstance(p.get("_meta"), dict) else {}
                inflight[msg["id"]] = (self.session_for(p) or self._fallback_session,
                                       p.get("name", ""), p.get("arguments") or {},
                                       meta.get(TASK_META_KEY), meta.get(RUN_META_KEY),
                                       _trace_id(meta))
            self._send(self.proc.stdin, msg)         # type: ignore[arg-type]

        try:
            self.proc.stdin.close()                  # type: ignore[union-attr]
            self.proc.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            self.proc.kill()
        t.join(timeout=2)
        self._note(f"closed · {self.allowed} allowed, {self.blocked} blocked")
        if self.export_url:
            self.export()
        return 0

    def decisions_document(self) -> dict:
        """Every decision (including refused unscoped calls) as one OTLP document."""
        doc = self.gate.decisions_otlp()
        spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
        spans += [self.gate._span(rec) for rec in self.unscoped]
        for sp in spans:
            sp.setdefault("traceId", secrets.token_hex(16))
            sp.setdefault("spanId", secrets.token_hex(8))
            if self.observe:
                sp["attributes"].append({"key": "aelio.gate.mode",
                                         "value": {"stringValue": "observe"}})
        return doc

    def export(self) -> bool:
        """POST decisions to an OTLP/HTTP traces endpoint. Failure never breaks the relay."""
        import urllib.request
        body = json.dumps(self.decisions_document()).encode()
        req = urllib.request.Request(self.export_url, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                self._note(f"exported decisions to {self.export_url} (HTTP {r.status})")
                return True
        except OSError as e:
            self._note(f"decision export failed: {e}")
            return False


def main(argv: list[str] | None = None) -> int:
    import argparse

    from aelio.constraints import SpecError, load_spec_file

    p = argparse.ArgumentParser(
        prog="aelio-gate",
        description="Enforce constraints on an MCP tool server, at dispatch.")
    p.add_argument("--spec", required=True, help="constraints YAML")
    p.add_argument("--session", default="mcp",
                   help="fallback session id, used when the harness sends none")
    p.add_argument("--session-meta-key", default=DEFAULT_META_KEY,
                   help=f"params._meta key holding the conversation id "
                        f"(default: {DEFAULT_META_KEY})")
    p.add_argument("--require-session", action="store_true",
                   help="refuse tool calls that carry no conversation id, "
                        "instead of falling back to a session-wide one")
    p.add_argument("--observe", action="store_true",
                   help="record what would be blocked, but forward every call")
    p.add_argument("--export", metavar="URL",
                   help="on exit, POST decisions as OTLP JSON to this traces endpoint "
                        "(e.g. http://127.0.0.1:8787/v1/traces)")
    p.add_argument("--facts", metavar="PATH", default=":memory:",
                   help="SQLite file for prerequisite facts and receipts (restart "
                        "continuity); default keeps them in memory")
    p.add_argument("--quiet", action="store_true", help="no diagnostics on stderr")
    p.add_argument("upstream", nargs=argparse.REMAINDER,
                   help="-- command that runs the real MCP server")
    args = p.parse_args(argv)

    cmd = [a for a in args.upstream if a != "--"]
    if not cmd:
        p.error("give the upstream server command after --")
    try:
        rules: list[Rule] = load_spec_file(args.spec)
    except SpecError as e:
        print(f"error: constraint spec: {e}", file=sys.stderr)
        return 2
    from aelio.policycore import FactStore
    server = StdioGateServer(Gate(rules, FactStore(args.facts)), cmd, session_id=args.session,
                             log=None if args.quiet else sys.stderr,
                             meta_key=args.session_meta_key,
                             require_session=args.require_session,
                             observe=args.observe, export_url=args.export)
    return server.run()


if __name__ == "__main__":
    sys.exit(main())
