# Aelio — Backend Reference

**2 September 2026 · aelio 0.1.0 · describes the code as built, not as planned**

Aelio's backend is one pipeline and one enforcement engine sharing a single
rule model. The pipeline turns raw OpenTelemetry spans into behavioural
variants, findings, and a declared-vs-actual divergence report. The engine
applies the same rules at tool-dispatch time and writes its decisions back as
telemetry. ~1,100 statements of Python across two packages (`aelio`,
`aelio_gate`), 62 tests, 95% line coverage, Apache-2.0.

```
                    ┌─────────────  OBSERVE  ─────────────┐
folder of OTLP JSON ─┐
live OTLP/HTTP ──────┼─► convert/flatten ─► Event log ─► abstract ─► Case list
ABM/XES CSV ─────────┘   (events.py)        (+Quality)   (loop collapse)
                                                              │
                    ┌─────────────  GROUP & DECIDE  ──────────┤
                    variant table · findings · XES export ◄───┤
                    (variants.py, findings.py, xes.py)        │
                    divergence: declared YAML vs mined rules ◄┘
                    (constraints.py, mining.py, divergence.py)
                                                              │
                    ┌─────────────  ENFORCE  ─────────────────┘
                    Gate: pre-call tool filtering + post-call checks
                    (aelio_gate/gate.py, proxy.py) ─► decision audit spans
```

---

## 1. Ingestion — three doors in, zero agent-side code

### 1.1 Live OTLP/HTTP endpoint (`aelio/intake.py`)

`aelio ingest --out SPOOL [--host] [--port 4318] [--token SECRET]` runs a
threaded HTTP server compatible with any OTel collector or SDK exporter:

- **`POST /v1/traces`** accepts both wire encodings: `application/json`
  (parsed directly) and `application/x-protobuf` (decoded via
  `opentelemetry-proto` → `MessageToDict`, yielding the same camelCase JSON
  the reader consumes). Verified against the stock OpenTelemetry Python SDK's
  protobuf exporter in the test suite.
- **Auth**: optional bearer token; wrong/missing token → 401, counted in a
  `rejected` counter.
- **Spooling**: each accepted batch is written as one JSON file via
  write-to-`.tmp`-then-`os.replace` — atomic, so a concurrent `aelio analyze`
  never sees a partial file. Sequence-numbered, millisecond-stamped names.
- **Hostility handling**: empty body → 400, >32 MiB → 413, undecodable → 400,
  wrong content type → 415, wrong path → 404 — all JSON error bodies, service
  stays up (tested with concurrent garbage + valid traffic).
- **`GET /healthz`** liveness with received-batch count.

### 1.2 Folder reader (`aelio/convert.py`)

`read_folder(path)` loads every `*.json` in a directory, skipping (and
naming) unreadable files rather than failing; returns `ConvertResult(events,
quality, files_read, files_skipped)` with an `ok` predicate the CLI turns
into a friendly cold-start message.

### 1.3 External log adapter (`aelio/loaders.py`)

`load_abm_csv` maps ABM/XES-flavoured CSV event logs (the format of the SAP
Signavio *Agent Behavior Mining* paper's public dataset) into the same Event
stream. Format adapters translate encodings only — the abstraction downstream
is identical for every source, which is what made Gate M1 a legitimate test.

---

## 2. Normalization — spans to a flat event log (`aelio/events.py`)

### 2.1 Attribute reading across generations and encodings

`attr_value()` resolves an attribute across **both** OTLP JSON encodings
(`stringValue`/`string_value`, camelCase/snake_case document keys) and
**both** GenAI semconv generations:

| Concept | New convention | Old convention (also read) |
|---|---|---|
| provider | `gen_ai.provider.name` | `gen_ai.system` |
| input tokens | `gen_ai.usage.input_tokens` | `gen_ai.usage.prompt_tokens` |
| output tokens | `gen_ai.usage.output_tokens` | `gen_ai.usage.completion_tokens` |
| cached tokens | `gen_ai.usage.cached_input_tokens` | `gen_ai.usage.cache_read_input_tokens` |
| model | `gen_ai.response.model` | `gen_ai.request.model` |

Tested property: the same logical trace expressed in either generation (or a
mix) produces byte-identical event logs.

### 2.2 Event model

Follows the ABM event model: `agent_start`, `call_llm`, `execute_tool`,
`agent_finish` (plus `prompt`/`transfer_to_agent` from CSV logs). Operation
detection uses `gen_ai.operation.name` first, span-name prefixes as fallback.
Each `Event` carries case id, kind, activity, ns timestamp, token quadruple
(in/out/cached, `None` when absent — never 0), provider, model, raw tool
arguments (string), and outcome.

**Case identity**: one case = one session. The root `invoke_agent` span's
`session.id` or `gen_ai.conversation.id` names the case; every span in that
trace joins it; spans with no resolvable root are counted as orphans and
grouped by trace id. Verified against real Pydantic AI instrumentation, which
supplies `gen_ai.conversation.id` natively.

### 2.3 Data quality as a first-class output

`Quality` counts total/LLM/tool/unmapped/orphan spans and LLM spans with
complete usage. `usage_complete_ratio` drives the report's quality tile.
Design rule throughout the backend: **missing data is `unknown`, never
zero** — missing usage stays `None`, unpriced models make spend `unknown`.

### 2.4 Activity abstraction (the decision M0 tested)

`abstract()` groups events into `Case`s and derives two paths per case:

- `raw_path`: the exact tool sequence (used by rule evaluation and mining);
- `path`: the **variant key** — tool activities only (`call_llm` never enters
  the path), with consecutive repeats of one activity collapsed into a single
  ``activity ⟲`` element. A 3× retry and a 7× retry are the *same shape*, so
  retry loops form one variant instead of exploding into noise; the collapsed
  repeat count is kept per case for the loop-tax finding.

Cases also accumulate token totals, the per-step LLM token series (for
context-growth detection), cached totals, a `None`-propagating cost, and the
outcome.

---

## 3. Cost model (`aelio/pricing.py`)

Tokens are the primary unit; dollars are derived. A versioned
`PRICE_MAP[(provider, model)] → ($/1M in, $/1M out)` prices each LLM step.
Two deliberate behaviours:

- **Wrapper-provider fallback**: gateways and harnesses report providers like
  `openrouter`, `bedrock`, `function` while the model id stays authoritative,
  so an unmatched (provider, model) falls back to a model-name-only match.
- **Unknown stays unknown**: an unpriced model makes the step cost `None`,
  which poisons the case cost to `None`, which renders as `unknown` — Aelio
  reports lossy telemetry rather than quietly guessing.

---

## 4. Variant analytics (`aelio/variants.py`)

`variant_table()` groups cases by abstracted path and emits, per variant:
case count, traffic share, median and p95 tokens per case (median first —
the tail otherwise swamps every row), median cost/case, total attributed
spend, spend share, `spend_known` flag, and sample case ids. Variant ids are
assigned by frequency rank (V1 is always the modal path) but the table sorts
by attributed spend by default — the product's headline is "variant X is
3% of your traffic and 22% of your bill."

Scale: measured **1,029,458 spans → 90,000 cases → variants in ~6 s** of
pipeline time on a laptop, pure Python.

---

## 5. Findings engine (`aelio/findings.py`)

Six detectors, each emitting severity, a numbers-first sentence, token/cost
impact, and real session ids to click into:

1. **Expensive tail variants** — share < 5% of traffic but spend share > 2×
   traffic share (and > 2% of the bill).
2. **Loop tax** — cases with collapsed repeats; tokens attributed to repeats
   pro-rata, priced when possible.
3. **Context growth** — cases (≥4 LLM steps) whose final step is ≥2× the
   first; fires when they exceed 5% of the log. Invisible per-trace, obvious
   in aggregate.
4. **Cache destruction** — cached/input ratio < 30% across multi-step cases,
   with an explicit caveat when telemetry may simply not report cached
   tokens.
5. **Model mismatch** — expensive models invoked on steps under 500 tokens.
6. **Wasted spend** — cases whose outcome is failure/escalation/abandonment,
   totalled.

Ranked by severity then impact.

---

## 6. Constraint model (`aelio/constraints.py`)

One rule vocabulary shared verbatim by offline evaluation, mining, and the
runtime gate. Human-readable YAML, hand-writable on day one (the cold-start
answer), versioned in the customer's own repo:

| Type | Shape | Semantics |
|---|---|---|
| `precedence` | `require: A, before: B` | every occurrence of B needs an earlier A in the case |
| `prohibition` | `never: X, after: Y` | X must not occur after the first Y |
| `value` | `assert: tool.arg <= tool.arg` (`<,>,>=,==` too) | checked against a per-case fact ledger built from numeric tool arguments, per step and in order |
| `freshness` | `fact: tool.field, max_age: 60s, before: B` | the fact's source tool must have run within the window before each B |
| `cost` | `per_case_tokens: N` / `max_tool_repeats: N` | case token ceiling / max consecutive runs of one tool |

The parser validates every entry and raises `SpecError` naming the offending
rule and the missing field. `evaluate()` returns per-rule applicability, held
ratio, and the concrete violating case ids. On ground-truth data the engine
recovers planted violation counts **exactly**.

Privacy invariant: facts come from tool names and arguments only. No prompt
or message text is ever read, stored, or evaluated.

---

## 7. Constraint mining (`aelio/mining.py`)

DECLARE-style counting over case paths, deliberately strict (support ≥ 10,
confidence ≥ 98%) so output reads as obviously correct business rules or
nothing:

- **init** — the same activity starts every case;
- **precedence(A,B)** — over cases containing B;
- **not-succession(A,B)** — *applicable only where A and B co-occur*: a pair
  that never co-occurs would make the rule vacuously true (that is a
  co-existence property, not an ordering one — a lesson a shuffled-noise test
  taught the miner);
- **value invariants** — numeric argument pairs of one tool where
  `x ≤ y` held across the log, mirror-deduplicated.

Verified properties: recovers planted rules from ground truth at ≥99%
confidence; emits **zero** structural rules on label-shuffled noise; on the
ABM paper's real log produces five rules, all human-validated as correct
(e.g. `check_inventory before update_stock`).

---

## 8. Divergence (`aelio/divergence.py`)

`diverge(declared, cases)` = the product's core artifact: every declared rule
evaluated over the log (held %, violation counts, example cases), plus
mined-but-undeclared suggestions — with declared/mined matching that treats
`prohibition` and `not_succession` as the same semantics so a declared rule
is never re-suggested. This is the "you declared X, your agent actually does
Y" conversation, and it doubles as conformance evidence.

---

## 9. The enforcement gate (`aelio_gate/`)

### 9.1 Session state (`gate.py`)

Per-session, lock-protected: the tool **sequence** so far, a **fact ledger**
(`tool.arg → (value, ts)`), per-tool last-run timestamps, a token counter,
and the decision log. Sessions are fully isolated (tested with 100 parallel
threads; an untouched session still blocks).

### 9.2 Pre-call: tool filtering

`filter_tools(session, tools)` removes tools whose sequence rules are unmet —
if verification hasn't happened, `issue_refund` is not in the schema the
model sees. The gentler intervention: the model never faces the temptation.

### 9.3 Post-call: checks and structured blocks

`check_call(session, tool, args)` applies, in order: sequence rules
(precedence/prohibition), value rules (this call's arguments merged with the
ledger), freshness windows, the case token ceiling, and consecutive-repeat
caps. A block returns:

```json
{"error": "constraint_violation", "rule": "R-01",
 "message": "issue_refund requires verify_eligibility earlier in this case.",
 "recoverable": true, "suggestion": "Call verify_eligibility first."}
```

Never a crash — and demonstrably **machine-recoverable**: the demo agents
recover from every rule type by parsing this payload alone (insert the
prerequisite, clamp the argument to the limit named in the message, stop
repeating), with no per-rule client code.

### 9.4 Audit write-back

Every decision (allow/warn/block) is recorded and exportable via
`decision_spans()` as OTel-shaped `aelio.gate.decision` spans carrying
verdict, rule id, tool, and session — enforcement generates its own audit
record, in the same stream Aelio analyzes. Blocked *attempts* therefore
remain visible in traces and divergence counts by design: the trail shows
the agent tried and the gate stopped it.

### 9.5 The proxy core (`proxy.py`)

A transport-agnostic MCP-style JSON-RPC handler: `tools/list` answers with
the filtered tool set; `tools/call` checks, then either forwards to the
injected backend and records, or returns the structured error as the tool
result (`isError: true`) — a blocked call **never reaches the tool server**
(tested). Unknown methods get a clean `-32601`. Wiring this to stdio or HTTP
is a thin shell; the enforcement logic lives here either way.

**Performance**: decisions are dictionary lookups and comparisons —
CI-asserted p99 < 5 ms, measured in the tens of microseconds, against tool
calls that inherently follow seconds of LLM latency.

---

## 10. Outputs

- **CLI** (`aelio/cli.py`): `generate` (seeded synthetic ground-truth
  traces), `analyze` (folder or CSV → terminal summary, `--spec` divergence,
  `--report` HTML, `--xes` export, `--title`, `--top`), `ingest` (the live
  endpoint). Cold starts produce hints, broken specs produce named errors,
  exit codes are meaningful.
- **HTML report** (`aelio/report.py`): a single self-contained file — stat
  tiles with the usage-quality bar, the spend-ranked variant table with
  loop marks, findings cards, the divergence table with green-zero held
  rules, and mined suggestions. The e2e test parses the emitted HTML and
  asserts its numbers equal the pipeline's, so report and engine cannot
  drift.
- **XES** (`aelio/xes.py`): standard XES export, round-trip-verified through
  PM4Py, so any process-mining tool can consume Aelio's event logs.
- **Synthetic rig** (`aelio/synth.py`): the ground-truth generator (seven-tool
  support process, deviations planted at known rates, exact loop pricing) —
  both the demo data source and the spine of the whole test strategy.

---

## 11. Guarantees, numbers, and honest limits

**Verified guarantees**: deterministic generation per seed; token accounting
exact end-to-end; `unknown` never rendered as 0; blocked calls never execute;
session isolation; atomic spool files; both semconv generations identical;
XES/PM4Py interop; report numbers equal pipeline numbers.

**Numbers**: 62 tests / 0 failures; 95% line coverage (gate and proxy 100%);
1M spans → 90k cases in ~6 s; gate p99 well under 5 ms; validated on the ABM
paper's real 371-case log and on live Pydantic AI 2.37 traces over protobuf
OTLP.

**Instrumentation coverage** (verified against spans captured from live
libraries, not from documentation):

| Library | Convention it emits | Status |
|---|---|---|
| Pydantic AI 2.37 (Logfire) | OTel GenAI, native | ✅ fixture-tested |
| OpenLLMetry / Traceloop 0.62 | OTel GenAI (migrated) + `traceloop.*` extras | ✅ fixture-tested |
| OpenInference 0.1.73 (Phoenix) | **No `gen_ai.*` at all** — `openinference.span.kind` routes, `llm.*` / `tool.*` carry the payload | ✅ fixture-tested via a dedicated adapter |
| OpenAI Agents SDK | Its own tracing format, not OTel | ✗ needs a format reader |

**Known limits**: freshness uses tool-run timestamps, not per-argument read
times; the OpenAI Agents SDK needs its own format reader (it does not emit
OTel); intake protobuf requires `opentelemetry-proto` (JSON always works);
warn-level rule modes and constraint hot-reload are gate-core capabilities not
yet surfaced in config. **The raw spool stores accepted batches verbatim**, so
content-bearing attributes land on disk even though no analysis reads them —
redact at the exporter until an intake-side allowlist ships.
