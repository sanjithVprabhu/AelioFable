"""Span trees -> flat ordered event logs -> abstracted cases.

Follows the ABM event model (agent_start, call_llm, execute_tool, agent_finish)
and reads OTel GenAI semantic conventions in BOTH attribute generations
(gen_ai.provider.name vs gen_ai.system, input_tokens vs prompt_tokens).
"""
from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, field

from .pricing import step_cost
from .sampling import SamplingState, adjusted_count

LOOP_MARK = " ⟲"  # appended to an activity when consecutive repeats collapse
GATE_SPAN = "aelio.gate.decision"
INVENTORY_SPAN = "aelio.gate.inventory"

#: OTLP encodes span status either numerically or by enum name.
_STATUS_ERROR = (2, "2", "STATUS_CODE_ERROR")


def attr_value(span: dict, *keys: str):
    """First matching attribute value across OTLP JSON encodings."""
    for a in span.get("attributes", []):
        if a.get("key") in keys:
            v = a.get("value", {})
            if not isinstance(v, dict):      # already-plain value
                return v
            for k in ("stringValue", "string_value"):
                if k in v:
                    return v[k]
            for k in ("intValue", "int_value"):
                if k in v:
                    return int(v[k])
            for k in ("doubleValue", "double_value"):
                if k in v:
                    return float(v[k])
            for k in ("boolValue", "bool_value"):
                if k in v:
                    return v[k]
    return None


def iter_log_records(doc: dict):
    """LogRecords in an OTLP logs document, either JSON encoding."""
    for rl in doc.get("resourceLogs") or doc.get("resource_logs") or []:
        for sl in rl.get("scopeLogs") or rl.get("scope_logs") or []:
            yield from (sl.get("logRecords") or sl.get("log_records") or [])


def _is_exception_record(rec: dict) -> bool:
    """Is this LogRecord a recorded exception?

    Three spellings, because the convention moved twice: the current
    `EventName` field (`exception`, or a namespaced `…​.exception`), the older
    `event.name` attribute, and — for emitters that set neither — the presence
    of `exception.type`, which only exception records carry.
    """
    for name in (rec.get("eventName"), rec.get("event_name"),
                 attr_value(rec, "event.name")):
        if name and (str(name) == "exception" or str(name).endswith(".exception")):
            return True
    return attr_value(rec, "exception.type") is not None


def log_failures(docs: list[dict]) -> tuple[dict, dict, int]:
    """Exception LogRecords, keyed for joining onto the spans they describe.

    OpenTelemetry is deprecating the Span Events API in favour of log-based
    events correlated by trace context, so this is where the failure signal is
    moving. Both forms will coexist for years; reading only spans means a
    modern SDK's exceptions are invisible.

    Returns (by (trace_id, span_id), by trace_id only, total seen). A record
    naming a span is joined to that step; one naming only a trace failed the
    run without our knowing which step, so it lands on `agent_finish`.
    """
    by_span: dict[tuple[str, str], str | None] = {}
    by_trace: dict[str, str | None] = {}
    seen = 0
    for doc in docs:
        for rec in iter_log_records(doc):
            if not _is_exception_record(rec):
                continue
            seen += 1
            etype = attr_value(rec, "exception.type")
            etype = str(etype) if etype else None
            tid = rec.get("traceId") or rec.get("trace_id") or ""
            sid = rec.get("spanId") or rec.get("span_id") or ""
            if tid and sid:
                by_span.setdefault((tid, sid), etype)
            elif tid:
                by_trace.setdefault(tid, etype)
    return by_span, by_trace, seen


def span_failure(span: dict) -> tuple[bool, str | None]:
    """Did this step fail, and with what? Reads all three OTel span signals.

    `failed` means *the step did not complete normally*: the span carries
    `STATUS_CODE_ERROR`, or an `error.type`, or an `exception` event. A
    recorded exception counts even when the status is OK — the framework may
    have caught it, but the step still raised, and for an audit trail "a tool
    threw and the agent recovered" is precisely the fact worth keeping.

    `STATUS_CODE_UNSET` is explicitly *not* an error. Treating it as one would
    mark every span from the many SDKs that never set a status at all.

    Exceptions-on-spans are deprecated in the semantic conventions in favour of
    exception LogRecords, but the OTLP field is retained and current SDKs still
    write here, so both forms will need reading for years. This covers the span
    half; the log half arrives with `/v1/logs`.
    """
    failed = (span.get("status") or {}).get("code") in _STATUS_ERROR
    etype = attr_value(span, "error.type")
    for ev in span.get("events") or []:
        if ev.get("name") != "exception":
            continue
        failed = True
        etype = etype or attr_value(ev, "exception.type")
        break
    return bool(failed or etype), (str(etype) if etype else None)


def _res_attr(resource: dict, *keys: str):
    for a in resource.get("attributes", []):
        if a.get("key") in keys:
            v = a.get("value", {})
            if not isinstance(v, dict):
                return v
            for k in ("stringValue", "string_value"):
                if k in v:
                    return v[k]
    return None


def _first_str(span: dict, resource: dict, *keys: str) -> str | None:
    v = attr_value(span, *keys)
    if v is None:
        v = _res_attr(resource, *keys)
    return str(v) if v is not None else None


@dataclass
class Event:
    case_id: str
    # agent_start | call_llm | execute_tool | agent_finish | prompt |
    # transfer_to_agent | gate_decision
    kind: str
    activity: str        # tool name for execute_tool, else kind
    ts: int
    ts_end: int = 0      # span end; 0 when the source gave us no duration
    in_tokens: int | None = None
    out_tokens: int | None = None
    cached_tokens: int | None = None
    provider: str | None = None
    model: str | None = None
    args: str | None = None
    outcome: str | None = None
    verdict: str | None = None   # gate_decision: allow | warn | block
    rule: str | None = None      # gate_decision: rule id
    message: str | None = None   # gate reason, or prompt text for prompt events
    latency_us: float | None = None   # gate_decision: how long the gate took
    # provenance — which convention this was normalized from, and the raw ids
    source: str | None = None
    trace_id: str | None = None
    span_id: str | None = None
    #: Which *run* this step belongs to: one user prompt and everything it
    #: caused, which is the root trace in a harness that emits one per prompt.
    #: A run opens on a user message and lasts until the next one, so a session
    #: where somebody asks three unrelated things is three units of behaviour
    #: rather than one averaged-together case. Zero when no user message was
    #: ever captured, which makes run-keyed analysis identical to session-keyed
    #: for every trace that predates message capture.
    run_index: int = 0
    #: Which *turn* inside the run: one iteration of the harness loop — a model
    #: request and the tool calls it produced. One prompt takes as many turns as
    #: the agent needs to finish, and the count is itself a behaviour worth
    #: seeing.
    turn_index: int = 0
    #: Content hash of a stored conversation message (kind == "message").
    content_hash: str | None = None
    #: For a model call: the ordered hashes of every message it was sent, as
    #: compact JSON. The context is reconstructed from this plus the bodies —
    #: and this list *is* the context identity for two byte-identical messages
    #: that arrived after different conversations.
    context_hashes: str | None = None
    #: For a model call: the hashes of every tool schema it was offered. The
    #: set changes when the gate withholds a tool, so "what could it have
    #: called" is part of what a turn did.
    tool_hashes: str | None = None
    #: Wall-clock nanoseconds the step took. Latency was previously discarded:
    #: `endTimeUnixNano` was read once to place `agent_finish` and thrown away
    #: everywhere else, so "which variant is slow" had no answer at all.
    duration_ns: int | None = None
    #: the step did not complete normally — see `span_failure`
    failed: bool = False
    #: `error.type`, or `exception.type` from a recorded exception event
    error_type: str | None = None
    #: [(key, value_hash)] of the tool result — hashed at intake before the
    #: raw result is redacted, so data flow survives without storing content
    result_hashes: list | None = None
    #: population members this retained event represents (1.0 when unsampled).
    #: See aelio.sampling — counting rows under sampling makes every frequency
    #: claim wrong, and error-biased tail policies make it wrong in the worst
    #: possible direction.
    weight: float = 1.0
    # Change attribution, read off the resource. `prompt_version` cannot be
    # backfilled after the fact, which is why it is captured from day one.
    version: str | None = None          # service.version
    env: str | None = None              # deployment.environment
    prompt_version: str | None = None   # aelio.prompt_version
    # Who the work was for. Identifiers only — never a name or an address.
    tenant: str | None = None           # tenant.id
    user: str | None = None             # enduser.id / user.id
    channel: str | None = None          # channel

    @property
    def duration_ms(self) -> float | None:
        """None, never 0 — a span with no end is unknown, not instantaneous."""
        return None if not self.ts_end or self.ts_end <= self.ts else \
            (self.ts_end - self.ts) / 1e6


@dataclass
class Quality:
    spans_total: int = 0
    llm_spans: int = 0
    llm_spans_with_usage: int = 0
    tool_spans: int = 0
    gate_spans: int = 0
    rich_spans: int = 0          # retrieval, memory, plan, handoff, workflow
    #: SDK span limits default to 128 attributes/events/links; exceeding them
    #: drops data silently. A non-zero count means the span is incomplete and
    #: anything concluded from it is suspect.
    truncated_spans: int = 0
    dropped_fields: int = 0
    sampling: SamplingState = field(default_factory=SamplingState)
    unmapped_spans: int = 0
    orphan_spans: int = 0
    #: spans reporting a failure. Zero on a log that carries no error signal at
    #: all is indistinguishable from a healthy run — the quality panel says
    #: which, so "no failures" is never inferred from silence.
    error_spans: int = 0
    #: exception LogRecords seen, and those naming a span or trace we never saw
    log_exceptions: int = 0
    unjoined_log_exceptions: int = 0

    @property
    def usage_complete_ratio(self) -> float | None:
        if self.llm_spans == 0:
            return None
        return self.llm_spans_with_usage / self.llm_spans


def iter_spans(doc: dict):
    for span, _resource in iter_spans_with_resource(doc):
        yield span


def iter_spans_with_resource(doc: dict):
    """Spans paired with their resource, which carries service.version et al."""
    for rs in doc.get("resourceSpans") or doc.get("resource_spans") or []:
        resource = rs.get("resource") or {}
        for ss in rs.get("scopeSpans") or rs.get("scope_spans") or []:
            for span in ss.get("spans", []):
                yield span, resource


# OpenInference (Arize Phoenix) uses its own namespace with no gen_ai.* keys at
# all; its span kind is the operation router. Everything else it needs lives
# under llm.* / tool.* — see _OI_* fallbacks below.
_OI_KIND = {"LLM": "chat", "TOOL": "execute_tool", "AGENT": "invoke_agent",
            "CHAIN": "chain", "RETRIEVER": "retriever", "EMBEDDING": "embedding",
            "RERANKER": "reranker", "GUARDRAIL": "guardrail", "EVALUATOR": "evaluator"}


def convention(span: dict) -> str:
    """Which instrumentation convention produced this span.

    `gen_ai.*` is not a discriminator — OpenLLMetry, LangSmith, Strands and
    OTel-native instrumentations all emit it with different semantics. Route on
    a marker attribute instead, most specific first.
    """
    if (attr_value(span, "aelio.gate.verdict") or attr_value(span, "aelio.gate.tools_offered")
            or span.get("name") in (GATE_SPAN, INVENTORY_SPAN)):
        return "aelio_gate"
    if attr_value(span, "openinference.span.kind"):
        return "openinference"
    if attr_value(span, "langsmith.span.kind"):
        return "langsmith"
    if attr_value(span, "ai.operationId"):
        return "vercel_ai_sdk"
    if attr_value(span, "mcp.method.name"):
        return "mcp"
    if attr_value(span, "traceloop.span.kind", "traceloop.entity.name",
                  "gen_ai.prompt.0.role"):
        return "openllmetry"
    if attr_value(span, "pydantic_ai.all_messages", "logfire.json_schema"):
        return "pydantic_ai"
    if any(str(a.get("key", "")).startswith("gen_ai.") for a in span.get("attributes", [])):
        return "otel_genai"
    return "unknown"


#: GenAI operations beyond the core four. Each becomes an event in its own
#: right; whether it enters the behavioural path is decided in `aelio.ir`
#: (PATH_BEARING), not here.
_RICH_OPS = frozenset({
    "retrieval", "embeddings", "plan", "create_agent", "invoke_workflow",
    "transfer_to_agent", "search_memory", "create_memory", "update_memory",
    "upsert_memory", "delete_memory", "create_memory_store",
    "delete_memory_store",
})


def _rich_activity(span: dict, op: str) -> str:
    """A name for the activity, so two retrievals against different sources are
    distinguishable rather than collapsing into one anonymous step."""
    src = attr_value(span, "gen_ai.data_source.id", "gen_ai.memory.store.id",
                     "gen_ai.agent.name")
    return f"{op}:{src}" if src else op


def _operation(span: dict) -> str | None:
    if span.get("name") == INVENTORY_SPAN or attr_value(span, "aelio.gate.tools_offered"):
        return "tool_inventory"
    if span.get("name") == GATE_SPAN or attr_value(span, "aelio.gate.verdict"):
        return "gate_decision"
    op = attr_value(span, "gen_ai.operation.name")
    if op:
        return str(op)
    oi = attr_value(span, "openinference.span.kind")
    if oi:
        return _OI_KIND.get(str(oi).upper())
    name = span.get("name", "")
    for prefix in ("invoke_agent", "chat", "execute_tool", "text_completion"):
        if name.startswith(prefix):
            return "chat" if prefix == "text_completion" else prefix
    return None


def flatten(docs: list[dict]) -> tuple[list[Event], Quality]:
    """OTLP JSON documents -> flat event log ordered by (case, time)."""
    q = Quality()
    pairs = [p for d in docs for p in iter_spans_with_resource(d)]
    spans = [s for s, _ in pairs]
    # A span may carry the change attributes itself; otherwise inherit the
    # resource's. Both are read, span wins.
    origin: dict[int, dict] = {}
    for s, res in pairs:
        origin[id(s)] = {
            "version": _first_str(s, res, "service.version"),
            "env": _first_str(s, res, "deployment.environment", "deployment.environment.name"),
            "prompt_version": _first_str(s, res, "aelio.prompt_version"),
            "tenant": _first_str(s, res, "tenant.id", "tenant_id"),
            "user": _first_str(s, res, "enduser.id", "user.id", "end_user.id"),
            "channel": _first_str(s, res, "channel", "channel.name"),
        }
    q.spans_total = len(spans)
    log_fail, trace_fail, q.log_exceptions = log_failures(docs)
    joined_logs: set = set()

    # Case identity: prefer an explicit session on the agent root, but accept
    # `session.id` from any span — OpenInference stamps it on chains and tools
    # rather than on an agent span, which may not exist at all.
    trace_session: dict[str, str] = {}
    trace_outcome: dict[str, str] = {}
    for s in spans:
        tid = s.get("traceId", "?")
        is_root = _operation(s) == "invoke_agent"
        sid = attr_value(s, "session.id", "gen_ai.conversation.id")
        if is_root:
            trace_session[tid] = str(sid) if sid else tid
            oc = attr_value(s, "aelio.outcome")
            if oc:
                trace_outcome[tid] = str(oc)
        elif sid and tid not in trace_session:
            trace_session[tid] = str(sid)

    events: list[Event] = []
    for s in spans:
        tid = s.get("traceId", "?")
        fail, etype = span_failure(s)
        # an exception logged against this span counts the same as one recorded
        # on it — the SDK chose where to put it, not the operator
        key = (tid, s.get("spanId") or "")
        if key in log_fail:
            joined_logs.add(key)
            fail, etype = True, etype or log_fail[key]
        if fail:
            q.error_spans += 1
        prov = {"source": convention(s), "trace_id": tid or None,
                "span_id": s.get("spanId") or None,
                "failed": fail, "error_type": etype,
                "weight": q.sampling.observe(
                    adjusted_count(s.get("traceState") or s.get("trace_state"))),
                **origin[id(s)]}
        _dropped = sum(int(s.get(k) or 0) for k in
                       ("droppedAttributesCount", "dropped_attributes_count",
                        "droppedEventsCount", "dropped_events_count",
                        "droppedLinksCount", "dropped_links_count"))
        if _dropped:
            q.truncated_spans += 1
            q.dropped_fields += _dropped
        case = trace_session.get(tid)
        if case is None:
            q.orphan_spans += 1
            case = tid
        op = _operation(s)
        start = int(s.get("startTimeUnixNano", 0))
        end = int(s.get("endTimeUnixNano", start))
        prov["duration_ns"] = max(0, end - start) or None
        if op == "invoke_agent":
            # a run's failure belongs on the finish, not on the start
            events.append(Event(case, "agent_start", "agent_start", start, start,
                                **{**prov, "failed": False, "error_type": None}))
            fin = dict(prov)
            # an exception logged against the trace but no span failed the run
            # without saying which step; the finish is the honest place for it
            if tid in trace_fail:
                joined_logs.add(tid)
                fin["failed"] = True
                fin["error_type"] = fin.get("error_type") or trace_fail[tid]
            events.append(Event(case, "agent_finish", "agent_finish", end, end,
                                outcome=trace_outcome.get(tid), **fin))
        elif op == "chat":
            # Three generations of naming, plus OpenInference's llm.* namespace.
            tin = attr_value(s, "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens",
                             "llm.token_count.prompt")
            tout = attr_value(s, "gen_ai.usage.output_tokens",
                              "gen_ai.usage.completion_tokens", "llm.token_count.completion")
            # Cached tokens have four spellings in the wild: the current spec
            # (dotted), the pre-#440 name, Strands' all-underscore variant, and
            # OpenInference's. Missing any of them silently zeroes cache
            # analysis for that framework.
            cached = attr_value(s, "gen_ai.usage.cache_read.input_tokens",
                                "gen_ai.usage.cached_input_tokens",
                                "gen_ai.usage.cache_read_input_tokens",
                                "llm.token_count.prompt_details.cache_read")
            provider = attr_value(s, "gen_ai.provider.name", "gen_ai.system",
                                  "llm.provider", "llm.system")
            model = attr_value(s, "gen_ai.response.model", "gen_ai.request.model",
                               "llm.model_name")
            q.llm_spans += 1
            if tin is not None and tout is not None:
                q.llm_spans_with_usage += 1
            events.append(Event(case, "call_llm", "call_llm", start, end,
                                in_tokens=tin, out_tokens=tout, cached_tokens=cached,
                                provider=str(provider) if provider else None,
                                model=str(model) if model else None,
                                context_hashes=attr_value(s, "aelio.context.hashes"),
                                tool_hashes=attr_value(s, "aelio.tools.available"),
                                **prov))
        elif op == "execute_tool":
            # OpenInference: tool.name / input.value; OTel GenAI: gen_ai.tool.*
            tool = (attr_value(s, "gen_ai.tool.name", "tool.name")
                    or s.get("name", "tool").split(" ")[-1])
            q.tool_spans += 1
            rh = attr_value(s, "aelio.result.hashes")
            if rh:
                try:
                    rh = [tuple(x) for x in json.loads(rh)]
                except (json.JSONDecodeError, TypeError, ValueError):
                    rh = None
            events.append(Event(case, "execute_tool", str(tool), start, end,
                                args=attr_value(s, "gen_ai.tool.call.arguments",
                                                "tool.parameters", "input.value"),
                                result_hashes=rh or None, **prov))
        elif op == "tool_inventory":
            # Not a step in the case: the surface the session was offered.
            sid = attr_value(s, "session.id")
            if tid not in trace_session and sid:
                case = str(sid)
                q.orphan_spans -= 1
            events.append(Event(case, "tool_inventory", "tool_inventory", start, end,
                                args=attr_value(s, "aelio.gate.tools_offered"), **prov))
        elif op == "gate_decision":
            # Enforcement writing its own audit record back into the trace.
            # Prefer the trace the decision was made inside (so it lands on the
            # case it governed); fall back to the session id it was given.
            q.gate_spans += 1
            sid = attr_value(s, "session.id")
            if tid not in trace_session and sid:
                case = str(sid)
                q.orphan_spans -= 1        # named by session, not an orphan
            events.append(Event(case, "gate_decision",
                                str(attr_value(s, "gen_ai.tool.name") or "?"), start, end,
                                verdict=str(attr_value(s, "aelio.gate.verdict") or ""),
                                rule=(str(attr_value(s, "aelio.gate.rule") or "") or None),
                                message=(str(attr_value(s, "aelio.gate.message") or "") or None),
                                latency_us=attr_value(s, "aelio.gate.latency_us"),
                                **prov))
        elif op == "tool_schema":
            # Structure, not content: what the agent could be asked to do.
            # Stored once per distinct schema and referenced by every turn.
            name = str(attr_value(s, "gen_ai.tool.name") or "?")
            events.append(Event(case, "tool_schema", f"schema:{name}", start,
                                message=attr_value(s, "aelio.tool.schema"),
                                content_hash=str(attr_value(s, "aelio.message.hash")
                                                 or "") or None,
                                **prov))
        elif op == "context_message":
            # Deliberately not the `prompt` kind. Context resends the original
            # user message on every turn, and if those looked like prompts the
            # run segmenter would open a new run on each one — turning one
            # question into as many runs as it took turns to answer.
            role = str(attr_value(s, "aelio.prompt.role") or "unknown")
            body = attr_value(s, "aelio.prompt.text")
            events.append(Event(case, "message", f"message:{role}", start,
                                message=str(body) if body is not None else None,
                                content_hash=str(attr_value(s, "aelio.message.hash")
                                                 or "") or None,
                                **prov))
        elif op == "prompt":
            role = str(attr_value(s, "aelio.prompt.role") or "user")
            content = attr_value(s, "aelio.prompt.text")
            events.append(Event(case, "prompt", f"prompt:{role}", start,
                                message=str(content) if content is not None else None,
                                **prov))
        elif op in _RICH_OPS:
            # The GenAI enum defines eighteen operations; handling four meant a
            # RAG agent's retrieval steps and every memory read were silently
            # dropped, so two cases that retrieved completely different things
            # looked identical — and the quality panel showed a high unmapped
            # count on exactly those agents.
            q.rich_spans += 1
            activity = _rich_activity(s, op)
            events.append(Event(case, op, activity, start,
                                args=attr_value(s, "gen_ai.tool.call.arguments",
                                                "gen_ai.retrieval.query.text",
                                                "gen_ai.memory.query.text",
                                                "tool.parameters", "input.value"),
                                **prov))
        else:
            q.unmapped_spans += 1
    # An exception naming a span or trace we never received is a real failure
    # we cannot place. Counted, not dropped: silence here would read as health.
    q.unjoined_log_exceptions = (len(log_fail) + len(trace_fail)) - len(joined_logs)
    events.sort(key=lambda e: (e.case_id, e.ts, 0 if e.kind == "agent_start" else 1))
    _assign_turns(events)
    return events, q


USER_PROMPT = "prompt:user"


def _assign_turns(events: list[Event]) -> None:
    """Stamp `run_index` and `turn_index` per case, in place.

    Two nested things, and conflating them loses both:

      * a **run** is one user prompt and everything it caused. It opens on a
        user message. The first user message opens run 0 rather than a new one,
        so a developer prompt or a warm-up step before it belongs to the first
        run instead of a phantom run of its own.
      * a **turn** is one iteration of the harness loop inside that run — a
        model request and the tool calls it produced. It opens on each
        `call_llm`, because that is where the agent decides what to do next.

    A trace with no captured user message stays entirely on run 0, so run-keyed
    and session-keyed analysis agree exactly. Message capture changes what the
    numbers mean; its absence cannot.
    """
    run = turn = 0
    seen_user = False
    seen_llm = False
    current: str | None = None
    for e in events:
        if e.case_id != current:
            current, run, turn = e.case_id, 0, 0
            seen_user = seen_llm = False
        if e.kind == "prompt" and e.activity == USER_PROMPT:
            if seen_user:
                run += 1
                turn, seen_llm = 0, False    # a new prompt restarts the loop
            seen_user = True
        if e.kind == "call_llm":
            if seen_llm:
                turn += 1
            seen_llm = True
        e.run_index, e.turn_index = run, turn


@dataclass
class Case:
    case_id: str
    path: tuple[str, ...]          # abstracted activity sequence (loops collapsed)
    raw_path: tuple[str, ...]      # un-collapsed tool sequence
    tokens_in: int = 0
    tokens_out: int = 0
    cached: int = 0
    cost: float | None = 0.0       # None once any step was unpriced
    llm_steps: int = 0
    llm_token_series: list[int] = field(default_factory=list)
    repeats: int = 0               # extra consecutive repeats collapsed away
    outcome: str | None = None
    failed_steps: int = 0          # steps that did not complete normally
    error_types: list[str] = field(default_factory=list)
    #: Wall-clock span of the whole run, not the sum of its steps — steps nest,
    #: so summing them counts the agent span and everything inside it twice.
    duration_ns: int | None = None
    #: Iterations of the harness loop this run needed. Two runs with the same
    #: tools in the same order but a different turn count did different work.
    turns: int = 0
    weight: float = 1.0
    events: list[Event] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return self.failed_steps > 0

    @property
    def tokens(self) -> int:
        return self.tokens_in + self.tokens_out


def collapse(raw) -> tuple[tuple[str, ...], int]:
    """Consecutive repeats -> one `activity ⟲` element. Returns (path, repeats).

    Shared by the event path and the SQL path deliberately: a retry loop that
    collapses one way in memory and another way in a query would put the same
    behaviour in two different variants, and the drift monitor would call the
    difference news.
    """
    collapsed: list[str] = []
    repeats = 0
    for act in raw:
        base = collapsed[-1].removesuffix(LOOP_MARK) if collapsed else None
        if base == act:
            if not collapsed[-1].endswith(LOOP_MARK):
                collapsed[-1] = act + LOOP_MARK
            repeats += 1
        else:
            collapsed.append(act)
    return tuple(collapsed), repeats


def case_key(e: Event, unit: str) -> str:
    """The identity of the thing being analysed, session or run."""
    return e.case_id if unit == "session" else f"{e.case_id}#{e.run_index}"


def abstract(events: list[Event], unit: str = "session") -> list[Case]:
    """Group events into cases and abstract each into a variant path.

    Abstraction decisions (what M0 tests): activity = tool name; call_llm does
    not enter the path; consecutive repeats of one activity collapse into a
    single `activity ⟲` element so retry loops form one variant per shape,
    not one variant per repeat count.

    `unit` chooses what a case *is*. `session` is the historical meaning and
    stays the default, so every existing number is unaffected. `run` splits a
    conversation at each user message — one prompt and everything it caused —
    which is the unit a question-first view needs: one session where somebody
    asks three unrelated things is three behaviours, and averaging them was
    hiding all three.
    """
    if unit not in ("session", "run"):
        raise ValueError(f"unknown unit {unit!r}; expected session or run")
    by_case: dict[str, list[Event]] = {}
    for e in events:
        by_case.setdefault(case_key(e, unit), []).append(e)

    cases: list[Case] = []
    for cid, evs in by_case.items():
        raw: list[str] = []
        c = Case(cid, (), ())
        c.events = evs
        # every span in a trace shares one sampling decision, so the case's
        # weight is the weight of its events, not their sum
        c.weight = max((e.weight for e in evs), default=1.0)
        for e in evs:
            if e.failed:
                c.failed_steps += 1
                if e.error_type and e.error_type not in c.error_types:
                    c.error_types.append(e.error_type)
            if e.kind == "call_llm":
                c.llm_steps += 1
                tin = e.in_tokens or 0
                tout = e.out_tokens or 0
                c.tokens_in += tin
                c.tokens_out += tout
                c.cached += e.cached_tokens or 0
                c.llm_token_series.append(tin + tout)
                if c.cost is not None:
                    sc = step_cost(e.provider, e.model, tin, tout)
                    c.cost = None if sc is None else c.cost + sc
            elif e.kind == "execute_tool":
                raw.append(e.activity)
            elif e.kind == "agent_finish" and e.outcome:
                c.outcome = e.outcome
        c.raw_path = tuple(raw)
        c.path, c.repeats = collapse(raw)
        c.turns = max((e.turn_index for e in evs), default=0) + 1
        # `if e.ts` would discard a legitimate timestamp of zero and make this
        # disagree with the SQL path, which does not.
        starts = [e.ts for e in evs if e.ts is not None]
        ends = [e.ts + (e.duration_ns or 0) for e in evs if e.ts is not None]
        c.duration_ns = (max(ends) - min(starts)) if starts else None
        # An explicit `aelio.outcome` always wins: the app knows better than we
        # do. Absent one, a case with a failed step is not an unknown outcome.
        if c.outcome is None and c.failed_steps:
            c.outcome = "error"
        cases.append(c)
    return cases


def median(xs):  # small helpers shared by variants/findings
    return statistics.median(xs) if xs else 0


def p95(xs):
    if not xs:
        return 0
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(0.95 * len(s))) )]
