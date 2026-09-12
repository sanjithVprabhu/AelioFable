"""Tiny OpenTelemetry helper for agent applications that do not emit GenAI spans.

An Aelio SDK is not required when a framework already exports compatible OTel
GenAI telemetry.  This module is the small bridge for plain SDK applications:
configure one OTLP endpoint, wrap the agent/LLM/tool boundaries, and keep the
wire contract independent of the model provider or agent framework.

Prompt capture is opt-in: applications call :func:`record_prompt` and configure
their intake with ``keep_content=True``. Tool results are added to the
in-process span so Aelio intake can derive value hashes, then intake redaction
removes the raw result before it reaches disk.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Iterator

from opentelemetry import trace
from opentelemetry.trace import Span

_provider = None


def configure(endpoint: str, service_name: str, token: str | None = None,
              schedule_delay_millis: int = 250):
    """Configure OTLP/HTTP export to Aelio and return the tracer provider.

    ``endpoint`` is the full traces URL, for example
    ``http://127.0.0.1:4318/v1/traces``.  The function is idempotent inside one
    process: subsequent calls return the provider installed by the first call.
    """
    global _provider
    if _provider is not None:
        return _provider

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    headers = {"Authorization": f"Bearer {token}"} if token else None
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(BatchSpanProcessor(
        OTLPSpanExporter(endpoint=endpoint, headers=headers),
        schedule_delay_millis=schedule_delay_millis,
    ))

    # A ProxyTracerProvider is present before an application configures OTel.
    # If another library already installed a real provider, add our processor
    # to it rather than trying to replace global state (which OTel forbids).
    current = trace.get_tracer_provider()
    if hasattr(current, "add_span_processor"):
        current.add_span_processor(provider._active_span_processor)  # noqa: SLF001
        _provider = current
    else:
        trace.set_tracer_provider(provider)
        _provider = provider
    return _provider


def tracer():
    return trace.get_tracer("aelio.instrumentation")


def record_prompt(session_id: str, text: str, role: str = "user") -> None:
    """Emit prompt text as a dedicated span.

    Aelio's intake redacts ``aelio.prompt.text`` by default. An application
    must explicitly start intake with ``keep_prompts=True`` for the text to
    reach its spool and event store. Other message and tool-result content
    remains redacted in that mode.
    """
    with tracer().start_as_current_span(f"prompt {role}") as span:
        span.set_attribute("gen_ai.operation.name", "prompt")
        span.set_attribute("session.id", session_id)
        span.set_attribute("aelio.prompt.role", role)
        span.set_attribute("aelio.prompt.text", text)


def record_answer(session_id: str, text: str) -> None:
    """Emit the agent's reply to the user as a dedicated span.

    The counterpart to :func:`record_prompt`, and the half that was missing:
    :func:`record_response` records the model's *token usage*, never its words,
    so until now nothing in Aelio could reconstruct what the agent actually
    told anyone. Two things need it — a trajectory that reads as a conversation
    rather than a tool sequence, and searching what the agent replied rather
    than only what it was asked.

    Recorded as a ``prompt`` span with role ``assistant`` so it lands in the
    same event kind, on the same timeline, under the same retention switch as
    every other message. Redacted by default, like the rest.
    """
    with tracer().start_as_current_span("prompt assistant") as span:
        span.set_attribute("gen_ai.operation.name", "prompt")
        span.set_attribute("session.id", session_id)
        span.set_attribute("aelio.prompt.role", "assistant")
        span.set_attribute("aelio.prompt.text", text)


@contextmanager
def agent_run(session_id: str, agent_name: str,
              outcome: str | None = None) -> Iterator[Span]:
    """Create the root span that establishes one Aelio case/session."""
    with tracer().start_as_current_span(f"invoke_agent {agent_name}") as span:
        span.set_attribute("gen_ai.operation.name", "invoke_agent")
        span.set_attribute("gen_ai.agent.name", agent_name)
        span.set_attribute("session.id", session_id)
        span.set_attribute("gen_ai.conversation.id", session_id)
        if outcome:
            span.set_attribute("aelio.outcome", outcome)
        yield span


#: Message hashes already emitted by this process. Purely an optimisation —
#: correctness comes from the store being keyed by hash, and the intake dedups
#: again, so a restart re-sending a body costs bytes and never correctness.
_seen_bodies: set = set()


def record_context(session_id: str, messages) -> list[str]:
    """Record everything a model call was sent, storing each message once.

    Emits a body span only for messages this process has not emitted before,
    and returns the ordered hash list identifying the whole context. The caller
    stamps that list on the model span; together they reconstruct exactly what
    was sent without writing the same system prompt down once per turn.
    """
    from .messages import content_hash, normalize

    pairs = normalize(messages)
    hashes = []
    for role, text in pairs:
        h = content_hash(role, text)
        hashes.append(h)
        if h in _seen_bodies:
            continue
        _seen_bodies.add(h)
        with tracer().start_as_current_span(f"context {role}") as span:
            # Not `prompt`: a resent user message must not read as a new
            # question to the run segmenter.
            span.set_attribute("gen_ai.operation.name", "context_message")
            span.set_attribute("session.id", session_id)
            span.set_attribute("aelio.message.hash", h)
            span.set_attribute("aelio.prompt.role", role)
            span.set_attribute("aelio.prompt.text", text)
    return hashes


#: Tool schema hashes already emitted by this process. Same reasoning as the
#: message cache: an optimisation, with the store keyed by hash for correctness.
_seen_schemas: set = set()


def record_tools(session_id: str, tools) -> list[str]:
    """Record the tools a model call was offered, storing each schema once.

    The *set* matters, not just the union: when aelio-gate withholds a tool
    because its preconditions are unmet, the model was never shown that option,
    and a turn where the agent could not have called `issue_refund` is a
    different situation from one where it chose not to.
    """
    from .messages import content_hash

    hashes = []
    for tool in tools or []:
        if isinstance(tool, dict):
            name = tool.get("name") or (tool.get("function") or {}).get("name") or "?"
            body = json.dumps(tool, default=str, sort_keys=True)
        else:
            name, body = str(getattr(tool, "name", tool)), str(tool)
        h = content_hash("schema", body)
        hashes.append(h)
        if h in _seen_schemas:
            continue
        _seen_schemas.add(h)
        with tracer().start_as_current_span(f"tool_schema {name}") as span:
            span.set_attribute("gen_ai.operation.name", "tool_schema")
            span.set_attribute("session.id", session_id)
            span.set_attribute("gen_ai.tool.name", str(name))
            span.set_attribute("aelio.message.hash", h)
            span.set_attribute("aelio.tool.schema", body)
    return hashes


@contextmanager
def llm_call(session_id: str, model: str, provider: str = "openai",
             messages=None, tools=None) -> Iterator[Span]:
    """Create a model-call span; call :func:`record_response` before exit.

    Pass `messages` — everything the model is about to be sent — to record the
    context, and `tools` to record what it was offered. Each distinct message
    and schema is stored once and this call keeps only the ordered hash lists,
    so a twenty-turn run does not store its system prompt or its tool
    definitions twenty times.
    """
    from .messages import encode_context

    hashes = record_context(session_id, messages) if messages is not None else None
    tool_hashes = record_tools(session_id, tools) if tools is not None else None
    with tracer().start_as_current_span(f"chat {model}") as span:
        span.set_attribute("gen_ai.operation.name", "chat")
        span.set_attribute("gen_ai.provider.name", provider)
        span.set_attribute("gen_ai.request.model", model)
        span.set_attribute("session.id", session_id)
        if hashes is not None:
            span.set_attribute("aelio.context.hashes", encode_context(hashes))
        if tool_hashes is not None:
            span.set_attribute("aelio.tools.available", encode_context(tool_hashes))
        yield span


def record_response(span: Span, response) -> tuple[int, int]:
    """Attach model identity and token usage from an OpenAI Responses object."""
    model = getattr(response, "model", None)
    if model:
        span.set_attribute("gen_ai.response.model", str(model))
    usage = getattr(response, "usage", None)
    tin = int(getattr(usage, "input_tokens", 0) or 0)
    tout = int(getattr(usage, "output_tokens", 0) or 0)
    if usage is not None:
        span.set_attribute("gen_ai.usage.input_tokens", tin)
        span.set_attribute("gen_ai.usage.output_tokens", tout)
        details = getattr(usage, "input_tokens_details", None)
        cached = getattr(details, "cached_tokens", None)
        if cached is not None:
            span.set_attribute("gen_ai.usage.cache_read.input_tokens", int(cached))
    response_id = getattr(response, "id", None)
    if response_id:
        span.set_attribute("gen_ai.response.id", str(response_id))
    return tin, tout


@contextmanager
def tool_call(session_id: str, name: str, arguments: dict) -> Iterator[Span]:
    """Create a tool span containing the fact-ledger arguments, never prompts."""
    with tracer().start_as_current_span(f"execute_tool {name}") as span:
        span.set_attribute("gen_ai.operation.name", "execute_tool")
        span.set_attribute("gen_ai.tool.name", name)
        span.set_attribute("gen_ai.tool.type", "function")
        span.set_attribute("gen_ai.tool.call.arguments",
                           json.dumps(arguments, separators=(",", ":"), default=str))
        span.set_attribute("session.id", session_id)
        yield span


def record_tool_result(span: Span, result) -> None:
    span.set_attribute("gen_ai.tool.call.result",
                       json.dumps(result, separators=(",", ":"), default=str))


def emit_gate_decision(session_id: str, tool: str, decision) -> None:
    """Emit one gate verdict inside the current trace for durable auditing."""
    with tracer().start_as_current_span("aelio.gate.decision") as span:
        span.set_attribute("aelio.gate.verdict", str(decision.verdict))
        span.set_attribute("aelio.gate.rule", str(decision.rule_id or ""))
        span.set_attribute("aelio.gate.message", str(decision.message or ""))
        span.set_attribute("gen_ai.tool.name", tool)
        span.set_attribute("session.id", session_id)


def force_flush(timeout_millis: int = 5000) -> bool:
    provider = _provider or trace.get_tracer_provider()
    fn = getattr(provider, "force_flush", None)
    return bool(fn(timeout_millis=timeout_millis)) if fn else True


def shutdown() -> None:
    global _provider
    provider, _provider = _provider, None
    fn = getattr(provider, "shutdown", None)
    if fn:
        fn()
