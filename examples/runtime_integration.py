"""An agent integrated with Aelio's runtime boundary — orchestration, not just observation.

    python examples/runtime_integration.py --workspace ./out/runtime-example
    aelio serve --workspace ./out/runtime-example          # then open the printed run

Your agent loop is handed to `execute_or_fallback`. For each task Aelio:
  1. evaluates the family's workflow eligibility on the entry facts you supply
     (three-valued: an unknown fact never qualifies);
  2. runs the active, validated workflow if the task is eligible and allocated —
     your agent is then not called at all;
  3. otherwise, or when the workflow declines mid-way, calls your agent with the
     results it already has (`carry`), the remaining budget and the original task;
  4. sends every tool call — workflow steps and your agent's — through the same
     dispatcher, so policies can block a call before the tool function runs.

Contrast with `otlp_external_agent.py`, where Aelio only receives telemetry and
can neither route, block nor fall back.

The tools here are the demo shop's (a sandbox SQLite world); a real
integration registers its own tools in `aelio.tools.Registry`. The model is the
deterministic fixture model — swap `FixtureModel.call` for your LLM client and
emit the same `chat` span attributes.
"""
from __future__ import annotations

import argparse
import secrets
import sys

from aelio.demo.agent import FixtureModel
from aelio.outcomes import claims_for, render
from aelio.services import Services


def my_agent(svc: Services):
    """Your agent loop. `ctx` carries tracing, budget, task scope and the gate."""
    def agent(ctx, req: dict, carry: dict) -> dict:
        model = FixtureModel(ctx)
        products = carry.get("products")
        consumed = list(carry.get("ops", []))
        if products is None:
            turn = model.call("plan", consumed, 1, 1)
            out = svc.dispatcher.dispatch(
                ctx, "search_catalog",
                {"category": req["category"], "max_price": req["budget"]},
                model_turn_id=turn, batch_id=turn, consumes=[turn])
            if not out.ok:
                return {"result": None, "status": "failed",
                        "reason": f"search_catalog: {out.error}"}
            products = out.result
            consumed = [out.operation_id]
        model.call("answer", consumed, 2, 1)
        items = list(products or [])[:3]
        res = {"status": "recommendation" if items else "no_match",
               "product_ids": [p["id"] for p in items],
               "constraints_used": {k: req.get(k) for k in ("category", "budget", "features")},
               "clarification_fields": [], "claims": claims_for(items)}
        res["answer_text"] = render(res, {p["id"]: p for p in items})
        return {"result": res, "status": "completed", "reason": "final_answer"}
    return agent


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--workspace", default="./out/runtime-example")
    p.add_argument("--text", default="Recommend headphones under $150")
    a = p.parse_args()
    svc = Services(a.workspace, demo=True, latency_scale=0.0, job_workers=1)
    try:
        req = {"intent": "recommend", "category": "headphones", "budget": 150.0,
               "features": [], "customer_id": "cust_ada"}
        has_prefs = svc.world.conn().execute(
            "SELECT preferences IS NOT NULL AND preferences != 'null' FROM customers "
            "WHERE customer_id=?", (req["customer_id"],)).fetchone()
        facts = {"budget_known": req["budget"] is not None,
                 "category_known": req["category"] is not None,
                 "features_known": bool(req["features"]),
                 "preferences_available": bool(has_prefs[0]) if has_prefs else None}
        tag = secrets.token_hex(6)
        out = svc.runtime.execute_or_fallback(
            task_context={"tracer": svc.tracer("demo"), "world": svc.world,
                          "session_id": f"demo:ses_{tag}", "task_id": f"demo:task_{tag}",
                          "run_id": f"demo:run_{tag}", "family": "product_recommendation",
                          "objective": "recommend headphones", "facts": facts,
                          "request": req, "prompt_text": a.text,
                          "agent_id": "my-agent", "deployment_id": "my-agent@1",
                          "latency_scale": 0.0},
            input_data=req, agent_fallback=my_agent(svc))
        r = out["route"]
        print(f"route: {r['route']} ({r['reason']}); mode {out['mode']}")
        print(f"status: {out['status']}; model calls {out['model_calls']}, "
              f"tool attempts {out['tool_attempts']}, blocked {out['blocked']}")
        if out.get("fallback_reason"):
            print(f"fallback: {out['fallback_reason']}")
        print((out.get("result") or {}).get("answer_text") or out.get("reason"))
        print(f"run: http://127.0.0.1:8787/app/runs/{out['run_id']}  "
              f"(aelio serve --workspace {a.workspace})")
    finally:
        svc.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
