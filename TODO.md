# Aelio — backlog

Ordered by what blocks adoption, not by effort. Each item says *why*, because a
reason that no longer holds is how you know to delete the item.

---

## ✅ DONE — sampling correction (was P0 #0)

Counting retained rows made every frequency claim wrong. Demonstrated on 4,000
cases under a realistic tail policy — refund traces kept in full, everything
else sampled 1-in-10:

```
refunds as a share of traffic
   counting rows (wrong) : 17.3%
   weighted (correct)    :  2.1%
```

An 8x overstatement of exactly the deviant behaviour the product exists to
surface. `aelio/sampling.py` parses the W3C `tracestate` `ot=th:<hex>`
threshold (left-aligned, trailing zeros omitted) into
`adjusted_count = 2^56 / (2^56 - T)`; shares, spend and the process map are
weighted by it.

Reported rather than guessed: `None` means *no weight recoverable*, which is
distinct from a weight of 1, and the console says "sampled · ~10% of traffic
retained" instead of presenting estimates as counts. Implausible weights are
clamped at 1,000,000 and counted — one span may legally claim to represent 2^56
cases, which would otherwise swamp every aggregate.

## ✅ DONE — truncation signals (was P0 #0b)

`droppedAttributesCount` / `droppedEventsCount` / `droppedLinksCount` are read
and surfaced. A non-zero count means the span is incomplete and anything
concluded from it is suspect.

---

## P0 — the converter is lying about coverage

### 1. Handle the remaining GenAI operations

`flatten()` maps four operations: `invoke_agent`, `chat`, `execute_tool`,
`gate_decision`. The GenAI enum defines **eighteen**. Everything else falls
through to `unmapped_spans` and is silently dropped:

```
retrieval · embeddings · plan · create_agent · invoke_workflow
text_completion · generate_content · fetch_response
create_memory · search_memory · update_memory · upsert_memory
delete_memory · create_memory_store · delete_memory_store
```

**Why it matters:** a RAG agent is partly invisible — two cases that retrieved
completely different things look identical, because retrieval never enters the
path. And the data-quality panel shows a high unmapped count on exactly those
agents, which reads as "this tool doesn't understand my traces."

**The design decision, to be made explicitly rather than by accident** — which
operations become path activities, and which are recorded but path-neutral:

| Operation | Proposal | Reasoning |
|---|---|---|
| `retrieval` | **in the path** | a decision the agent made; changes behaviour |
| `search_memory`, `create_memory`, `update_memory`, `upsert_memory`, `delete_memory` | **in the path** | memory reads/writes are behaviour, and this is how memory becomes visible at all |
| `create_memory_store`, `delete_memory_store` | recorded, path-neutral | lifecycle, not per-case behaviour |
| `plan` | **in the path** | explicit planning steps are the most behavioural thing an agent does |
| `invoke_workflow`, `create_agent` | recorded, path-neutral | structural, like `agent_start` |
| `embeddings` | recorded, path-neutral | mechanical substep; would explode path cardinality |
| `text_completion`, `generate_content`, `fetch_response` | treat as `call_llm` | same thing, different provider vocabulary |

Make it configurable (`path_operations` in config) with these as defaults, so
the choice is inspectable rather than buried.

Also add the matching attribute families: `gen_ai.data_source.id`,
`gen_ai.retrieval.query.text`, `gen_ai.retrieval.top_k`,
`gen_ai.memory.store.id`, `.record.id`, `.record.count`, `.query.text`.

### 2. Failure as a first-class signal — from spans *and* logs

Currently failure is inferred from an outcome attribute. Three OTel-standard
signals are ignored:

- **span `status`** (`STATUS_CODE_ERROR`) and **`error.type`** (Stable). Note
  `STATUS_CODE_UNSET` is *not* an error, and `error.message` is deprecated.
- **`exception` span events** — `exception.type`, `.message`, `.stacktrace`.
- **exception LogRecords** — see below.

**The catch, and it revises the "logs are useless" position:** OpenTelemetry
is **deprecating the Span Events API** (`AddEvent`, `RecordException`) in
favour of log-based events correlated by trace context, and the
exceptions-on-spans semantic convention is already marked Deprecated in favour
of exceptions-in-logs. The OTLP wire field is retained, so both forms will
exist for years.

Consequence: exceptions must be read from **both** `Span.events[name ==
"exception"]` **and** correlated LogRecords (`EventName` ending `.exception`,
severity 17 unhandled / 13 handled, joined on `TraceId`/`SpanId`). Which means
`/v1/logs` is not purely a discard endpoint — it is the future home of the
failure signal. Revise item 3 accordingly.

Add `failed: bool` and `error_type` to `Event`, plus a finding for tool
failure rates per activity.

---

## ✅ DONE — control dependencies (was P0b)

`find_parallelizable` reported 434 pairs on 120 real cases, nearly all wrong,
because it only knew **data** dependencies. A model call between two tools
means the agent saw the first result before choosing the second — a control
dependency, and it forbids reordering just as firmly.

Implemented as `_resolve_control_flow`: everything observed before a model call
becomes visible to it, so every later path-bearing operation depends on it.
Deliberately conservative — claiming two steps are parallelizable when they are
not is the expensive error.

Result on the same 120 cases: **434 → 0 findings, 1,137 control edges**. Zero
is correct here: the shop agent decides every step through the model, so
nothing is parallelizable. Verified non-vacuous against a genuine fan-out,
where it still fires.

## ✅ DONE — the remaining GenAI operations (was P0 #1)

`retrieval`, `embeddings`, `plan`, memory operations, handoffs and workflows
now become events instead of being counted as unmapped and dropped. Path
membership follows `PATH_BEARING` in `aelio.ir`, and non-tool operations take
their operator from the data source: `retrieval:policies` becomes
`RETRIEVE:POLICIES`, so two retrievals against different corpora are different
behaviours rather than one anonymous step.

---

## P1 — friction that costs trials

### 3. Accept `/v1/metrics` and `/v1/logs` with 200

A collector configured with all three pipelines POSTs to all three paths. The
intake returns **404**, which fills the customer's collector logs with export
failures during exactly the evaluation window where it looks broken.

Accept both paths, return 200, discard the body, count them, and mention the
counts on shutdown. Document "route traces to Aelio" in the collector snippet.

Metrics stay unused on purpose: `gen_ai.client.token.usage` is a
pre-aggregated histogram, so case identity is gone — it can say spend rose, it
can never say *variant 12 is 3% of traffic and 22% of the bill*.

### 4. Onboarding: make "point it at us" literally one paste

- A copy-paste OTel Collector config, showing **fan-out** — Aelio *alongside*
  their existing exporter, not instead of it. This kills the "we already use
  Langfuse" objection before it is raised.
- Per-framework snippets: Pydantic AI, LangGraph (OpenInference and
  OpenLLMetry), Google ADK, Vercel `@ai-sdk/otel`, CrewAI, raw SDKs.
- `aelio init --framework langgraph` that prints the right snippet instead of
  making someone find it.

### 5. OpenAI Agents SDK bridge

The one popular framework where "point your collector at us" does not work —
it emits its own format, not OTel. It exposes `add_trace_processor()`; write a
processor that translates its trace objects into OTLP spans. Same shape of
work as the OpenInference adapter.

---

## P2 — the strategic direction (see the competitive research)

### 6. Drift monitor — the trigger the product currently lacks

Continuous conformance plus **"a behavioural variant appeared that has never
been seen before."** This is the only alert in the category that requires
*structural* clustering, which is why no competitor can ship it without
rebuilding their analysis layer — everyone else clusters semantically.

Needs: a persisted baseline of known variants, a novelty test with a frequency
threshold, and a delivery channel (Slack/webhook). The store's append mode is
the foundation; the baseline is the missing piece.

### 7. Read promptfoo assertion syntax

`trajectory:tool-sequence`, `trajectory:tool-args-match`,
`trajectory:tool-used`. ~350k developers already author these. Reading their
YAML turns onboarding from "write a spec" into "point at your existing
config", and positions Aelio as the production half of a tool that only runs
at eval time.

### 8. Deploy-triggered behavioural diff

"This release introduced 3 variants that did not exist before." Attaches a
cause to a drift alert, which makes it actionable rather than merely alarming.

---

## P3 — known gaps, disclosed rather than hidden

- **MCP transport is stdio only** — no streamable HTTP server yet.
- **Gate session state is in memory** — lost on restart; needs a state adapter
  for horizontal scale.
- **Mid-session topic change pollutes a case**, because the session is the
  case boundary. Documented in the spec as a v1 limitation.
- **Freshness uses tool-run timestamps**, not per-argument read times.
- **Span links unused** — no framework emits them for agents yet.
