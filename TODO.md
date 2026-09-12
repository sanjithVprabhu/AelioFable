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

## P0 — residue

### 1. GenAI operations: two loose ends

The bulk of this shipped (see the DONE note below): the eighteen GenAI
operations become events, and path membership follows `PATH_BEARING`. Two
sub-parts of the original item did not, and this entry exists so they are not
lost inside a section marked done:

- **`path_operations` is not configurable.** `PATH_BEARING` is a hardcoded
  frozenset in `aelio.ir`. The original item asked for it in config precisely
  so the choice is inspectable rather than buried — whether `retrieval` enters
  a variant path is a modelling decision an operator may reasonably disagree
  with, and today they would have to edit the source to act on that.
- **Two attribute families are still unread**: `gen_ai.retrieval.top_k` and
  `gen_ai.memory.record.id` / `.record.count`. The other four
  (`data_source.id`, `retrieval.query.text`, `memory.store.id`,
  `memory.query.text`) are read.

### 2. Failure as a first-class signal — DONE (spans and logs)

**The span half is done.** `flatten()` now reads all three span signals via
`span_failure()`: `status.code == STATUS_CODE_ERROR` (both the numeric and the
enum-name encoding — real Pydantic AI writes the *string*), the `error.type`
attribute, and `exception` span events. `Event` carries `failed: bool` and
`error_type`; `Case` carries `failed_steps` and `error_types`, and a case with
a failed step and no explicit `aelio.outcome` now reports `outcome="error"`
instead of `None`. `Quality.error_spans` is surfaced in the data-quality panel,
which states "no span reported a failure" rather than showing a silent zero —
a log carrying no error signal at all and a genuinely clean run are not the
same thing.

`STATUS_CODE_UNSET` is explicitly not an error. A recorded exception counts
even when the status is OK: the framework may have caught it, but the step
still raised, and "a tool threw and the agent recovered" is the fact an audit
wants. Verified against real SDK output, not hand-built OTLP — a shop agent
with a genuinely raising tool over 40 sessions: 8 error spans, `TimeoutError`
extracted, 4 of 40 cases marked failed, and the finding fired at
`check_inventory fails 50% of the time`.

The finding is **weighted**, unlike its neighbours in `findings.py`, and
deliberately: tail policies routinely keep every errored trace and sample the
rest, so a raw ratio of retained rows overstates the failure rate by exactly
the sampling factor.

**Found while doing it, and fixed:** redaction only ever walked
`span["attributes"]`, so `exception.message` and `exception.stacktrace` were
written to the spool in full — local file paths, source lines, and whatever
argument the exception quoted. `redact()` now strips span-event content too.
`exception.type` stays, because it is the signal rather than content.

**The log half is done too.** OpenTelemetry is deprecating the Span Events API
in favour of log-based events correlated by trace context, so `/v1/logs` is
not a discard endpoint — it is where the failure signal is moving. `flatten()`
now reads exception LogRecords and joins them: on `(trace_id, span_id)` to the
step that raised, or on `trace_id` alone to `agent_finish`, because a record
that names no span failed the run without saying which step and picking one
would be invention. Unjoinable records are counted in
`Quality.unjoined_log_exceptions` rather than dropped.

Detection covers three spellings — the `EventName` field (`exception` or a
namespaced `….exception`), the older `event.name` attribute, and the presence
of `exception.type`. **The third is the one that matters in practice**:
verified against a real `opentelemetry-sdk` 1.44 `LoggingHandler`, which sets
`eventName: null` and identifies the record by `exception.type` alone. That
same run leaves the span with *no* status and *no* exception event, so a
trace-only reader sees six healthy cases where three failed.

Redaction extends to logs: the record `body` goes entirely (an exception body
is usually the message or the whole stacktrace) along with
`exception.message` / `exception.stacktrace`. `exception.type` and the ids
stay — they are the signal and the join key. `code.file.path` and friends are
deliberately kept; the rationale is in `redact_logs`.

Severity is deliberately unused: 17-vs-13 (unhandled vs handled) does not
change whether the step raised, and relying on it would drop records from
emitters that do not set it.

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

## ✅ DONE — conversation scoping in the MCP gate (was unlogged; found 2026-09-09)

`aelio-gate` keyed all rule state on one `session_id` fixed for the life of the
proxy process. Once `verify_eligibility` had run for one customer, R-01 was
satisfied for **every customer after them** — the shipped integration path
silently under-enforced the rule the whole demo is built on, from the second
conversation onward.

Why nothing caught it: `run_shop.py` and `live_demo.py` call the `Gate` library
directly with a real per-case session id. The demos exercised a code path the
product does not ship. **The thing being demoed was not the thing being
shipped**, and no amount of testing the demo would have found it.

Fixed by resolving a session per message: `params._meta["aelio/session"]` when
the harness sends one (the only option that survives interleaved
conversations), else a process id rotated on every MCP `initialize`. The
fallback is announced at startup instead of being silent, and
`--require-session` refuses calls that cannot be scoped — an allow you cannot
tie to a conversation is an allow nobody can stand behind. Seven tests in
`tests/test_mcp_server.py` drive the real subprocess.

## ✅ DONE — the store was lossy (was unlogged; found 2026-09-09)

`weight` and `result_hashes` were the only two `Event` fields missing from
`COLUMNS`, so both were dropped on write. Measured consequences:

```
sampled log, refunds kept in full, routine traffic 1-in-10
  analyzed from the spool : refunds are  9.1% of traffic
  analyzed from the store : refunds are 50.0% of traffic
IR data-dependency edges
  from the spool : 8        from the store : 0
```

The first is the sampling overstatement the sampling milestone existed to
remove, reintroduced one layer down; the second silently deletes the data-flow
layer `IR-SPEC.md` describes. Both matter because the README recommends the
store for exactly the long-running case (`aelio store --append` on a timer,
then `analyze ./store`) — the documented production path was the broken one.

The test that should have caught it compared ten hand-listed fields.
`test_roundtrip_preserves_every_event` now enumerates the dataclass, so a field
added later is covered the day it is added.

## ✅ DONE — the price map was wrong, not just small (found 2026-09-09)

Two of four built-in rates were materially wrong: `claude-opus-5` was priced at
$15/$75 against an actual $5/$25 — a **3x overstatement** — and
`claude-sonnet-5` at $3/$15 against $2/$10. Nothing could surface this: a wrong
rate produces a confident, plausible dollar figure, and every number downstream
inherits it.

Rates corrected against the published first-party table and pinned by test, the
map dated (`PRICES_AS_OF`) and versioned so a stored figure is attributable to
the rates that produced it, and the current Claude lineup added. The structural
half — a built-in table can only cover the models its authors knew about — is
`--prices rates.yaml` / `$AELIO_PRICES`, merged over the built-ins, which also
covers negotiated enterprise rates that are not list prices.

Still open: no non-Anthropic rate here is first-party-verifiable, and
`openai/gpt-5` is inherited rather than checked.

---

## P1 — friction that costs trials

### 3. ✅ DONE — accept `/v1/metrics` and `/v1/logs`

A collector configured with all three pipelines POSTs to all three paths, and
the intake used to return **404** for two of them — filling the customer's
collector logs with export failures and triggering retry/backoff during
exactly the evaluation window where it looks broken.

Both are now served. `/v1/metrics` is accepted, counted and discarded;
`/v1/logs` is accepted, redacted and spooled as `logs-*.json`, and its
exception records become the failure signal (item 2). `/healthz` reports
`logs_received` and `metrics_discarded`, so "is it getting my data" is
answerable without reading the spool. An unserved path still 404s and names
what *is* served.

Metrics stay unused on purpose: `gen_ai.client.token.usage` is a
pre-aggregated histogram, so case identity is gone — it can say spend rose, it
can never say *variant 12 is 3% of traffic and 22% of the bill*. Discarding
them is the design, and saying so beats a silent 404.

Still open from this item: the collector snippet in the docs.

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

### 6. ✅ DONE — drift monitor

`aelio drift <source> --baseline b.json [--spec rules.yaml] [--update]
[--webhook URL]`. All three pieces from the original item exist: a persisted
baseline (`aelio/drift.py`, tmp-then-rename, so a half-written file cannot
alert on everything next run), a novelty test with a `--min-cases` frequency
threshold, and webhook delivery shaped for Slack (`text` to render, `drift` to
parse). Exit code 1 on alert, so cron and CI act without parsing stdout.

**The piece the original item did not name, and the one that decides whether
anyone keeps the channel open: an immaturity guard.** A baseline below 50 cases
has not saturated its discovery curve, so every behaviour is "never seen
before" — alerting there produces forty alerts on day one and an ignored
channel by day three. That state reports as *immature*: novelty is still
computed and recorded, `alerting` is false.

Shares are weighted throughout. Drift is a question about proportions, and a
tail policy that keeps every error would otherwise manufacture drift out of its
own retention rules.

Verified on real traces, not fixtures — baseline recorded from 80 ungated shop
cases, checked against the same agent behind the gate:

```
3 never-seen behaviours over 80 cases
  NEW    6 cases   7.5%  lookup_order > search_kb ⟲ > escalate_to_human > send_reply
  NEW    3 cases   3.8%  lookup_order > issue_refund > verify_eligibility > issue_refund > …
  NEW    1 case    1.2%  lookup_order > check_inventory > verify_eligibility > apply_discount > …
  GONE   was 10.0%       lookup_order > search_kb ⟲ > send_reply > close_ticket
```

It found what enforcement did to the agent without being told enforcement had
been switched on. Which makes item 8 (deploy-triggered behavioural diff) mostly
a matter of calling this from CI with a per-release baseline.

Still open: `absent_variants` ("was 10% of traffic, now gone") is computed and
printed but does not itself raise the alert — only new, shifted and
newly-violated do. Whether a disappearance should page someone is a product
decision nobody has made yet.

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

- **Analysis is O(dataset) in RAM — halved, not solved.** Measured 2026-09-09
  on 20,000 cases / 249k events. The event path costs **469 MB** of marginal
  resident memory (1.9 KB per event) and 4.0s. `aelio.query.case_summaries`
  computes the same cases as DuckDB aggregates over the store: **87 MB**
  marginal (4.4 KB per case), 0.48s — 5.4x less memory, 8.4x faster, and a
  byte-identical drift baseline. `aelio drift` over a store uses it
  automatically.

  What remains: it is still O(**cases**) rather than O(1), because every case
  row lands in Python. ~4.3 GB extrapolated at 1M cases, against ~23 GB for the
  event path. The next step is streaming case rows in batches rather than
  fetching them all, which the query already permits.

  **Findings and divergence still need the event path**, and that is not an
  oversight to fix later by extending the query: value and freshness rules read
  tool arguments and per-step timestamps, and two findings read per-event model
  and failure detail. `analyze --spec` therefore stays on the object path. The
  cost of pretending otherwise would be a weaker report that looks complete.
- **No spool retention or compaction.** `--append` grows for ever; nothing
  ages parts out or rolls them up.
- **MCP transport is stdio only** — no streamable HTTP server yet.
- **Intake auth is one shared bearer token** — no tenancy, no per-team
  isolation, no key rotation.
- **Gate session state is in memory** — lost on restart; needs a state adapter
  for horizontal scale. (Conversation *scoping* is fixed; durability is not.)
- **Mid-session topic change pollutes a case**, because the session is the
  case boundary. Documented in the spec as a v1 limitation.
- **Freshness uses tool-run timestamps**, not per-argument read times.
- **Span links unused** — no framework emits them for agents yet.
