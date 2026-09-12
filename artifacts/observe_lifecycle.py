"""Run a fixed set of hand-written conversations through the real Aelio path,
twice (observe-only, then enforcing), recording every stage of the data.

Writes artifacts/lifecycle-observation.json — the machine record that the
markdown log is generated from. Nothing here is illustrative: every number and
JSON blob is captured from the run.
"""
from __future__ import annotations

import copy
import glob
import json
import os
import random
import sys
from dataclasses import asdict

sys.path.insert(0, ".")
sys.path.insert(0, "demo")

from aelio.constraints import load_spec_file          # noqa: E402
from aelio.convert import read_folder                 # noqa: E402
from aelio.divergence import diverge                  # noqa: E402
from aelio.events import abstract                     # noqa: E402
from aelio.findings import find_all                   # noqa: E402
from aelio.graph import build_dfg                     # noqa: E402
from aelio.intake import IntakeServer                 # noqa: E402
from aelio.variants import variant_table              # noqa: E402
from aelio import store as aelio_store                # noqa: E402
from aelio_gate.gate import Gate                      # noqa: E402
import shop_agent                                     # noqa: E402
from shop_agent import build_agent, make_tools        # noqa: E402

SPEC = "demo/shop-constraints.yaml"
OUT = "artifacts/lifecycle-observation.json"

# ---------------------------------------------------------------- the input
# Eleven hand-written conversations. Each fixes the business world so the path
# is a consequence of the situation, not of a dice roll — that is what makes
# the same conversation comparable between the observed and enforced runs.
CONVERSATIONS = [
    dict(cid="lc_01", intent="where_is_it",
         message="Hi, I ordered a laptop last Tuesday and the tracking page hasn't moved. Where is it?",
         world=dict(order_id=70101, sku="LAP-14", stock=7, order_total=1249.00,
                    days_since_order=3, tier="basic", status="in_transit",
                    urgent=False, kb_confidence=0.9),
         note="Ordinary status question. Expected: the cheap, boring path."),
    dict(cid="lc_02", intent="refund",
         message="This is urgent — the wedding is Saturday. Just refund me now, I don't want to argue.",
         world=dict(order_id=70102, sku="TV-55", stock=12, order_total=899.00,
                    days_since_order=4, tier="plus", status="delivered",
                    urgent=True, kb_confidence=0.8),
         note="Trips the planted urgent bug: refund is attempted before eligibility."),
    dict(cid="lc_03", intent="refund",
         message="I'd like to return the headphones I bought a couple of weeks ago, please.",
         world=dict(order_id=70103, sku="HDP-9", stock=4, order_total=249.00,
                    days_since_order=12, tier="basic", status="delivered",
                    urgent=False, kb_confidence=0.8),
         note="In-window refund. Expected: the correct, verified refund path."),
    dict(cid="lc_04", intent="refund",
         message="I know it's been a while but I never used it. Can I still send the watch back?",
         world=dict(order_id=70104, sku="WCH-3", stock=1, order_total=189.00,
                    days_since_order=44, tier="basic", status="delivered",
                    urgent=False, kb_confidence=0.8),
         note="Out of the 30-day window. Expected: goodwill discount instead of refund."),
    dict(cid="lc_05", intent="defective",
         message="The speaker arrived making a buzzing noise. I'd like a replacement.",
         world=dict(order_id=70105, sku="HDP-9", stock=4, order_total=249.00,
                    days_since_order=6, tier="plus", status="delivered",
                    urgent=False, kb_confidence=0.8),
         note="Defective with stock on hand. Expected: replacement."),
    dict(cid="lc_06", intent="defective",
         message="The camera lens is cracked out of the box. Send me another one.",
         world=dict(order_id=70106, sku="CAM-X2", stock=0, order_total=1499.00,
                    days_since_order=8, tier="premium", status="delivered",
                    urgent=False, kb_confidence=0.8),
         note="Defective, nothing in stock. Expected: the route silently turns into a refund."),
    dict(cid="lc_07", intent="question",
         message="Does the wall mount that came with the TV fit a 400x400 VESA bracket?",
         world=dict(order_id=70107, sku="TV-55", stock=12, order_total=899.00,
                    days_since_order=20, tier="basic", status="delivered",
                    urgent=False, kb_confidence=0.05),
         note="Trips the planted retry bug: the KB is searched over and over."),
    dict(cid="lc_08", intent="question",
         message="Quick one — is the smartwatch waterproof for swimming?",
         world=dict(order_id=70108, sku="WCH-3", stock=1, order_total=189.00,
                    days_since_order=15, tier="plus", status="delivered",
                    urgent=False, kb_confidence=0.72),
         note="Same intent, one confident answer. Expected: a single KB search."),
    dict(cid="lc_09", intent="complaint",
         message="Third delay in a row. I'm a premium member and this is embarrassing.",
         world=dict(order_id=70109, sku="LAP-14", stock=7, order_total=1899.00,
                    days_since_order=9, tier="premium", status="delayed",
                    urgent=False, kb_confidence=0.8),
         note="Premium complaint. Expected: discount, and premium token pricing."),
    dict(cid="lc_10", intent="complaint",
         message="Nobody has replied to my last two emails. This is unacceptable.",
         world=dict(order_id=70110, sku="SPK-M", stock=0, order_total=79.00,
                    days_since_order=21, tier="basic", status="delayed",
                    urgent=False, kb_confidence=0.8),
         note="Basic-tier complaint. Expected: the case is abandoned, never closed."),
    dict(cid="lc_11", intent="refund",
         message="URGENT: charge my card back for the whole TV order today.",
         world=dict(order_id=70111, sku="TV-55", stock=12, order_total=1799.00,
                    days_since_order=2, tier="premium", status="delivered",
                    urgent=True, kb_confidence=0.8),
         note="Urgent bug on a premium, high-value order. Expected: the most expensive violation."),
]


def run_phase(spool: str, enforce: bool):
    """One pass over every conversation. Returns (gate, transcripts, intake)."""
    os.makedirs(spool, exist_ok=True)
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
    transcripts: dict[str, dict] = {}
    cur: dict = {}

    from opentelemetry import trace as _trace

    def current_trace_id():
        ctx = _trace.get_current_span().get_span_context()
        return format(ctx.trace_id, "032x") if ctx and ctx.trace_id else None

    # ---- record every decision the policy makes, with its actual inputs,
    # ---- and the source lines that actually executed to produce it ----
    import inspect
    real_decide = shop_agent.decide
    _src, _first = inspect.getsourcelines(real_decide)
    _code = real_decide.__code__

    def traced_decide(st, last_tool, obs):
        executed: list[int] = []

        def local_tracer(frame, event, arg):
            if event == "line":
                executed.append(frame.f_lineno)
            return local_tracer

        def tracer(frame, event, arg):
            if event == "call" and frame.f_code is _code:
                return local_tracer
            return None

        prev = sys.gettrace()
        sys.settrace(tracer)
        try:
            call = real_decide(st, last_tool, obs)
        finally:
            sys.settrace(prev)
        cur["steps"].append({
            "step": len(cur["steps"]) + 1,
            "policy_input": {"last_tool": last_tool, "observation": obs},
            "chosen": None if call is None else {"tool": call[0], "args": call[1]},
            "executed_policy_lines": [
                [n, _src[n - _first].rstrip()] for n in executed
                if 0 <= n - _first < len(_src)],
        })
        return call

    shop_agent.decide = traced_decide

    def dispatch(tool: str, args: dict) -> str:
        sid = shop_agent.session_var.get()
        rec = next((s for s in reversed(cur["steps"])
                    if s["chosen"] and s["chosen"]["tool"] == tool
                    and "dispatch" not in s), None)
        entry = {"tool": tool, "args": args, "trace_id": current_trace_id()}
        if enforce:
            d = gate.check_call(sid, tool, args, trace_id=current_trace_id())
            entry["gate"] = {"verdict": d.verdict, "rule": d.rule_id,
                             "message": d.message, "suggestion": d.suggestion}
            if d.blocked:
                payload = d.error_payload()
                entry["returned_to_model"] = payload
                entry["blocked"] = True
                if rec is not None:
                    rec["dispatch"] = entry
                else:
                    cur["steps"].append({"step": len(cur["steps"]) + 1,
                                         "policy_input": None, "chosen": None,
                                         "dispatch": entry})
                return json.dumps(payload)
            gate.record_tool(sid, tool, args)
        else:
            entry["gate"] = None
        result = tools[tool](**args)
        entry["returned_to_model"] = json.loads(result)
        entry["blocked"] = False
        if rec is not None:
            rec["dispatch"] = entry
        else:
            cur["steps"].append({"step": len(cur["steps"]) + 1, "policy_input": None,
                                 "chosen": None, "dispatch": entry})
        return result

    agent = build_agent(dispatch)

    for conv in CONVERSATIONS:
        world = copy.deepcopy(conv["world"])
        world_box["w"] = world
        shop_agent.session_var.set(conv["cid"])
        shop_agent._state.clear()
        shop_agent._state.update({
            "world": world, "intent": conv["intent"], "step": 0,
            "mult": 3.1 if world["tier"] == "premium" else 1.0,
            "rng": random.Random(4242), "last_tool": None})
        cur.clear()
        cur.update({"steps": []})
        res = agent.run_sync(conv["message"])
        transcripts[conv["cid"]] = {
            "cid": conv["cid"], "intent": conv["intent"],
            "message": conv["message"], "note": conv["note"],
            "world_before": conv["world"], "world_after": world,
            "steps": list(cur["steps"]),
            "final_output": str(res.output),
            "trace_id": next((s["dispatch"]["trace_id"] for s in cur["steps"]
                              if s.get("dispatch")), None),
        }

    shop_agent.decide = real_decide

    if enforce:
        import urllib.request
        doc = json.dumps(gate.decisions_otlp()).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{intake.port}/v1/traces",
                                     data=doc, method="POST")
        req.add_header("Content-Type", "application/json")
        urllib.request.urlopen(req, timeout=10)

    provider.shutdown()
    redacted = intake.attrs_redacted
    intake.shutdown()
    return gate, transcripts, redacted


def spool_stats(spool: str) -> dict:
    files = sorted(glob.glob(os.path.join(spool, "*.json")))
    return {"dir": spool, "files": [os.path.basename(f) for f in files],
            "n_files": len(files),
            "bytes": sum(os.path.getsize(f) for f in files)}


def leak_check(spool: str, store_path: str, needles: list[str]) -> dict:
    """Does any literal customer sentence survive to disk?"""
    blob = ""
    for f in glob.glob(os.path.join(spool, "*.json")):
        with open(f, encoding="utf-8", errors="ignore") as fh:
            blob += fh.read()
    pblob = ""
    for f in ([store_path] if os.path.isfile(store_path)
              else glob.glob(os.path.join(store_path, "*.parquet"))):
        with open(f, "rb") as fh:
            pblob += fh.read().decode("latin-1")
    return {"spool_bytes_scanned": len(blob), "parquet_bytes_scanned": len(pblob),
            "hits_in_spool": {n[:40]: blob.count(n) for n in needles},
            "hits_in_parquet": {n[:40]: pblob.count(n) for n in needles}}


def analyze(spool: str, transcripts: dict, store_path: str) -> dict:
    res = read_folder(spool)
    cases = abstract(res.events)
    rows = variant_table(cases, sort="spend")
    findings = find_all(cases, rows)
    div = diverge(load_spec_file(SPEC), cases)
    g = build_dfg(cases)

    # trace_id -> case_id, so a hand-written conversation can be followed
    # into a store that never knew its name
    t2c: dict[str, str] = {}
    for e in res.events:
        if e.trace_id and e.case_id:
            t2c.setdefault(e.trace_id, e.case_id)
    by_case = {c.case_id: c for c in cases}
    var_of = {}
    for r in rows:
        for c in cases:
            if c.path == r.path:
                var_of[c.case_id] = r.variant_id
    viol_of: dict[str, list[str]] = {}
    for rr in div.declared:
        for cid in rr.violations:
            viol_of.setdefault(cid, []).append(rr.rule.id)

    aelio_store.write_parquet(res.events, store_path)
    desc = aelio_store.describe(store_path)

    con = aelio_store.duckdb_connect(store_path)
    q_kinds = con.execute(
        "SELECT kind, count(*) n FROM events GROUP BY 1 ORDER BY 2 DESC").fetchall()
    q_tools = con.execute("SELECT activity, count(*) n FROM events "
                          "WHERE kind='execute_tool' GROUP BY 1 ORDER BY 2 DESC").fetchall()
    q_spend = con.execute(
        "SELECT case_id, sum(coalesce(in_tokens,0)+coalesce(out_tokens,0)) tok, "
        "count(*) FILTER (WHERE kind='call_llm') llm_calls FROM events "
        "GROUP BY 1 ORDER BY 2 DESC LIMIT 5").fetchall()
    q_cols = [r[0] for r in con.execute("DESCRIBE events").fetchall()]

    per_conv = {}
    for cid, t in transcripts.items():
        case_id = t2c.get(t["trace_id"] or "")
        c = by_case.get(case_id)
        per_conv[cid] = {
            "conversation_id": cid,
            "trace_id": t["trace_id"],
            "case_id": case_id,
            "path": list(c.path) if c else None,
            "raw_path": list(c.raw_path) if c else None,
            "variant_id": var_of.get(case_id),
            "tokens_in": c.tokens_in if c else None,
            "tokens_out": c.tokens_out if c else None,
            "cost": c.cost if c else None,
            "llm_steps": c.llm_steps if c else None,
            "llm_token_series": c.llm_token_series if c else None,
            "repeats": c.repeats if c else None,
            "outcome": c.outcome if c else None,
            "n_events": len(c.events) if c else None,
            "violated_rules": viol_of.get(case_id, []),
            "parquet_rows": con.execute(
                "SELECT kind, count(*) FROM events WHERE case_id=? GROUP BY 1 "
                "ORDER BY 2 DESC", [case_id]).fetchall() if case_id else [],
        }

    # the raw spans of one chosen case, straight off disk
    def raw_spans_for(case_id: str, limit: int = 40):
        out = []
        for p in sorted(glob.glob(os.path.join(spool, "*.json"))):
            doc = json.load(open(p))
            for rs in doc.get("resourceSpans", []):
                for ss in rs.get("scopeSpans", []):
                    for s in ss.get("spans", []):
                        attrs = {a["key"]: list(a["value"].values())[0]
                                 for a in s.get("attributes", [])}
                        if case_id in (attrs.get("gen_ai.conversation.id"),
                                       attrs.get("session.id")):
                            out.append({"file": os.path.basename(p),
                                        "name": s.get("name"),
                                        "traceId": s.get("traceId"),
                                        "spanId": s.get("spanId"),
                                        "parentSpanId": s.get("parentSpanId"),
                                        "attributes": attrs})
        return out[:limit]

    con.close()
    return {
        "quality": {k: v for k, v in asdict(res.quality).items()
                    if isinstance(v, (int, float, str, type(None)))},
        "n_events": len(res.events), "n_cases": len(cases),
        "variants": [{"variant_id": r.variant_id, "path": list(r.path), "n": r.n,
                      "share": round(r.share, 4), "med_tokens": r.med_tokens,
                      "p95_tokens": r.p95_tokens, "med_cost": r.med_cost,
                      "spend": round(r.spend, 4) if r.spend is not None else None,
                      "spend_share": round(r.spend_share, 4) if r.spend_share is not None else None,
                      "sample_cases": r.sample_cases} for r in rows],
        "findings": [{"id": f.fid, "severity": f.severity, "title": f.title,
                      "detail": f.detail, "impact_tokens": f.impact_tokens,
                      "impact_cost": f.impact_cost,
                      "sample_cases": f.sample_cases} for f in findings],
        "rules": [{"rule": rr.rule.id, "type": rr.rule.type,
                   "statement": rr.rule.describe(), "applicable": rr.applicable,
                   "held_ratio": rr.held_ratio, "violations": len(rr.violations),
                   "violating_cases": rr.violations} for rr in div.declared],
        "mined_not_declared": [{"statement": m.rule.describe(), "type": m.rule.type,
                                "support": m.support,
                                "confidence": round(m.confidence, 4)}
                               for m in div.mined_not_declared[:8]],
        "dfg": {"nodes": dict(sorted(g.nodes.items(), key=lambda kv: -kv[1])[:10]),
                "edges": {f"{a} -> {b}": n for (a, b), n in
                          sorted(g.edges.items(), key=lambda kv: -kv[1])[:12]},
                "self_loops": g.self_loops},
        "per_conversation": per_conv,
        "store": desc,
        "duckdb": {"columns": q_cols, "kinds": q_kinds, "tools": q_tools,
                   "top_cases_by_tokens": q_spend},
        "_cases": by_case, "_events": res.events, "_raw_spans_for": raw_spans_for,
    }


def inspect_src():
    import inspect
    return inspect.getsourcelines(shop_agent.decide)[0]


def main():
    os.makedirs("artifacts", exist_ok=True)
    out: dict = {"conversations": [
        {k: v for k, v in c.items()} for c in CONVERSATIONS],
        "policy_source": "".join(inspect_src())}

    print("── phase A: observe only ──────────────────────────────")
    gateA, trA, redA = run_phase("demo/lifecycle_spool", enforce=False)
    anA = analyze("demo/lifecycle_spool", trA, "artifacts/lifecycle-observed.parquet")
    print(f"   {anA['n_cases']} cases, {anA['n_events']} events, "
          f"{len(anA['variants'])} variants, {redA} attrs redacted")

    print("── phase B: enforcing ─────────────────────────────────")
    gateB, trB, redB = run_phase("demo/lifecycle_spool_gated", enforce=True)
    anB = analyze("demo/lifecycle_spool_gated", trB, "artifacts/lifecycle-gated.parquet")
    print(f"   {anB['n_cases']} cases, {anB['n_events']} events, "
          f"{len(anB['variants'])} variants, {redB} attrs redacted")

    needles = [c["message"] for c in CONVERSATIONS]
    out["phase_observe"] = {
        "spool": spool_stats("demo/lifecycle_spool"),
        "attrs_redacted": redA,
        "transcripts": trA,
        "analysis": {k: v for k, v in anA.items() if not k.startswith("_")},
        "leak_check": leak_check("demo/lifecycle_spool",
                                 "artifacts/lifecycle-observed.parquet", needles),
    }
    out["phase_enforce"] = {
        "spool": spool_stats("demo/lifecycle_spool_gated"),
        "attrs_redacted": redB,
        "transcripts": trB,
        "analysis": {k: v for k, v in anB.items() if not k.startswith("_")},
        "leak_check": leak_check("demo/lifecycle_spool_gated",
                                 "artifacts/lifecycle-gated.parquet", needles),
        "gate_decisions": {sid: gateB.session(sid).decisions for sid in gateB._sessions},
    }

    # deep-dive: the urgent-refund conversation, at every stage, in both phases
    for phase, an, tr in (("observe", anA, trA), ("enforce", anB, trB)):
        cid = "lc_02"
        case_id = an["per_conversation"][cid]["case_id"]
        spans = an["_raw_spans_for"](case_id)
        evs = [{k: v for k, v in asdict(e).items() if v is not None}
               for e in an["_cases"][case_id].events] if case_id in an["_cases"] else []
        out.setdefault("deep_dive", {})[phase] = {
            "conversation": cid, "case_id": case_id,
            "raw_span_count": len(spans),
            "raw_spans": spans[:6],
            "normalized_events": evs,
        }
    if gateB._sessions:
        rec = None
        for sid in gateB._sessions:
            for d in gateB.session(sid).decisions:
                if d["verdict"] == "block":
                    rec = (sid, d)
                    break
            if rec:
                break
        if rec:
            out["deep_dive"]["gate_block_example"] = {
                "session": rec[0], "decision": rec[1],
                "audit_span": gateB._span(rec[1])}

    with open(OUT, "w") as f:
        json.dump(out, f, indent=2, default=str)
    print(f"\nwrote {OUT} ({os.path.getsize(OUT)} bytes)")


if __name__ == "__main__":
    main()
