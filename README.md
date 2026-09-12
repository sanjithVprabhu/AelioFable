# Aelio

Aelio reads the OpenTelemetry traces your AI agent already produces, shows you
the distinct behavioural paths it actually takes and what each path costs, and
lets you turn any unwanted path into a rule enforced at tool dispatch.

**One loop, four moves: observe → group → decide → enforce.**

No SDK, no code change: point it at your traces.

## 60-second quickstart

```sh
pip install -e .
aelio generate --out demo -n 2000          # synthetic support-agent traces
aelio analyze demo \
  --spec constraints_schema/support-agent.yaml \
  --report report.html
open report.html
```

You get: a variant table (thousands of runs collapsed into a few dozen paths,
ranked by attributed spend), a ranked findings list (loop tax, context growth,
expensive tails, wasted spend), and a divergence report — the rules you
*declared* versus what your agent *actually did*, plus rules mined from the log
that nobody wrote down.

## One schema for every convention

Instrumentation libraries disagree about everything — OpenInference emits no
`gen_ai.*` attribute at all, OpenLLMetry puts the framework where the spec
wants the model vendor, cached tokens have four live spellings. Aelio
normalizes all of it into one flat event schema and stores that, not the raw
vendor JSON:

```sh
aelio store ./spool --out events.parquet
aelio analyze events.parquet --spec constraints.yaml --dashboard console.html
```

```
1,502 events from 120 cases -> events.parquet
  sources: pydantic_ai=1,502
  kinds:   agent_finish=120, agent_start=120, call_llm=691, execute_tool=571
  size:    8.68 MB raw -> 0.04 MB stored (0.4% of the raw spool)
```

Twenty-two columns, stable order, `source` keeping the provenance of every row.
The content-bearing attributes are dropped at normalization rather than stored
and ignored, which is why the store is ~200x smaller than the spool and why
message text never reaches disk. It is a plain Parquet file, so DuckDB,
ClickHouse, pandas and Spark read it without an ingest job:

```sql
SELECT source, activity, count(*) FROM read_parquet('events.parquet')
WHERE kind = 'execute_tool' GROUP BY 1, 2;
```

## Enforcement (aelio-gate)

Any variant, edge or finding can become a rule in human-readable YAML, versioned
in your own repo:

```yaml
constraints:
  - id: R-01
    type: precedence        # issue_refund requires verify_eligibility first
    require: verify_eligibility
    before: issue_refund
  - id: C-02
    type: cost              # a tool may not run 3x in a row
    max_tool_repeats: 2
```

`aelio-gate` is an MCP server that sits between your harness and its tool
server. Point the harness at it instead — one line of MCP config:

```jsonc
{ "mcpServers": {
    "shop": {
      "command": "aelio-gate",
      "args": ["--spec", "rules.yaml", "--",
               "python", "-m", "your_tool_server"]   // what you ran before
    } } }
```

Before the model call, unearned tools are filtered out of `tools/list` — the
model never sees the option. After it requests a `tools/call`, value, freshness
and cost rules are checked, and a blocked call **never reaches your tool
server**; the harness gets a structured error the model can read and recover
from, never a crash. Every decision is written back as an
`aelio.gate.decision` span, so enforcement generates its own audit record.

**Scope rules to a conversation.** Sequence state — has `verify_eligibility`
run, how many times in a row has this tool been called — describes one
conversation and is wrong applied to the next. MCP's `tools/call` carries no
conversation id, so pass yours in `params._meta`:

```jsonc
{ "method": "tools/call",
  "params": { "name": "issue_refund", "arguments": { "amount": 40 },
              "_meta": { "aelio/session": "ticket-8812" } } }
```

Without it the gate falls back to one id per MCP session, rotated on each
`initialize`, and says so at startup — two conversations inside one session
would otherwise satisfy each other's preconditions. Add `--require-session` to
refuse any call that carries no conversation id, which is the setting for a
deployment that has to prove enforcement held.

## What Aelio ingests

- A folder of OTLP JSON trace files (both encodings, both GenAI semconv
  attribute generations)
- **A live OTLP/HTTP endpoint**: `aelio ingest --out spool --port 4318
  [--token SECRET]` accepts JSON and protobuf from any OTel collector or SDK
  exporter and spools batches for `aelio analyze spool`. All three OTLP
  pipelines are served: `/v1/traces`, `/v1/logs` (exception records are joined
  onto the span or run they name), and `/v1/metrics` (accepted and discarded —
  metrics carry no case identity, and 404ing a configured pipeline makes a
  collector retry and back off as if Aelio were down)
- ABM-format CSV event logs (`--abm-csv`)
- Privacy: tool names, arguments and token counts only. Prompt and completion
  text, tool results, repeated tool schemas, and the message and stacktrace of
  any recorded exception are **dropped at the intake, before anything is
  written** — not merely ignored downstream. In a measured run that was 83% of
  the bytes a default instrumentation sends. Pass `--keep-content` if you want
  them.
- Failure is read from the trace, not guessed: span `status`, `error.type`,
  `exception` span events, **and exception LogRecords** all mark a step
  `failed` and carry its `error_type`, so a tool that throws shows up as a
  failure rate per activity rather than as an unexplained retry.
  `STATUS_CODE_UNSET` is not an error. Reading both forms matters because
  OpenTelemetry is deprecating the Span Events API in favour of log-based
  events — a current Python SDK sends the exception to the *log* pipeline and
  leaves the span with no status at all, so a trace-only reader sees a healthy
  run. An exception naming a span Aelio never received is counted, not dropped.
- Data quality is a feature: missing usage reports as `unknown`, never `0`, and
  a log carrying no error signal at all says so rather than reporting zero
  failures.

A store is a directory of Parquet parts, so a long-running ingest keeps
appending without rewriting what is already there:

```sh
aelio store ./spool --out ./store --append   # run this on a timer
aelio analyze ./store --dashboard console.html
```

## Interactive OpenAI + SQLite demo

The first end-to-end application slice is in `demo/shopapp`: a browser chat,
an OpenAI Responses API tool loop, eleven real SQLite-backed shop tools, one
OTLP endpoint, automatic Parquet persistence, DuckDB retrieval, and a live
variants/runs/token dashboard.

```sh
python -m pip install -e '.[shop-demo]'
export OPENAI_API_KEY='your-key'
python -m demo.shopapp.server
```

Open the chat at `http://127.0.0.1:8787/` and the dashboard at
`http://127.0.0.1:8787/dashboard`. Traces land at
`http://127.0.0.1:4319/v1/traces`. Add `--gate` to enforce the bundled rules.

An Aelio-specific SDK is optional: frameworks that already emit compatible
GenAI OpenTelemetry can point their exporter straight at the endpoint. This
plain OpenAI SDK demo uses `aelio.instrumentation`, a thin helper for agent,
LLM, tool, token-usage, prompt, and gate-decision spans. It never receives the
API key. The shop demo explicitly enables local prompt capture; set
`AELIO_RECORD_PROMPTS=0` to disable it. Other message and result content stays
redacted. Click a dashboard variant for its directed graph and prompt timeline. See
[the demo guide](demo/shopapp/README.md) for storage and query details.

## Watch it live

```sh
python demo/live_watch.py 70          # or add --gated
```

Starts the real intake endpoint on a real port, runs the agent against it, and
tails the spool while traces arrive — printing each behaviour the moment it is
first seen:

```
elapsed   cases variants  events   behaviour first seen
   1.5s       5        3      57   NEW lookup_order → check_shipping → send_reply → close_ticket
   3.0s      15        8     179   NEW lookup_order → search_kb ⟲ → send_reply → close_ticket
   4.6s      25       10     299   NEW lookup_order → lookup_customer → apply_discount → …
   6.1s      35       10     423   …
  12.4s      70       10     884   …
```

Watch the discovery curve saturate: ten behaviours are found in the first five
seconds, and the next forty-five cases add none. **That is the whole thesis —
once the baseline settles, a variant appearing is news**, and it is the
primitive the drift monitor is built on.

## Drift — the alert that needs structural clustering

Once the baseline settles, a variant appearing is news. That is the whole
thesis, and this is the command that acts on it:

```sh
aelio drift ./store --baseline baseline.json --spec rules.yaml --update
```

The first runs record; they do not alert. A baseline below 50 cases has not
saturated its discovery curve, so every behaviour looks new against it — that
state reports as **immature** rather than as forty alerts, because a monitor
that cries wolf on day one is one nobody reads by day three.

Once it has matured, run it on a timer. Here is the same agent before and
after `aelio-gate` was put in its path — the baseline recorded from the
ungated run, the check run against the gated one:

```
baseline baseline.json: 80 cases, 10 known behaviours, 1 runs
3 never-seen behaviours over 80 cases
  NEW         6 cases    7.5%  spend=0.60  lookup_order > search_kb ⟲ > escalate_to_human > send_reply
  NEW         3 cases    3.8%  spend=0.22  lookup_order > issue_refund > verify_eligibility > issue_refund > send_reply > close_ticket
  NEW         1 case     1.2%  spend=0.07  lookup_order > check_inventory > verify_eligibility > apply_discount > send_reply > close_ticket
  GONE   was  10.0%                        lookup_order > search_kb ⟲ > send_reply > close_ticket
```

It found what enforcement did to the agent without being told enforcement had
been switched on: two recovery behaviours that had never existed, and the
uncapped retry path that stopped happening. Point the same command at a deploy
and you get the behavioural diff of a release.

Run over a store it reads **case aggregates computed in DuckDB**, so the events
never enter Python: on 20,000 cases that is 87 MB of resident memory instead of
469 MB, and 0.5s instead of 4.0s, for a byte-identical baseline. Which is what
makes it something you can put on a timer against a store that keeps growing.

It exits **1** when it alerts, so cron and CI can act without parsing stdout,
and `--webhook` POSTs a Slack-shaped payload (`text` to render, `drift` to
parse). `--min-cases` raises the bar for what counts as news in a noisy domain;
`--shift` sets how far a known behaviour's share must move to count. Shares are
weighted, so a tail-sampling policy that keeps every error cannot manufacture
drift out of its own retention rules.

## The full demo — a real agent, observed then governed

```sh
python demo/run_shop.py 120        # ~2 minutes
```

A shop-support agent with twelve tools and a real business domain (orders,
inventory, customer tiers, refund windows) decides each step from what its
tools actually return. Its policy has two bugs planted the way real policies
have them — an "urgent" fast path that skips eligibility verification, and an
uncapped knowledge-base retry. Aelio is not told about either.

The run has two phases:

- **Phase 1 — observe only.** No gate, nothing in the execution path. The
  agent's bugs produce real violations. Written to `demo/shop-console.html`.
- **Phase 2 — enforcing.** The same agent behind `aelio_gate` with the rules
  an operator would write after reading phase 1. Written to
  `demo/shop-console-gated.html`.

Both phases export real OTLP over HTTP into the live intake, and every stage
of the data lifecycle is snapshotted to `demo/lifecycle/` — see
[DATA-LIFECYCLE.md](DATA-LIFECYCLE.md), where every JSON block is real
captured output rather than an illustration.

The console has six views: overview, process map (directly-follows graph),
variants, session timelines with gate decisions inline, divergence, and the
gate audit log. Add `--dashboard out.html` to any `aelio analyze` run.

## Minimal demo — the loop in one command

```sh
python demo/live_demo.py
```

Boots the live intake, runs an instrumented Pydantic AI support agent with
nine tools through `aelio_gate` across five sessions — a refund attempted
*before* verification (blocked, agent recovers and verifies), a $500 refund on
a $60 order (blocked, agent retries within the limit), a `web_search` retry
loop (capped, agent escalates) — then analyzes the traces it just received and
writes `demo/live-report.html` with the variant table and the divergence
report showing exactly those violations. The agent recovers from every block
by parsing the gate's structured error alone.

For a fuller picture, run the fleet:

```sh
python demo/fleet_demo.py          # 3 agents x 50 sessions (pass a number to change)
```

Three different gated agents — support, claims, KYC — run 150 probabilistic
sessions (happy paths, blocked-and-recovered violations, retry loops, an
expensive VIP tail, abandoned cases) through the live intake, then
`demo/fleet-report.html` shows the whole thing: ~20 variants ranked by spend,
findings (loop tax, context growth, model mismatch), and a divergence report
with violations across all eight declared rules.

## Development

```sh
python -m pip install --upgrade pip     # see below — pip 22 builds this wrong
pip install -e . pytest
pytest            # every milestone gate in the build plan is an executable test
```

**Needs pip 23.1+ (setuptools 64+).** This project declares its metadata in
`pyproject.toml` under PEP 621. Older toolchains — notably the pip 22.0.2 and
setuptools 59 that ship with Ubuntu 22.04 — ignore that table and build a
distribution named `UNKNOWN` version `0.0.0`, with no `aelio` module and no
`aelio` / `aelio-gate` console scripts. pip still prints *"Successfully
installed"*, so the failure is silent. If `aelio --version` is not found after
installing, that is what happened: upgrade pip and reinstall.

See `aelio-spec.md` (what this is) and `aelio-build-plan.md` (how it is built,
milestone by milestone, each behind a gate).

Apache-2.0.
