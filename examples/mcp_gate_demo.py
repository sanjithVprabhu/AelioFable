"""Policy enforcement at an MCP tool server, with the decisions on the run graph.

    aelio serve --workspace ./out/workspace --demo          # in another terminal
    python examples/mcp_gate_demo.py --endpoint http://127.0.0.1:8787

A tiny harness talks MCP (JSON-RPC over stdio) to `aelio-gate`, which sits in
front of a fake refund tool server (examples/fake_mcp_server.py). Rules come from
examples/mcp_refund_rules.yaml. Two conversations are played:

  enforce   issue_refund before verify_eligibility is blocked and never reaches
            the tool server; after verification the refund goes through. A call
            with no conversation id is refused (--require-session).
  observe   the same premature refund is recorded as `would_block` and executes.

The harness reports its runs over OTLP and the gate exports its decisions to
the same endpoint, carrying the run id and W3C trace context the harness put in
`params._meta`, so each decision lands on the run it governed.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FAKE_SERVER = os.path.join(HERE, "fake_mcp_server.py")
RULES = os.path.join(HERE, "mcp_refund_rules.yaml")


def attr(k, v):
    return {"key": k, "value": {"intValue": str(v)} if isinstance(v, int) and not
            isinstance(v, bool) else {"stringValue": str(v)}}


class Conversation:
    def __init__(self, gate, session: str, run: str):
        self.gate, self.session, self.run = gate, session, run
        self.trace = secrets.token_hex(16)
        self.root = secrets.token_hex(8)
        self.t0 = time.time_ns()
        self.spans: list[dict] = []
        self.outcomes: list[tuple[str, str]] = []

    def call(self, tool: str, args: dict, scoped: bool = True) -> dict:
        meta = {"aelio/session": self.session, "aelio/run": self.run,
                "traceparent": f"00-{self.trace}-{self.root}-01"} if scoped else {}
        start = time.time_ns()
        res = self.gate.rpc("tools/call", {"name": tool, "arguments": args, "_meta": meta})
        end = time.time_ns()
        result = res.get("result") or {}
        refused = bool(result.get("isError"))
        self.outcomes.append((tool, "refused by gate" if refused else "executed"))
        if not refused and scoped:
            self.spans.append({
                "traceId": self.trace, "spanId": secrets.token_hex(8),
                "parentSpanId": self.root, "name": f"execute_tool {tool}",
                "startTimeUnixNano": str(start), "endTimeUnixNano": str(max(end, start + 1)),
                "attributes": [attr("gen_ai.operation.name", "execute_tool"),
                               attr("gen_ai.tool.name", tool),
                               attr("aelio.run_id", self.run),
                               attr("aelio.session_id", self.session)]})
        return res

    def document(self) -> dict:
        root = {"traceId": self.trace, "spanId": self.root, "name": "invoke_agent refund-bot",
                "startTimeUnixNano": str(self.t0), "endTimeUnixNano": str(time.time_ns()),
                "attributes": [attr("gen_ai.operation.name", "invoke_agent"),
                               attr("aelio.run_id", self.run), attr("aelio.task_id", self.run),
                               attr("aelio.session_id", self.session),
                               attr("aelio.family", "refund_eligibility"),
                               attr("aelio.run.status", "completed")]}
        return {"resourceSpans": [{"resource": {"attributes": [
            attr("service.name", "mcp-refund-bot")]},
            "scopeSpans": [{"scope": {"name": "mcp-demo"}, "spans": [root] + self.spans}]}]}


class Gate:
    def __init__(self, endpoint: str, observe: bool):
        cmd = [sys.executable, "-m", "aelio_gate.server", "--spec", RULES, "--require-session",
               "--export", endpoint.rstrip("/") + "/v1/traces"]
        if observe:
            cmd.append("--observe")
        cmd += ["--", sys.executable, FAKE_SERVER]
        env = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, bufsize=1, env=env)
        self.mid = 0
        self.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                "clientInfo": {"name": "mcp-demo", "version": "1"}})

    def rpc(self, method: str, params: dict) -> dict:
        self.mid += 1
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.mid, "method": method,
                                          "params": params}) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def close(self) -> str:
        self.proc.stdin.close()
        self.proc.wait(timeout=15)
        return self.proc.stderr.read()


def post(endpoint: str, doc: dict) -> dict:
    req = urllib.request.Request(endpoint.rstrip("/") + "/v1/traces",
                                 data=json.dumps(doc).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def play(endpoint: str, observe: bool) -> Conversation:
    mode = "observe" if observe else "enforce"
    tag = secrets.token_hex(3)
    gate = Gate(endpoint, observe)
    conv = Conversation(gate, f"mcp-{mode}-{tag}", f"mcp-{mode}-{tag}")
    conv.call("lookup_order", {"order_id": "ord_9"})
    conv.call("issue_refund", {"order_id": "ord_9"})          # before verification
    if not observe:
        conv.call("verify_eligibility", {"order_id": "ord_9"})
        conv.call("issue_refund", {"order_id": "ord_9"})
        conv.call("issue_refund", {"order_id": "ord_9"}, scoped=False)   # no conversation id
    conv.call("close_ticket", {})
    post(endpoint, conv.document())
    log = gate.close()
    print(f"\n== {mode} ==")
    for tool, what in conv.outcomes:
        print(f"  {tool:<20} {what}")
    for line in log.splitlines():
        if "BLOCK" in line or "OBSERVE" in line or "export" in line:
            print("  gate:", line.replace("[aelio-gate] ", ""))
    print(f"  run: {endpoint.rstrip('/')}/app/runs/otlp:{conv.run}")
    return conv


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--endpoint", default="http://127.0.0.1:8787")
    a = p.parse_args()
    play(a.endpoint, observe=False)
    play(a.endpoint, observe=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
