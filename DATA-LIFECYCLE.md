# Aelio — The Data Lifecycle

**What happens to one trace, stage by stage, with the real shapes at each step.**

Every JSON block below is *actual captured output* from `demo/run_shop.py`
(120 sessions of the shop-support agent), snapshotted to
`demo/lifecycle/lifecycle-sample.json`. Nothing here is illustrative.

```
agent emits          1,950 OTel spans
      │  OTLP/HTTP (protobuf or JSON) · folder · CSV
      ▼
① INTAKE            accepted batches
      ▼
② SPOOL             N JSON files on disk        ← the only durable raw copy
      ▼
③ NORMALIZE         2,070 Events                ← flat, ordered, typed
      ▼
④ ASSEMBLE          120 Cases                   ← one case = one session
      ▼
⑤ ABSTRACT          11 variant paths            ← the collapse that makes it readable
      ▼
⑥ ANALYSE           variant table · findings · DFG
      ▼
⑦ GOVERN            declared rules vs observed · mined rules
      ▼
⑧ ENFORCE           gate decisions at dispatch
      ▼
⑨ AUDIT             decision spans ──────────┐
                                              └──► back to ① (the loop closes)
```

---

## Stage 0 · What the agent emits (and what Aelio never takes)

The agent is instrumented with ordinary OpenTelemetry. One session of the
shop agent produces ~16 spans: a root `invoke_agent`, a `chat` span per model
call, an `execute_tool` span per tool call.

**Taken:** operation name, tool name, tool call arguments, token counts,
provider, model, timestamps, session/conversation id, agent name.
**Never taken:** prompt bodies, system instructions, model completions, user
or assistant message text. These are not read by any analysis or rule.

> One honest caveat: the *raw spool* (stage ②) stores accepted OTLP batches
> verbatim. If your exporter puts message content into span attributes, that
> content lands on disk even though nothing downstream reads it. Redact at the
> exporter, or send only the attributes above.

---

## Stage ① · Intake — how the data gets in

Three doors, all optional, none requiring a change inside the agent:

| Door | Command | Wire format |
|---|---|---|
| Live endpoint | `aelio ingest --out spool --port 4318` | OTLP/HTTP `application/x-protobuf` **or** `application/json` |
| Folder | `aelio analyze ./traces` | OTLP JSON files |
| External log | `aelio analyze log.csv --abm-csv` | ABM/XES-flavoured CSV |

The endpoint answers `POST /v1/traces` and `GET /healthz`, takes an optional
bearer token, caps bodies at 32 MiB, and rejects malformed payloads with a
JSON error while staying up.

**One normalisation happens right here:** protobuf encodes trace and span ids
as bytes, which `MessageToDict` renders as base64, while OTLP/JSON specifies
lowercase hex. Aelio converts them to hex on ingest — without this, ids from
protobuf and JSON sources never match and cross-source correlation silently
fails. (This was a real bug, found when gate decisions failed to join their
agent traces.)

---

## Stage ② · Spool — what is actually kept on disk

Each accepted batch is written to a temp file and **atomically renamed**, so a
concurrent reader never sees a half-written document:

```
demo/shop_spool/
  traces-1788347640123-000001.json     ← one accepted batch, verbatim OTLP
  traces-1788347640456-000002.json
```

This is the **only durable copy of raw evidence**. Everything after this stage
is derived and recomputed on each run. A single raw span as it lands:

```json
{
  "traceId": "2ca44b11a7e0dda77b6b59770d544085",
  "spanId": "1f7643298e258e99",
  "parentSpanId": "ae78471e26cf0807",
  "name": "chat claude-sonnet-5",
  "startTimeUnixNano": "1788347639998274557",
  "endTimeUnixNano": "1788347640000146037",
  "attributes": [
    {"key": "gen_ai.operation.name",  "value": {"stringValue": "chat"}},
    {"key": "gen_ai.provider.name",   "value": {"stringValue": "function"}},
    {"key": "gen_ai.system",          "value": {"stringValue": "function"}},
    {"key": "gen_ai.request.model",   "value": {"stringValue": "claude-sonnet-5"}},
    {"key": "gen_ai.agent.name",      "value": {"stringValue": "shop-support-agent"}},
    {"key": "gen_ai.conversation.id", "value": {"stringValue": "01a061d3-…-f150bb17183c"}},
    {"key": "gen_ai.usage.input_tokens",  "value": {"intValue": "3421"}},
    {"key": "gen_ai.usage.output_tokens", "value": {"intValue": "505"}}
  ]
}
```

Note this span carries **both** `gen_ai.provider.name` (current convention)
and `gen_ai.system` (deprecated) — real instrumentation dual-emits during the
semconv migration, and Aelio reads either.

---

## Stage ③ · Normalize — spans become a flat event log

Nested, framework-shaped spans become one ordered list of typed events. Seven
kinds: `agent_start`, `call_llm`, `execute_tool`, `agent_finish`, `prompt`,
`transfer_to_agent`, `gate_decision`.

The span above becomes exactly this:

```json
{ "case_id": "01a061d3-68b9-77b6-8d69-f150bb17183c",
  "kind": "call_llm", "activity": "call_llm",
  "ts": 1788347639998274557,
  "in_tokens": 3421, "out_tokens": 505,
  "provider": "function", "model": "claude-sonnet-5" }
```

and a tool span becomes:

```json
{ "case_id": "01a061d3-68b9-77b6-8d69-f150bb17183c",
  "kind": "execute_tool", "activity": "lookup_order",
  "ts": 1788347640003647203,
  "args": "{\"order_id\":49475}" }
```

Two rules govern this stage:

- **Missing is unknown, never zero.** A model call with no usage attributes
  yields `in_tokens: null` — it is never silently counted as 0 tokens or $0.
- **A quality ledger rides along**, so lossy telemetry is reported, not hidden:

```json
{ "spans_total": 1950, "llm_spans": 690, "llm_spans_with_usage": 690,
  "tool_spans": 570, "gate_spans": 570,
  "unmapped_spans": 0, "orphan_spans": 0, "usage_complete_ratio": 1.0 }
```

---

## Stage ④ · Assemble — events become cases

**One case = one session.** Identity comes from the root `invoke_agent` span's
`session.id`, or `gen_ai.conversation.id` when the framework supplies it
(Pydantic AI does). Every span sharing that trace joins the case.

Events are grouped, ordered, and accumulated into a `Case`:

```json
{ "case_id": "01a061d3-68b9-77b6-8d69-f150bb17183c",
  "path":     ["lookup_order", "check_inventory", "replace_item",
               "send_reply", "close_ticket"],
  "raw_path": ["lookup_order", "check_inventory", "replace_item",
               "send_reply", "close_ticket"],
  "tokens_in": 69673, "tokens_out": 2968, "cached": 0,
  "cost": 0.253539, "llm_steps": 6,
  "llm_token_series": [3926, 6288, 9346, 13132, 17502, 22447],
  "repeats": 0, "outcome": null, "n_events": 18 }
```

`llm_token_series` is what makes context growth visible — here 3.9k → 22.4k
across six steps, history resent uncompacted. Invisible in any single span;
obvious once the case is assembled.

**Known limitation:** a mid-session topic change pollutes the case, because
the session is the case boundary. Documented, not solved, in v1.

---

## Stage ⑤ · Abstract — the collapse that creates variants

This is the decision the whole product rests on. Each case gets **two** paths:

- **`raw_path`** — every tool call, in order. Used by rule evaluation and
  mining, which must see exactly what happened.
- **`path`** — the *variant key*. Model calls do not enter it, and
  **consecutive repeats of one activity collapse into one `activity ⟲`
  element**.

Why collapse matters, from this run: 14 cases fell into the agent's
knowledge-base retry bug. They retried 2, 3, 4, 5 times. Without collapse
those are four different "shapes" and the retry bug is scattered across the
long tail. With collapse they are **one variant**, `search_kb ⟲`, ranked and
priced together — and the repeat count is kept per case so the loop can still
be counted and billed.

```
raw_path : lookup_order · search_kb · search_kb · search_kb · send_reply
path     : lookup_order · search_kb ⟲ · send_reply          repeats: 2
```

120 cases → **11 variants**. That is the collapse the operator reads.

---

## Stage ⑥ · Analyse — variants, cost, findings, process map

Cases group by `path` into the **variant table**. One real row:

```json
{ "variant_id": "V2",
  "path": ["lookup_order","check_inventory","replace_item","send_reply","close_ticket"],
  "n": 27, "share": 0.225,
  "med_tokens": 23585, "p95_tokens": 72730,
  "med_cost": 0.0823, "spend": 3.2437, "spend_share": 0.2479,
  "spend_known": true,
  "sample_cases": ["01a061d3-688d-…", "01a061d3-68b9-…", "…"] }
```

Median before mean, always — the tail otherwise swamps every row (note
med 23.6k vs p95 72.7k here). Tokens are primary; dollars derive from a
versioned price map, and `spend_known: false` renders as `unknown` rather
than a guessed number.

The **findings engine** then looks across the population, not the case:

```json
{ "id": "loop-tax", "severity": "high", "title": "Loop tax",
  "detail": "14 cases repeat an activity consecutively (median 2 extra repeats);
             ~103,567 tokens attributable to repeats.",
  "impact_tokens": 103567, "impact_cost": 0.3552,
  "sample_cases": ["01a061d3-693f-…", "01a061d3-6c1c-…"] }
```

And the **directly-follows graph** gives the process map — nodes with case
counts, edges with transition counts, self-loops separated:

```json
{ "nodes": {"lookup_order": 120, "send_reply": 120, "close_ticket": 105,
            "check_inventory": 39, "check_shipping": 28, "replace_item": 27},
  "edges": {"▶ start -> lookup_order": 120, "send_reply -> close_ticket": 105,
            "lookup_order -> check_inventory": 39, "check_inventory -> replace_item": 27},
  "self_loops": {"search_kb": 14} }
```

Read the counts: 120 cases start, only **105 reach `close_ticket`** — 15
sessions ended without closing. Nobody wrote a rule for that; the graph shows
it.

---

## Stage ⑦ · Govern — declared intent vs observed reality

The operator's beliefs live in a YAML file **in their own repository**, not in
a hidden database — reviewable in a pull request:

```yaml
- id: R-01
  type: precedence
  require: verify_eligibility
  before: issue_refund
```

Each rule is replayed over every applicable case:

```json
[
 {"rule": "R-01", "type": "precedence",
  "statement": "verify_eligibility before issue_refund",
  "applicable": 22, "held_ratio": 0.909, "violations": 2,
  "example_cases": ["01a061d3-6b22-752e-a8bf-4dbc36461266", "…"]},
 {"rule": "R-03", "type": "value",
  "statement": "issue_refund.amount <= issue_refund.order_total",
  "applicable": 22, "held_ratio": 1.0, "violations": 0},
 {"rule": "R-04", "type": "freshness",
  "statement": "check_inventory.in_stock read <= 120s before replace_item",
  "applicable": 27, "held_ratio": 1.0, "violations": 0}
]
```

R-01 held 90.9% of the time. The 2 failures are the agent's planted "urgent"
fast path skipping verification — a real policy bug, found from traces alone,
with the exact case ids to open.

In parallel, rules are **mined** from the log and compared against the spec.
Anything held but undeclared is offered for review:

```json
[{"statement": "lookup_order is the first activity in every case",
  "type": "init", "support": 120, "confidence": 1.0},
 {"statement": "lookup_order before send_reply",
  "type": "precedence", "support": 120, "confidence": 1.0}]
```

---

## Stage ⑧ · Enforce — the same rules, at dispatch time

The gate holds per-session state in memory: the tool sequence so far, a fact
ledger of `tool.arg → (value, timestamp)`, per-tool last-run times, a token
counter, and the decision log — lock-protected and isolated per session.

**Before the model call:** tools whose sequence rules are unmet are removed
from the schema. `issue_refund` is not offered until `verify_eligibility` has
run. The model never sees the option.

**After the model requests a call:** arguments, freshness, ceilings and
repeat caps are checked. A block never reaches the tool server; the model
receives:

```json
{ "error": "constraint_violation", "rule": "R-01",
  "message": "issue_refund requires verify_eligibility earlier in this case.",
  "recoverable": true,
  "suggestion": "Call verify_eligibility first." }
```

In the enforced run, **11 calls were blocked at dispatch** and the agent
recovered from every one by reading that payload.

---

## Stage ⑨ · Audit — enforcement becomes evidence, and the loop closes

Every decision is recorded and re-emitted as an OTel span carrying the
**trace id of the call it governed**, so it lands on the same case:

```json
{ "ts": 1788347640629716616, "session": "shop_0016", "tool": "issue_refund",
  "verdict": "block", "rule": "R-01",
  "message": "issue_refund requires verify_eligibility earlier in this case.",
  "trace_id": "9e16f4155eb793c952dc4993dbfc0d55" }
```

→ posted back to intake as:

```json
{ "name": "aelio.gate.decision",
  "traceId": "9e16f4155eb793c952dc4993dbfc0d55",
  "startTimeUnixNano": "1788347640629716616",
  "attributes": [
    {"key": "aelio.gate.verdict", "value": {"stringValue": "block"}},
    {"key": "aelio.gate.rule",    "value": {"stringValue": "R-01"}},
    {"key": "aelio.gate.message", "value": {"stringValue": "issue_refund requires …"}},
    {"key": "gen_ai.tool.name",   "value": {"stringValue": "issue_refund"}},
    {"key": "session.id",         "value": {"stringValue": "shop_0016"}}
  ]}
```

That span re-enters at stage ①, normalises into a `gate_decision` event at
stage ③, and appears inline on the session timeline and in the gate log.
**Governance produces the evidence used to improve governance.**

One consequence, by design: a *blocked attempt* still appears in the trace and
still counts in divergence. The record shows the agent tried and the gate
stopped it — which is what an auditor needs to see. In the enforced run this
is visible as its own variant:
`lookup_order → issue_refund → verify_eligibility → issue_refund` — the
attempt, the correction, the retry.

---

## Where everything lives

| Data | Lives in | Lifetime |
|---|---|---|
| Raw OTLP batches | Spool directory (JSON files) | Durable — until you delete them |
| Constraint spec | `constraints.yaml` in **your** repo | Durable, version-controlled |
| Reports, dashboards, XES | Files you name | Durable |
| Events, Cases, variants, findings, divergence | Process memory | Recomputed each run |
| Gate session state (sequence, facts, tokens) | Process memory | Lost on restart |
| Gate decisions | Memory, then exported as spans → spool | Durable once exported |

There is deliberately **no database in v1**. DuckDB (local) and ClickHouse
(hosted) are the named next step, unlocked when a paying customer's volume
demands it — not before. Measured today: 1M spans → 90k cases in ~6 s of
pure-Python pipeline time.

---

## What you can see it in

| Surface | Command | Best for |
|---|---|---|
| Terminal summary | `aelio analyze SPOOL --spec spec.yaml` | CI, quick checks |
| **Console (6 views)** | `--dashboard console.html` | Investigating: map, variants, sessions, gate log |
| Static report | `--report report.html` | Emailing, attaching to an audit |
| XES event log | `--xes log.xes` | ProM, PM4Py, any process-mining tool |
| Raw JSON | the spool itself | Your own queries |

Run the whole lifecycle end to end, both phases, in one command:

```sh
python demo/run_shop.py 120
```
