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

`aelio_gate` applies the spec at dispatch time: before the model call, unearned
tools are removed from the schema (the model never sees the option); after the
model requests a call, value / freshness / cost rules are checked. A block
returns a structured error the model can read and recover from — never a crash —
and every decision is written back as an `aelio.gate.decision` span, so
enforcement generates its own audit record.

## What Aelio ingests

- A folder of OTLP JSON trace files (both encodings, both GenAI semconv
  attribute generations)
- **A live OTLP/HTTP endpoint**: `aelio ingest --out spool --port 4318
  [--token SECRET]` accepts JSON and protobuf from any OTel collector or SDK
  exporter and spools batches for `aelio analyze spool`
- ABM-format CSV event logs (`--abm-csv`)
- Privacy: tool names, arguments and token counts only. No prompt or message
  text, ever.
- Data quality is a feature: missing usage reports as `unknown`, never `0`.

## Live demo — the whole loop in one command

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
