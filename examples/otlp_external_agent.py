"""An external agent reporting to Aelio over plain OTLP/HTTP — observation only.

    python examples/otlp_external_agent.py --endpoint http://127.0.0.1:8787
    python examples/otlp_external_agent.py --write examples/fixtures/external_agent_trace.json

Standard library only, so the same span shapes work from any language's
OpenTelemetry SDK. Aelio *observes* this agent: it assembles runs, graphs,
variants and metrics from what is reported, but it does not route, gate or
fall back for it. For orchestration (workflow routing, policy enforcement at
dispatch, fallback) see `runtime_integration.py`.

What the enriched attributes buy you:
  aelio.run_id / aelio.task_id / aelio.session_id   explicit identity (else trace-based)
  aelio.operation_id + aelio.model_turn_id          which model turn dispatched a tool
  aelio.tool_batch_id                               tools dispatched together by one turn
  aelio.consumes                                    explicit data dependencies
  aelio.run.status                                  an explicit end marker
Leave any of them out and the run is still shown, with the missing evidence
listed as a reason instead of being guessed.
"""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
import urllib.request


def attr(k, v):
    if isinstance(v, bool):
        return {"key": k, "value": {"boolValue": v}}
    if isinstance(v, int):
        return {"key": k, "value": {"intValue": str(v)}}
    if isinstance(v, (list, dict)):
        return {"key": k, "value": {"stringValue": json.dumps(v)}}
    return {"key": k, "value": {"stringValue": str(v)}}


def build(run: str, task: str, session: str) -> dict:
    trace = secrets.token_hex(16)
    t = time.time_ns()
    ms = 1_000_000
    ident = {"aelio.run_id": run, "aelio.task_id": task, "aelio.session_id": session}

    def span(sid, name, start, end, attrs, parent=None, error=None):
        s = {"traceId": trace, "spanId": sid, "name": name,
             "startTimeUnixNano": str(t + start * ms), "endTimeUnixNano": str(t + end * ms),
             "attributes": [attr(k, v) for k, v in {**ident, **attrs}.items()]}
        if parent:
            s["parentSpanId"] = parent
        if error:
            s["status"] = {"code": 2, "message": error}
        return s

    root, m1, m2 = secrets.token_hex(8), secrets.token_hex(8), secrets.token_hex(8)
    t_a, t_b = secrets.token_hex(8), secrets.token_hex(8)
    spans = [
        span(root, "invoke_agent support-bot", 0, 420,
             {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": "support-bot",
              "aelio.family": "order_status", "aelio.objective": "answer an order question",
              "aelio.run.status": "completed", "aelio.run.completion_reason": "final_answer"}),
        span(m1, "chat gpt-4o-mini", 5, 120,
             {"gen_ai.operation.name": "chat", "gen_ai.request.model": "gpt-4o-mini",
              "gen_ai.usage.input_tokens": 412, "gen_ai.usage.output_tokens": 38,
              "aelio.operation_id": "turn-1"}, parent=root),
        # one model turn dispatching two tools together: a batch
        span(t_a, "execute_tool lookup_order", 125, 210,
             {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "lookup_order",
              "aelio.operation_id": "op-lookup", "aelio.model_turn_id": "turn-1",
              "aelio.tool_batch_id": "turn-1", "aelio.consumes": ["turn-1"]}, parent=root),
        span(t_b, "execute_tool get_shipping", 126, 260,
             {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "get_shipping",
              "aelio.operation_id": "op-ship", "aelio.model_turn_id": "turn-1",
              "aelio.tool_batch_id": "turn-1", "aelio.consumes": ["turn-1"]}, parent=root),
        span(m2, "chat gpt-4o-mini", 265, 415,
             {"gen_ai.operation.name": "chat", "gen_ai.request.model": "gpt-4o-mini",
              "gen_ai.usage.input_tokens": 655, "gen_ai.usage.output_tokens": 71,
              "aelio.operation_id": "turn-2",
              "aelio.consumes": ["op-lookup", "op-ship"]}, parent=root),
    ]
    return {"resourceSpans": [{
        "resource": {"attributes": [attr("service.name", "support-bot"),
                                    attr("aelio.agent.id", "support-bot"),
                                    attr("aelio.deployment.id", "support-bot@2026-10")]},
        "scopeSpans": [{"scope": {"name": "support-bot"}, "spans": spans}]}]}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--endpoint", default="http://127.0.0.1:8787")
    p.add_argument("--token", help="intake token, if the server requires one")
    p.add_argument("--write", metavar="FILE", help="write the OTLP JSON instead of sending")
    p.add_argument("--run", default=f"ext-{secrets.token_hex(4)}")
    a = p.parse_args()
    doc = build(a.run, f"{a.run}-task", f"{a.run}-session")
    if a.write:
        with open(a.write, "w") as f:
            json.dump(doc, f, indent=1)
        print(f"wrote {a.write}; import it from Connections → Import file")
        return 0
    req = urllib.request.Request(a.endpoint.rstrip("/") + "/v1/traces",
                                 data=json.dumps(doc).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    if a.token:
        req.add_header("Authorization", f"Bearer {a.token}")
    with urllib.request.urlopen(req, timeout=10) as r:
        out = json.load(r)
    print(json.dumps(out.get("aelio", out)))
    print(f"run: {a.endpoint.rstrip('/')}/app/runs/otlp:{a.run}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
