"""Shared fixtures.

`shop_events` generates its own population of real Pydantic AI traces instead
of reading `demo/shop_spool`. That directory is a demo artifact whose size is
whatever argument `run_shop.py` was last called with, so asserting anything
about its shape makes a passing test a statement about the developer's shell
history rather than about the code.

Generating costs ~3s once per session and goes through the real path — real
agent, real OTLP export, real intake, real redaction — so the tests still see
the degraded data a customer sees, not a hand-built fixture.
"""
import os
import random
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT, os.path.join(ROOT, "demo")):
    if p not in sys.path:
        sys.path.insert(0, p)

#: Enough cases for variant coverage to be meaningful, small enough to be free.
SHOP_SESSIONS = 60


@pytest.fixture(scope="session")
def shop_events(tmp_path_factory):
    """One population of real shop-agent traces, ingested through the intake."""
    pytest.importorskip("pydantic_ai")
    pytest.importorskip("opentelemetry.sdk.trace")
    pytest.importorskip("opentelemetry.exporter.otlp.proto.http.trace_exporter")

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from pydantic_ai import Agent
    from pydantic_ai.models.instrumented import InstrumentationSettings

    import shop_agent
    from shop_agent import INTENT_W, INTENTS, build_agent, make_tools, shop_world

    from aelio.convert import read_folder
    from aelio.intake import IntakeServer

    spool = str(tmp_path_factory.mktemp("shop_spool"))
    intake = IntakeServer(spool, port=0)
    intake.serve_background()

    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(
        OTLPSpanExporter(endpoint=f"http://127.0.0.1:{intake.port}/v1/traces")))
    Agent.instrument_all(InstrumentationSettings(tracer_provider=provider, version=5))

    rng = random.Random(11)
    world_box: dict = {}
    tools = make_tools(lambda: world_box["w"])
    agent = build_agent(lambda tool, args: tools[tool](**args))

    for i in range(SHOP_SESSIONS):
        intent = rng.choices(INTENTS, weights=INTENT_W, k=1)[0]
        world_box["w"] = shop_world(rng)
        shop_agent.session_var.set(f"shop_{i:04d}")
        shop_agent._state.clear()
        shop_agent._state.update({
            "world": world_box["w"], "intent": intent, "step": 0,
            "mult": 3.1 if world_box["w"]["tier"] == "premium" else 1.0,
            "rng": rng, "last_tool": None})
        agent.run_sync(f"[{intent}] customer writes about order "
                       f"{world_box['w']['order_id']}")

    provider.shutdown()
    intake.shutdown()
    return read_folder(spool).events
