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

Eighteen columns, stable order, `source` keeping the provenance of every row.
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

## What Aelio ingests

- A folder of OTLP JSON trace files (both encodings, both GenAI semconv
  attribute generations)
- **A live OTLP/HTTP endpoint**: `aelio ingest --out spool --port 4318
  [--token SECRET]` accepts JSON and protobuf from any OTel collector or SDK
  exporter and spools batches for `aelio analyze spool`
- ABM-format CSV event logs (`--abm-csv`)
- Privacy: tool names, arguments and token counts only. Prompt and completion
  text, tool results and repeated tool schemas are **dropped at the intake,
  before anything is written** — not merely ignored downstream. In a measured
  run that was 83% of the bytes a default instrumentation sends. Pass
  `--keep-content` if you want them.
- Data quality is a feature: missing usage reports as `unknown`, never `0`.

A store is a directory of Parquet parts, so a long-running ingest keeps
appending without rewriting what is already there:

```sh
aelio store ./spool --out ./store --append   # run this on a timer
aelio analyze ./store --dashboard console.html
```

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
pip install -e . pytest
pytest            # every milestone gate in the build plan is an executable test
```

See `aelio-spec.md` (what this is) and `aelio-build-plan.md` (how it is built,
milestone by milestone, each behind a gate).

Apache-2.0.
