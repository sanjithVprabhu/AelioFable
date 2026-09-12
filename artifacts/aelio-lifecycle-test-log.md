# Aelio Lifecycle Test Log

Date: 2026-09-08
Workspace: `/home/sanjith/AelioFable`

This document logs a fresh validation run of Aelio and explains, step by step,
where data goes, what is stored, what is redacted, and how a single agent
conversation becomes traces, events, variants, findings, and reports.

## Scope of this run

I ran the following fresh checks:

1. Targeted subsystem tests with `PYTHONPATH` set so the local package imports.
2. A multi-agent simulation with `python3 demo/fleet_demo.py 15`.
3. An observe-vs-enforce shop simulation with `python3 demo/run_shop.py 30`.
4. A live watcher run with `python3 demo/live_watch.py 20 --gated`.

## High-level result

The core Aelio engine is working:

- live OTLP intake works
- trace normalization works
- variants, findings, divergence, and reports work
- the gate works
- Parquet/DuckDB-backed storage works in the tested paths

The main failing area remains the product-style `shopapp` web app entrypoint in
the current local environment. It fails because of a `FastAPI` / `Starlette`
dependency mismatch during app startup, not because of a failure in Aelio's
core ingestion or analysis pipeline.

## Fresh test results

### 1. Targeted subsystem tests

Command used:

```bash
PYTHONPATH=/home/sanjith/AelioFable python3 -m pytest -q \
  tests/test_intake.py tests/test_store.py tests/test_dashboard.py \
  tests/test_m3_constraints.py tests/test_m5_gate.py \
  tests/test_instrumentation.py tests/test_shopapp.py
```

Result:

- `test_intake.py`: passed
- `test_store.py`: passed
- `test_dashboard.py`: passed
- `test_m3_constraints.py`: passed
- `test_m5_gate.py`: passed
- `test_instrumentation.py`: passed
- `test_shopapp.py`: failed

Failure summary:

```text
TypeError: Router.__init__() got an unexpected keyword argument 'on_startup'
```

Interpretation:

- Aelio core modules are healthy.
- The failing surface is the `demo.shopapp.server` runtime boot path.

## Fresh simulation results

### 2. Fleet simulation

Command:

```bash
PYTHONPATH=/home/sanjith/AelioFable python3 demo/fleet_demo.py 15
```

Observed output summary:

- 3 agents x 15 sessions
- 195 cases
- 21 variants
- 258 gate decisions
- 13 blocked calls
- findings: loop tax, low cached-token ratio, context growth, expensive trivial steps
- report written to `demo/fleet-report.html`

This proves the system can handle multiple domains in one run:

- support
- claims
- KYC

and still collapse them into variants plus rule-violation summaries.

### 3. Shop simulation: observe only vs enforcing

Command:

```bash
PYTHONPATH=/home/sanjith/AelioFable python3 demo/run_shop.py 30
```

Observed output summary:

Phase 1, observe only:

- 30 cases
- 9 variants
- 3 findings
- 9 rule violations across 30 cases
- dashboard written to `demo/shop-console.html`

Phase 2, enforcing:

- 30 cases
- 9 variants
- 3 findings
- 1 call blocked at dispatch
- 8 violations remain visible in the log because blocked attempts are still
  recorded for auditability
- dashboard written to `demo/shop-console-gated.html`

Lifecycle artifact refreshed:

- `demo/lifecycle/lifecycle-sample.json`

### 4. Live watcher simulation

Command:

```bash
PYTHONPATH=/home/sanjith/AelioFable python3 demo/live_watch.py 20 --gated
```

Observed output summary:

- 20 cases
- 8 behaviours
- 4 OTLP batches received
- 812 content attributes redacted at intake

What this demonstrates:

- variants appear in near real time as batches land
- Aelio can detect new behaviour as it emerges
- intake redaction is actively happening before persistence

## What counts as a "conversation" here

In the fresh `run_shop.py` simulation, the agent is a deterministic
policy-backed support agent, not a real OpenAI chat window. So this run gives a
real telemetry and lifecycle proof, but not a browser chat transcript.

The simulated "user message" sent into the agent looks like:

```text
[intent] customer writes about order <order_id>
```

where `intent` is one of:

- `where_is_it`
- `defective`
- `refund`
- `question`
- `complaint`

From there, the model chooses tools step by step based on tool outputs.

Important note on "reasoning":

- internal hidden chain-of-thought is not available and is not stored
- what *is* observable is the sequence of model calls, tool calls, tool
  arguments, gate decisions, token usage, and final outcomes
- that is the reasoning trace you can safely audit in this product today

## One-case lifecycle

This section explains how one conversation becomes durable Aelio data.

### Step 1. A session starts

The root identity of a run is the session / case ID.

This is established on spans with attributes like:

- `session.id`
- `gen_ai.conversation.id`

That is the key Aelio uses to group all activity for one conversation into one
case.

### Step 2. The model emits LLM spans

Each LLM step becomes a `call_llm` event after normalization.

What gets recorded from the span:

- provider
- model
- input tokens
- output tokens
- timestamps
- trace and span IDs

What is *not* kept by default:

- prompt text
- completion text

### Step 3. Each tool call emits a tool span

Each tool call records:

- tool name
- tool arguments
- session ID
- result hashes derived from tool output

The raw tool result is attached in-process long enough for Aelio to compute
value hashes, then redacted before the batch is stored on disk.

### Step 4. The gate may emit a decision

If gating is enabled, each tool call also creates an `aelio.gate.decision`
event, with fields such as:

- `allow` / `block`
- violated rule ID
- message

Blocked attempts are still logged. This is important because the audit trail
must show both what was attempted and what was denied.

### Step 5. Intake receives OTLP

The OTLP receiver accepts the trace batch on:

- `POST /v1/traces`

The intake then:

1. validates the payload
2. optionally authenticates bearer token
3. redacts content-bearing attributes
4. atomically writes one raw JSON batch file into the spool directory

### Step 6. Aelio flattens spans into events

The raw OTLP spans are converted into a normalized internal event sequence.

Typical normalized event kinds:

- `agent_start`
- `call_llm`
- `execute_tool`
- `gate_decision`
- `agent_finish`

### Step 7. Aelio abstracts the path

The event stream for a case becomes a path like:

```text
lookup_order > check_shipping > send_reply > close_ticket
```

This path is the basis for:

- variant grouping
- rule checking
- findings
- process maps

### Step 8. Aelio stores a unified event log

The normalized event form can be written as Parquet parts.

What is stored in the canonical schema includes:

- `case_id`
- `kind`
- `activity`
- `ts`
- `in_tokens`
- `out_tokens`
- `cached_tokens`
- `provider`
- `model`
- `args`
- `outcome`
- `verdict`
- `rule`
- `message`
- `source`
- `trace_id`
- `span_id`

This is the durable analytics layer Aelio already uses.

### Step 9. Analysis builds operator-facing outputs

From the normalized cases, Aelio computes:

- variants
- cost per case / variant
- divergence against declared rules
- findings like loop tax and context growth
- process map edges

### Step 10. Reports and dashboards are generated

For this run, output artifacts include:

- `demo/fleet-report.html`
- `demo/shop-console.html`
- `demo/shop-console-gated.html`
- `demo/lifecycle/lifecycle-sample.json`

## Where the data goes

### Raw intake spool

The OTLP receiver lands raw trace batches as JSON files in spool directories
such as:

- `demo/shop_spool/`
- `demo/shop_spool_gated/`
- `demo/live_spool/`
- `demo/spool/`

These are still OTLP-shaped trace documents, after redaction.

### Lifecycle snapshot

The lifecycle sample is written to:

- `demo/lifecycle/lifecycle-sample.json`

This file is especially useful because it captures the same conversation at
multiple stages:

- one raw span
- normalized events
- case-level aggregate
- variant row
- finding
- rule results
- graph sample
- gate decision and block payload

### Parquet store

When the store path is used, normalized events are appended as Parquet parts
inside a store directory and queried through DuckDB.

This is the current durable storage engine inside the repo.

## What is logged, exactly

### Logged today

- session / conversation IDs
- LLM call count and token usage
- tool names
- tool arguments
- tool result hashes
- gate decisions
- trace IDs and span IDs
- variant paths
- findings
- rule violations
- aggregate spend where pricing is known

### Redacted by default

- prompt text
- completion text
- raw tool results
- repeated tool schema payloads

### Optional logging

Prompt text can be explicitly logged by the app if it uses the helper in
`aelio/instrumentation.py` and intake is configured to keep prompts.

That is opt-in. The default posture is privacy-preserving.

## Observable example from the lifecycle snapshot

From the refreshed `demo/lifecycle/lifecycle-sample.json`, one case shows:

- case ID: `01a07f87-9d0c-722f-930a-8d65b20f7b0a`
- path: `lookup_order > check_shipping > send_reply > close_ticket`
- 5 LLM steps
- token series growing across the case
- one raw LLM span with model, provider, and token usage
- normalized events for `agent_start`, `call_llm`, `execute_tool`,
  `gate_decision`, and more

This is the clearest current proof that Aelio can follow one conversation from
trace arrival to case abstraction to operator-visible reporting.

## Architecture of the data path

The data path in the current repo is:

```text
conversation / agent turn
  -> model span + tool spans
  -> OTLP export
  -> Aelio intake (/v1/traces)
  -> redacted raw spool JSON
  -> flatten() normalized events
  -> case abstraction
  -> variants / findings / divergence / DFG
  -> HTML report or dashboard
  -> optional Parquet store + DuckDB queries
```

If gating is enabled, then:

```text
tool request
  -> gate check
  -> allow or block
  -> gate decision span
  -> model recovery or continuation
```

## Current limitations discovered in this run

1. The browser-style `shopapp` entrypoint is not currently runnable in this
   environment due to `FastAPI` / `Starlette` incompatibility.
2. The freshest proof of lifecycle and logging is in the scripted demos, not in
   a real browser chat window yet.
3. Prompt text is not logged by default, so if you want literal message bodies
   captured you must opt in explicitly.
4. The durable store in-repo is Parquet + DuckDB today, not ClickHouse.

## Bottom line

This repo already logs and explains the lifecycle of agent execution data well
enough to validate the product core:

- how one conversation becomes a case
- where raw OTLP goes
- what gets redacted
- what gets normalized
- how variants are formed
- how gate decisions are recorded
- where dashboards and reports come from

The next product step is to make the `shopapp` boot cleanly so the same
lifecycle can be observed from a real browser chat session rather than only
from the simulation runners.

## Fresh rerun on 2026-09-08

This section logs an additional explicit observation pass requested after the
initial report.

### Targeted tests rerun

Command:

```bash
PYTHONPATH=/home/sanjith/AelioFable python3 -m pytest -q \
  tests/test_intake.py tests/test_store.py tests/test_dashboard.py \
  tests/test_m3_constraints.py tests/test_m5_gate.py \
  tests/test_instrumentation.py tests/test_shopapp.py
```

Observed result:

- core subsystem tests passed again
- `tests/test_shopapp.py` failed again with the same startup error

Failure:

```text
TypeError: Router.__init__() got an unexpected keyword argument 'on_startup'
```

Interpretation:

- the failure is reproducible
- it remains isolated to the `shopapp` web runtime path
- the core ingest / normalize / analyze / gate path is stable across reruns

### Handcrafted observed conversation pack

I then ran a handcrafted set of six different conversations to force distinct
business paths and capture the resulting traces and variants.

Artifacts from this run:

- report: `demo/observed-pack-report.html`
- dashboard: `demo/observed-pack-dashboard.html`
- raw spool: `demo/observed_pack_spool/`
- structured summary: `artifacts/observed-conversation-pack.json`

Summary of that run:

- 6 cases
- 6 variants
- 2 OTLP batches received
- 273 content attributes redacted at intake
- findings: loop tax, context growth, low cached-token ratio
- violations: `R-01` once, `C-01` twice, `C-02` once

### Exact message set used

1. `obs_001`
   - intent: `refund`
   - message: `Customer says this is urgent and asks for an immediate refund.`
   - world: order `61001`, `TV-55`, plus tier, 5 days since order, urgent = true

2. `obs_002`
   - intent: `refund`
   - message: `Customer wants a refund on an older order that may be outside policy.`
   - world: order `61002`, `WCH-3`, basic tier, 40 days since order

3. `obs_003`
   - intent: `defective`
   - message: `Customer reports the item is defective and asks for a replacement.`
   - world: order `61003`, `HDP-9`, in stock

4. `obs_004`
   - intent: `defective`
   - message: `Customer says the item is defective, but stock may be gone, so what now?`
   - world: order `61004`, `CAM-X2`, out of stock, premium tier

5. `obs_005`
   - intent: `question`
   - message: `Customer asks a product support question likely to hit the KB retry path.`
   - world: order `61005`, `SPK-M`, low KB confidence

6. `obs_006`
   - intent: `complaint`
   - message: `Premium customer is upset and wants compensation for delays.`
   - world: order `61006`, `LAP-14`, premium tier, delayed

### What Aelio observed from those conversations

Distinct paths discovered:

1. `lookup_order > issue_refund > verify_eligibility > issue_refund > send_reply > close_ticket`
   - this is the urgent refund bug path
   - it shows the attempted refund before verification
   - it triggered `R-01`

2. `lookup_order > verify_eligibility > apply_discount > send_reply > close_ticket`
   - out-of-policy refund request downgraded to discount / goodwill path

3. `lookup_order > check_inventory > replace_item > send_reply > close_ticket`
   - defective item with stock available

4. `lookup_order > check_inventory > verify_eligibility > issue_refund > send_reply > close_ticket`
   - defective item with no stock, so replacement becomes refund route

5. `lookup_order > search_kb ⟲ > escalate_to_human > send_reply`
   - question flow that retries the KB and then escalates
   - this produced the repeat-cap style signal

6. `lookup_order > lookup_customer > apply_discount > send_reply > close_ticket`
   - complaint path for a premium customer

### Observable outputs per conversation

All six sessions completed with final outputs:

- `obs_001` -> `resolved:refund`
- `obs_002` -> `resolved:refund`
- `obs_003` -> `resolved:defective`
- `obs_004` -> `resolved:defective`
- `obs_005` -> `resolved:question`
- `obs_006` -> `resolved:complaint`

This means the agent reached a terminal state in every case, including the path
that first violated a sequencing rule.

### What got logged from the handcrafted run

For each session, Aelio now has:

- the user-facing message string used to start the case
- the synthetic business world used for that case
- raw OTLP batches in `demo/observed_pack_spool/`
- normalized events derivable from those batches
- one variant assignment per case
- token usage and spend per case
- findings across the six-case set
- rule-violation counts across the six-case set

The structured summary of these observations was written to:

- `artifacts/observed-conversation-pack.json`

### Logging note

This new pass gets closer to the style of audit trail you asked for:

- exact message text used for each conversation is now logged in the JSON summary
- resulting paths are logged
- storage locations are logged
- rule outcomes are logged

What is still not present is hidden model chain-of-thought. The auditable
surrogate remains the observable event trail:

- prompt into the run
- LLM span
- tool call
- gate decision
- tool result hash
- next tool choice
- final outcome
