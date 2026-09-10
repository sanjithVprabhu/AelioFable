"""Watch an agent's behaviour appear in real time.

    python demo/live_watch.py [n_sessions] [--gated]

Starts the real intake endpoint on a real port, runs the shop agent against it,
and tails the spool while traces arrive — printing each behaviour the moment it
is first seen. This is the drift-monitor primitive in its simplest form: the
interesting event is not a session, it is a *variant that has never been seen
before*.

Everything here is live: a threaded HTTP server, OTLP over the wire, and
analysis recomputed as batches land.
"""
from __future__ import annotations

import random
import sys
import threading
import time

sys.path.insert(0, ".")
sys.path.insert(0, "demo")

from aelio.constraints import load_spec_file  # noqa: E402
from aelio.convert import read_folder  # noqa: E402
from aelio.divergence import diverge  # noqa: E402
from aelio.events import abstract  # noqa: E402
from aelio.intake import IntakeServer  # noqa: E402
from aelio.variants import variant_table  # noqa: E402
from aelio_gate.gate import Gate  # noqa: E402

import shop_agent  # noqa: E402
from shop_agent import INTENT_W, INTENTS, build_agent, make_tools, shop_world  # noqa: E402

N = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 60
GATED = "--gated" in sys.argv
SPOOL = "demo/live_spool"
SPEC = "demo/shop-constraints.yaml"

C = {"dim": "\033[2m", "off": "\033[0m", "b": "\033[1m", "grn": "\033[32m",
     "ylw": "\033[33m", "red": "\033[31m", "cyn": "\033[36m"}


def clear_spool() -> None:
    import glob
    import os
    os.makedirs(SPOOL, exist_ok=True)
    for p in glob.glob(f"{SPOOL}/*.json"):
        os.remove(p)


def run_agent(port: int, stop: threading.Event) -> None:
    """Produce sessions steadily, so arrival is watchable rather than a burst."""
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from pydantic_ai import Agent
    from pydantic_ai.models.instrumented import InstrumentationSettings

    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(
        OTLPSpanExporter(endpoint=f"http://127.0.0.1:{port}/v1/traces"),
        schedule_delay_millis=800))
    Agent.instrument_all(InstrumentationSettings(tracer_provider=provider, version=5))

    rng = random.Random()
    gate = Gate(load_spec_file(SPEC))
    world = {}
    tools = make_tools(lambda: world["w"])

    def dispatch(tool, args):
        sid = shop_agent.session_var.get()
        if GATED:
            d = gate.check_call(sid, tool, args)
            if d.blocked:
                import json
                return json.dumps(d.error_payload())
            gate.record_tool(sid, tool, args)
        return tools[tool](**args)

    agent = build_agent(dispatch)
    for i in range(N):
        if stop.is_set():
            break
        intent = rng.choices(INTENTS, weights=INTENT_W, k=1)[0]
        world["w"] = shop_world(rng)
        shop_agent.session_var.set(f"live_{i:04d}")
        shop_agent._state.clear()
        shop_agent._state.update({
            "world": world["w"], "intent": intent, "step": 0,
            "mult": 3.1 if world["w"]["tier"] == "premium" else 1.0,
            "rng": rng, "last_tool": None})
        agent.run_sync(f"[{intent}] session {i}")
        time.sleep(0.12)
    provider.shutdown()


def main() -> int:
    clear_spool()
    intake = IntakeServer(SPOOL, port=0)
    intake.serve_background()
    port = intake.port

    print(f"{C['b']}aelio live watch{C['off']}  "
          f"{C['dim']}intake http://127.0.0.1:{port}/v1/traces"
          f"{'  · gate ON' if GATED else '  · observe only'}{C['off']}\n")
    print(f"{C['dim']}{'elapsed':>7}  {'cases':>6} {'variants':>8} {'events':>7}   "
          f"behaviour first seen{C['off']}")
    print(f"{C['dim']}{'─' * 78}{C['off']}")

    stop = threading.Event()
    t = threading.Thread(target=run_agent, args=(port, stop), daemon=True)
    t.start()

    known: dict[tuple, str] = {}
    t0 = time.time()
    last_cases = 0
    try:
        while t.is_alive() or intake.received:
            time.sleep(1.5)
            res = read_folder(SPOOL)
            if not res.ok:
                continue
            cases = abstract(res.events)
            rows = variant_table(cases, sort="freq")
            new = [r for r in rows if r.path not in known]
            for r in new:
                known[r.path] = r.variant_id
            elapsed = time.time() - t0
            if new or len(cases) != last_cases:
                head = (f"{elapsed:6.1f}s  {len(cases):6,} {len(rows):8,} "
                        f"{len(res.events):7,}   ")
                if new:
                    first = new[0]
                    loop = f" {C['ylw']}⟲{C['off']}" if any(
                        "⟲" in a for a in first.path) else ""
                    print(f"{head}{C['grn']}NEW{C['off']} "
                          f"{' → '.join(first.path) or '(no tools)'}{loop}")
                    for r in new[1:]:
                        print(f"{'':>7}  {'':6} {'':8} {'':7}   {C['grn']}NEW{C['off']} "
                              f"{' → '.join(r.path) or '(no tools)'}")
                else:
                    print(f"{head}{C['dim']}…{C['off']}")
                last_cases = len(cases)
            if not t.is_alive():
                break
    except KeyboardInterrupt:
        stop.set()

    time.sleep(1.5)
    intake.shutdown()

    res = read_folder(SPOOL)
    cases = abstract(res.events)
    rows = variant_table(cases, sort="spend")
    div = diverge(load_spec_file(SPEC), cases)
    print(f"{C['dim']}{'─' * 78}{C['off']}")
    print(f"\n{C['b']}settled{C['off']}  {len(cases)} cases · {len(rows)} behaviours · "
          f"{intake.received} batches received · "
          f"{intake.attrs_redacted:,} content attributes redacted at intake\n")
    print(f"{C['dim']}{'behaviour':<52} {'cases':>6} {'share':>7} {'spend':>8}{C['off']}")
    for r in rows[:8]:
        print(f"{' → '.join(r.path)[:50]:<52} {r.n:6} {r.share:6.1%} "
              f"{('$%.2f' % r.spend):>8}")
    viol = div.violated_rules
    if viol:
        print()
        for rr in viol:
            print(f"  {C['red']}VIOLATED{C['off']} {rr.rule.id}: {rr.rule.describe()} "
                  f"({len(rr.violations)} of {rr.applicable})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
