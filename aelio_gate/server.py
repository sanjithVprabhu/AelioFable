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
import subprocess
import sys
import threading
from typing import IO

from aelio.constraints import Rule

from .gate import Gate


class StdioGateServer:
    def __init__(self, gate: Gate, upstream_cmd: list[str], session_id: str = "mcp",
                 log: IO[str] | None = None):
        self.gate = gate
        self.session_id = session_id
        self.cmd = upstream_cmd
        self.log = log
        self._pending_list: set = set()      # request ids awaiting tools/list results
        self._lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.blocked = 0
        self.allowed = 0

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
        if method == "tools/list" and msg.get("id") is not None:
            with self._lock:
                self._pending_list.add(msg["id"])
            return None
        if method != "tools/call":
            return None

        params = msg.get("params") or {}
        tool = params.get("name", "")
        args = params.get("arguments") or {}
        decision = self.gate.check_call(self.session_id, tool, args)
        if not decision.blocked:
            return None                       # allowed: forward, record on success
        self.blocked += 1
        self._note(f"BLOCK {tool} · {decision.rule_id}: {decision.message}")
        return {"jsonrpc": "2.0", "id": msg.get("id"), "result": {
            "isError": True,
            "content": [{"type": "text",
                         "text": json.dumps(decision.error_payload())}]}}

    def on_upstream_message(self, msg: dict, inflight: dict) -> dict:
        """Filter tools/list results; record tool calls that succeeded."""
        mid = msg.get("id")
        if mid is not None:
            with self._lock:
                was_list = mid in self._pending_list
                self._pending_list.discard(mid)
            if was_list and isinstance(msg.get("result"), dict):
                tools = msg["result"].get("tools") or []
                names = [t.get("name", "") for t in tools]
                allowed = set(self.gate.filter_tools(self.session_id, names))
                kept = [t for t in tools if t.get("name") in allowed]
                if len(kept) != len(tools):
                    withheld = sorted(set(names) - allowed)
                    self._note(f"tools/list: {len(kept)}/{len(tools)} offered "
                               f"(withheld: {', '.join(withheld)})")
                msg["result"]["tools"] = kept
            call = inflight.pop(mid, None)
            if call and "result" in msg:
                tool, args = call
                self.gate.record_tool(self.session_id, tool, args)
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
        inflight: dict = {}      # request id -> (tool, args) awaiting its result
        self._note(f"proxying {' '.join(self.cmd)} · {len(self.gate.rules)} rules")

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
                inflight[msg["id"]] = (p.get("name", ""), p.get("arguments") or {})
            self._send(self.proc.stdin, msg)         # type: ignore[arg-type]

        try:
            self.proc.stdin.close()                  # type: ignore[union-attr]
            self.proc.wait(timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            self.proc.kill()
        t.join(timeout=2)
        self._note(f"closed · {self.allowed} allowed, {self.blocked} blocked")
        return 0


def main(argv: list[str] | None = None) -> int:
    import argparse

    from aelio.constraints import SpecError, load_spec_file

    p = argparse.ArgumentParser(
        prog="aelio-gate",
        description="Enforce constraints on an MCP tool server, at dispatch.")
    p.add_argument("--spec", required=True, help="constraints YAML")
    p.add_argument("--session", default="mcp", help="session id for gate state")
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
    server = StdioGateServer(Gate(rules), cmd, session_id=args.session,
                             log=None if args.quiet else sys.stderr)
    return server.run()


if __name__ == "__main__":
    sys.exit(main())
