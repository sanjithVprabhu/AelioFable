"""Run the shop-support agent under observation, then under enforcement.

  python demo/run_shop.py [n_sessions]

Phase 1 (observe only)  — no gate. The agent runs free; its real bugs produce
                          real violations. This is what adoption looks like on
                          day one: read-only, nothing in the execution path.
Phase 2 (enforce)       — the same agent behind aelio_gate, with the rules the
                          operator wrote after reading phase 1's dashboard.

Both phases export real OTLP over HTTP into aelio's intake. Every stage of the
data lifecycle is snapshotted to demo/lifecycle/ so the shapes can be read.
"""
from __future__ import annotations

import glob
import json
import os
import random
import subprocess
import sys
from dataclasses import asdict

sys.path.insert(0, ".")
sys.path.insert(0, "demo")

from aelio.constraints import load_spec_file  # noqa: E402
from aelio.convert import read_folder  # noqa: E402
from aelio.divergence import diverge  # noqa: E402
from aelio.events import abstract  # noqa: E402
from aelio.findings import find_all  # noqa: E402
from aelio.graph import build_dfg  # noqa: E402
from aelio.intake import IntakeServer  # noqa: E402
from aelio.variants import variant_table  # noqa: E402
from aelio_gate.gate import Gate  # noqa: E402
from shop_agent import (INTENT_W, INTENTS, build_agent,  # noqa: E402
                        make_tools, shop_world)
import shop_agent  # noqa: E402

N = int(sys.argv[1]) if len(sys.argv) > 1 else 120
SPEC = "demo/shop-constraints.yaml"
LIFE = "demo/lifecycle"
rng = random.Random(11)


def run_phase(spool: str, enforce: bool) -> tuple[Gate, int]:
    if os.path.isdir(spool):
        for p in glob.glob(os.path.join(spool, "*.json")):
            os.remove(p)
    intake = IntakeServer(spool, port=0)
    intake.serve_background()

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from pydantic_ai import Agent
    from pydantic_ai.models.instrumented import InstrumentationSettings

    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(
        OTLPSpanExporter(endpoint=f"http://127.0.0.1:{intake.port}/v1/traces")))
    Agent.instrument_all(InstrumentationSettings(tracer_provider=provider, version=5))

    gate = Gate(load_spec_file(SPEC))
    world_box: dict = {}
    tools = make_tools(lambda: world_box["w"])
    blocked = 0

    from opentelemetry import trace as _trace

    def current_trace_id() -> str | None:
        ctx = _trace.get_current_span().get_span_context()
        return format(ctx.trace_id, "032x") if ctx and ctx.trace_id else None

    def dispatch(tool: str, args: dict) -> str:
        nonlocal blocked
        sid = shop_agent.session_var.get()
        if enforce:
            # the gate runs inside the tool call, so its decision joins that trace
            d = gate.check_call(sid, tool, args, trace_id=current_trace_id())
            if d.blocked:
                blocked += 1
                return json.dumps(d.error_payload())
            gate.record_tool(sid, tool, args)
        return tools[tool](**args)

    agent = build_agent(dispatch)

    for i in range(N):
        intent = rng.choices(INTENTS, weights=INTENT_W, k=1)[0]
        world_box["w"] = shop_world(rng)
        sid = f"shop_{i:04d}"
        shop_agent.session_var.set(sid)
        shop_agent._state.clear()
        shop_agent._state.update({"world": world_box["w"], "intent": intent, "step": 0,
                                  "mult": 3.1 if world_box["w"]["tier"] == "premium" else 1.0,
                                  "rng": rng, "last_tool": None})
        agent.run_sync(f"[{intent}] customer writes about order {world_box['w']['order_id']}")

    if enforce:
        # enforcement writes its own audit record back into the trace stream
        import urllib.request
        doc = json.dumps(gate.decisions_otlp()).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{intake.port}/v1/traces",
                                     data=doc, method="POST")
        req.add_header("Content-Type", "application/json")
        urllib.request.urlopen(req, timeout=10)

    provider.shutdown()
    intake.shutdown()
    return gate, blocked


def analyze(spool: str, title: str, subtitle: str, out_html: str):
    res = read_folder(spool)
    cases = abstract(res.events)
    rows = variant_table(cases, sort="spend")
    findings = find_all(cases, rows)
    div = diverge(load_spec_file(SPEC), cases)
    cmd = [sys.executable, "-m", "aelio.cli", "analyze", spool,
           "--spec", SPEC, "--dashboard", out_html,
           "--title", title, "--subtitle", subtitle, "--top", "20"]
    targets = os.path.join("demo", "targets.json")
    if os.path.exists(targets):
        cmd += ["--targets", targets]
    subprocess.run(cmd, check=True)
    return res, cases, rows, findings, div


def capture_lifecycle(spool, res, cases, rows, findings, div, gate):
    """Snapshot the same trace at every stage, so the shapes can be read."""
    os.makedirs(LIFE, exist_ok=True)
    # pick a case that violated a rule, so the snapshot is the interesting one
    viol = {cid for rr in div.violated_rules for cid in rr.violations}
    case = next((c for c in cases if c.case_id in viol), cases[0])

    raw_spans = []
    for p in sorted(glob.glob(os.path.join(spool, "*.json"))):
        with open(p) as f:
            doc = json.load(f)
        for rs in doc.get("resourceSpans", []):
            for ss in rs.get("scopeSpans", []):
                for s in ss.get("spans", []):
                    attrs = {a["key"]: list(a["value"].values())[0]
                             for a in s.get("attributes", [])}
                    if attrs.get("gen_ai.conversation.id") == case.case_id or \
                            attrs.get("session.id") == case.case_id:
                        raw_spans.append(s)
        if raw_spans:
            break

    dump = {
        "stage_1_raw_span": raw_spans[0] if raw_spans else None,
        "stage_1_span_count_for_case": len(raw_spans),
        "stage_2_events": [
            {k: v for k, v in asdict(e).items() if v is not None}
            for e in case.events[:8]],
        "stage_3_case": {
            "case_id": case.case_id, "path": list(case.path),
            "raw_path": list(case.raw_path), "tokens_in": case.tokens_in,
            "tokens_out": case.tokens_out, "cached": case.cached,
            "cost": case.cost, "llm_steps": case.llm_steps,
            "llm_token_series": case.llm_token_series, "repeats": case.repeats,
            "outcome": case.outcome, "n_events": len(case.events)},
        "stage_4_variant_row": next(
            ({"variant_id": r.variant_id, "path": list(r.path), "n": r.n,
              "share": round(r.share, 4), "med_tokens": r.med_tokens,
              "p95_tokens": r.p95_tokens, "med_cost": r.med_cost,
              "spend": round(r.spend, 4), "spend_share": round(r.spend_share, 4),
              "spend_known": r.spend_known, "sample_cases": r.sample_cases}
             for r in rows if r.path == case.path), None),
        "stage_5_finding": ({"id": findings[0].fid, "severity": findings[0].severity,
                             "title": findings[0].title, "detail": findings[0].detail,
                             "impact_tokens": findings[0].impact_tokens,
                             "impact_cost": findings[0].impact_cost,
                             "sample_cases": findings[0].sample_cases}
                            if findings else None),
        "stage_6_rule_results": [
            {"rule": rr.rule.id, "type": rr.rule.type, "statement": rr.rule.describe(),
             "applicable": rr.applicable, "held_ratio": rr.held_ratio,
             "violations": len(rr.violations), "example_cases": rr.violations[:3]}
            for rr in div.declared],
        "stage_6_mined_not_declared": [
            {"statement": m.rule.describe(), "type": m.rule.type,
             "support": m.support, "confidence": round(m.confidence, 4)}
            for m in div.mined_not_declared[:6]],
        "stage_7_quality": {
            "spans_total": res.quality.spans_total, "llm_spans": res.quality.llm_spans,
            "llm_spans_with_usage": res.quality.llm_spans_with_usage,
            "tool_spans": res.quality.tool_spans, "gate_spans": res.quality.gate_spans,
            "unmapped_spans": res.quality.unmapped_spans,
            "orphan_spans": res.quality.orphan_spans,
            "usage_complete_ratio": res.quality.usage_complete_ratio},
        "stage_8_dfg_sample": None,
    }
    g = build_dfg(cases)
    dump["stage_8_dfg_sample"] = {
        "nodes": dict(sorted(g.nodes.items(), key=lambda kv: -kv[1])[:6]),
        "edges": {f"{a} -> {b}": n for (a, b), n in
                  sorted(g.edges.items(), key=lambda kv: -kv[1])[:8]},
        "self_loops": g.self_loops}
    if gate is not None:
        sid = next((s for s in gate._sessions
                    if any(d["verdict"] == "block" for d in gate.session(s).decisions)), None)
        if sid:
            recs = gate.session(sid).decisions
            blk = next(d for d in recs if d["verdict"] == "block")
            dump["stage_9_gate_decision"] = blk
            dump["stage_9_audit_span"] = gate._span(blk)
            dump["stage_9_block_payload_to_model"] = {
                "error": "constraint_violation", "rule": blk["rule"],
                "message": blk["message"], "recoverable": True,
                "suggestion": "(as returned by Decision.error_payload)"}
    with open(os.path.join(LIFE, "lifecycle-sample.json"), "w") as f:
        json.dump(dump, f, indent=2)
    print(f"lifecycle snapshots -> {LIFE}/lifecycle-sample.json  (case {case.case_id})")


if __name__ == "__main__":
    print(f"═══ PHASE 1 · OBSERVE ONLY ({N} sessions, no gate in the path) ═══")
    _, _ = run_phase("demo/shop_spool", enforce=False)
    res, cases, rows, findings, div = analyze(
        "demo/shop_spool", "Aelio Console — shop-support-agent",
        "observe only · no enforcement", "demo/shop-console.html")
    capture_lifecycle("demo/shop_spool", res, cases, rows, findings, div, None)

    print(f"\n═══ PHASE 2 · ENFORCING ({len(load_spec_file(SPEC))} rules at dispatch) ═══")
    gate, blocked = run_phase("demo/shop_spool_gated", enforce=True)
    res2, cases2, rows2, findings2, div2 = analyze(
        "demo/shop_spool_gated", "Aelio Console — shop-support-agent (gated)",
        "enforcing · aelio-gate", "demo/shop-console-gated.html")
    capture_lifecycle("demo/shop_spool_gated", res2, cases2, rows2, findings2, div2, gate)

    v1 = sum(len(r.violations) for r in div.violated_rules)
    v2 = sum(len(r.violations) for r in div2.violated_rules)
    print(f"\n─── observe: {v1} rule violations across {len(cases)} cases")
    print(f"─── enforce: {blocked} calls blocked at dispatch; "
          f"{v2} violations remain in the log (blocked attempts stay on record)")
    print("\nopen demo/shop-console.html (observe) and demo/shop-console-gated.html (enforced)")
