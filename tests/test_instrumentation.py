"""The thin Aelio OTel helper emits the exact contract the engine reads."""
from types import SimpleNamespace

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import aelio.instrumentation as ai


def test_agent_llm_and_tool_contract(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    local = provider.get_tracer("test")
    monkeypatch.setattr(ai, "tracer", lambda: local)

    usage = SimpleNamespace(input_tokens=120, output_tokens=30,
                            input_tokens_details=SimpleNamespace(cached_tokens=64))
    response = SimpleNamespace(model="gpt-test", usage=usage, id="resp_1")
    with ai.agent_run("session-1", "support"):
        ai.record_prompt("session-1", "Where is order 7?", role="user")
        with ai.llm_call("session-1", "gpt-test") as span:
            assert ai.record_response(span, response) == (120, 30)
        with ai.tool_call("session-1", "lookup_order", {"order_id": 7}) as span:
            ai.record_tool_result(span, {"total": 42})

    spans = {span.name: dict(span.attributes) for span in exporter.get_finished_spans()}
    assert spans["invoke_agent support"]["session.id"] == "session-1"
    assert spans["chat gpt-test"]["gen_ai.usage.input_tokens"] == 120
    assert spans["chat gpt-test"]["gen_ai.usage.cache_read.input_tokens"] == 64
    assert spans["execute_tool lookup_order"]["gen_ai.tool.name"] == "lookup_order"
    assert spans["prompt user"]["aelio.prompt.text"] == "Where is order 7?"
    assert spans["prompt user"]["aelio.prompt.role"] == "user"


def test_gate_decision_is_an_otel_span(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(ai, "tracer", lambda: provider.get_tracer("test"))
    decision = SimpleNamespace(verdict="block", rule_id="R-1", message="verify first")
    ai.emit_gate_decision("s1", "issue_refund", decision)
    span = exporter.get_finished_spans()[0]
    assert span.name == "aelio.gate.decision"
    assert span.attributes["aelio.gate.verdict"] == "block"
    assert span.attributes["session.id"] == "s1"


def test_record_answer_emits_a_searchable_assistant_message():
    """The half that was missing: `record_response` records the model's token
    usage, never its words, so nothing could reconstruct what the agent said."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    from aelio import instrumentation

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    from opentelemetry import trace as _t
    _t.set_tracer_provider(provider)

    instrumentation.record_answer("s1", "Your refund of $40 is on its way.")
    (span,) = exporter.get_finished_spans()
    attrs = dict(span.attributes)
    assert attrs["gen_ai.operation.name"] == "prompt"
    assert attrs["aelio.prompt.role"] == "assistant"
    assert attrs["aelio.prompt.text"] == "Your refund of $40 is on its way."
    assert attrs["session.id"] == "s1"
