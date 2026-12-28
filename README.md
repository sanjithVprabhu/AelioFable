# Aelio

Aelio reads the OpenTelemetry traces your AI agent already produces, shows you
the distinct behavioural paths it actually takes and what each path costs, and
lets you turn any unwanted path into a rule enforced at tool dispatch.

**One loop, four moves: observe → group → decide → enforce.**

No SDK, no code change: point it at your traces.

## Quickstart: the console

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[web]' -c constraints.txt
.venv/bin/aelio serve --workspace ./out/workspace --demo     # or simply: ./start.sh
```

Open <http://127.0.0.1:8787/app>. No API key is needed. A deterministic demo shop agent and a
fixture model run the real orchestration, telemetry, storage and evaluation path, and their
data is labelled as fixture everywhere. From the console you can chat with the agent
(Playground), run the scenario benchmark, explore task families and execution variants,
compare strategies, build and evaluate a workflow, activate and roll it back, and gate tool
calls with policies. External agents connect over OTLP/HTTP at `/v1/traces`.

- [docs/operations.md](docs/operations.md): install, commands, migration, retention,
  backup/restore, integrations, workflow control and troubleshooting.
- [docs/contracts.md](docs/contracts.md): vocabulary, schemas, graph semantics and the API.
- [docs/REPAIR-REPORT.md](docs/REPAIR-REPORT.md): what was verified, with evidence, and known
  limits (supersedes `docs/IMPLEMENTATION-REPORT.md`).
- `aelio verify` runs the deterministic acceptance journey and exits non-zero on failure.

## 60-second quickstart: static report (legacy flow)

```sh
pip install -e .
aelio generate --out demo -n 2000          # synthetic support-agent traces
aelio analyze demo \
  --spec constraints_schema/support-agent.yaml \
  --report report.html \
  --opportunities opportunities.json
open report.html
```

`opportunities.json` ranks observed request paths for possible compilation. It
shows the run counts, explicit outcomes, rule violations, path stability and
known model spend. Its spend number is a gross historical upper bound, not a
savings forecast. Nothing in this report is an executable or approved flow.
The JSON and HTML also group paths by captured request. Repeated identical
prompt text gets an opaque ask ID local to that report; uncaptured or ambiguous
requests remain A0. Prompt bodies and hashes are never exported. Exact matches
are request identity evidence, not inferred semantic intent. An optional
`--spheres-store` reads only saved manual ask memberships and labels.

The next verification primitive, `aelio.static_rule_proof.prove`, checks
declared precedence, prohibition and repeat-count rules against every path of
a validated serial workflow, including error exits. It returns *unproven* for
parallel work and dynamic rules. It is not connected to activation yet and does
not replace the runtime gate.

`aelio.sage.Sage` is a local SQLite prototype for committed claims, source
support, versioned belief thresholds, retraction and decision invalidation. A
fact stays unknown until its producing run is confirmed. Source withdrawal
invalidates decisions tied to facts that lose acceptance. The service is not
yet wired to the router or gate; the execution commit fence and dispatch-time
revision check remain required before Sage can authorize live actions.

`aelio.flow_ir_v2.validate_flow` checks a generic typed candidate graph,
including three-valued decisions, bounded serial loops, model limits, approval
defaults and declared write safety. `aelio.shadow_evidence.assess` checks paired
shadow observations against the 200-run, 99% agreement floor and exact ordered
effects for side-effecting flows. Both are building blocks; neither grants
promotion. The shadow assessor still needs trusted trace provenance and a
verified flow manifest before its result may be used by a live registry.
`aelio.flow_ir_proof.prove_flow` binds the exact declared rule file by SHA-256
and checks every supported bounded branch, error exit and loop expansion. It
returns unproven for dynamic rules and never grants promotion.

The local console's **Opportunities** page reads a bounded recent window of
finalized canonical runs. It groups captured asks and observed tool paths,
shows evidence blockers, and never returns captured prompt text. This view has
no attached rule file and cannot approve a flow. The separate
`aelio.flow_ir_executor.execute_readonly` probe can execute only fixture,
read-only Flow IR v2 candidates through the existing gate; its receipts are
revoked as authority. Live routing, writes, and promotion remain gated on the
verification and lifecycle work described in the Pallivra build plan. Pallivra
is a provisional name pending trademark and domain clearance.
`aelio.flow_ir_replay.replay_readonly` adds an offline held-out check using that
fixture probe. It requires exact flow/rule digests, trace separation, static
proof, a versioned outcome evaluator, and at least 99% read-only outcome and
exact result agreement; see
[the replay scope](docs/FLOW-IR-REPLAY.md). The store-backed bridge derives
held-out cases from committed canonical runs and records their evidence digest.
An externally sealed fixture manifest binds that corpus before replay.
`aelio.flow_ir_shadow.compare_readonly_fixture` reports route, outcome and
result counts for the declared ask, with unknowns preserved when evidence
changes; see [the offline comparison scope](docs/FLOW-IR-SHADOW.md). These
fixture checks count as zero real shadow runs and cannot grant promotion.
`aelio.flow_ir_router.preview_route` now checks exact ask, typed slots,
preconditions and static proof for an offline read-only admission decision.
`compare_route_fixtures` counts caller-attested ineligible cases, wrong routes,
abstentions and unknown labels; see [the admission preview scope](docs/FLOW-IR-ROUTER.md).
It does not dispatch tools or authorize live traffic.
`aelio.flow_ir_shadow_journal.ShadowJournal` now stores signed, append-only
collector and reviewer observations with a full request denominator and
unknown-safe route and outcome counts; see
[the journal scope](docs/FLOW-IR-SHADOW-JOURNAL.md). It has no authenticated
production request tap, so even rows attested as requests count as zero
qualifying real shadow runs and cannot authorize promotion.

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

Thirty-six columns, stable order, `source` keeping the provenance of every row
and `version` / `prompt_version` keeping the change attribution a deploy diff
needs.
The content-bearing attributes are dropped at normalization rather than stored
and ignored, which is why the store is ~200x smaller than the spool and why
message text never reaches disk. It is a plain Parquet file, so DuckDB,
ClickHouse, pandas and Spark read it without an ingest job:

```sql
SELECT source, activity, count(*) FROM read_parquet('events.parquet')
WHERE kind = 'execute_tool' GROUP BY 1, 2;
```

## Legacy static report console: insight, preview, apply, verify

This section and the ones under it (severity, tiles, apply, process map, light and dark)
describe the **legacy static report** written by `aelio analyze --dashboard` and
`./start.sh --legacy`. The live console (`aelio serve`, `/app`) is described in the quickstart
above and in [docs/operations.md](docs/operations.md).

`--dashboard` writes a seven-screen console — Overview, Money, Reliability,
Behaviour, Policy, Sessions, Actions — built around actions rather than charts.
Every finding ends in a button, and no Class A/B button applies anything: it
opens a preview drawer that **dry-runs the change by replaying your historical
cases through the real `aelio_gate.Gate`**, the same engine that would enforce
it. The preview cannot drift from the enforcement, because it is the
enforcement.

The drawer reports cases affected, the calls it would have blocked, the saving
with its arithmetic shown, and — displayed even when it is bad — the
**false-positive risk**: blocks that would have landed in sessions that
succeeded anyway. A gate that hides its own false positives gets switched off
in week two.

### Severity is computed, never authored

A finding cannot talk itself up. Each generator reports only what it measured,
and `aelio/severity.py` assigns the band from two independent axes, because
money alone and harm alone are each wrong:

- **S0–S3, the financial band** — the finding's share of annualised spend, with
  an absolute floor so a pilot deployment never screams about three dollars.
- **H0–H3, the harm band** — a property of the *finding type*, shipped as data
  in a registry. An irreversible external effect (a refund issued without
  verification) is H3 whatever it cost; internal token waste is H1 however
  large.

`severity = max(S, H)`. Ranking is a different number again:

```
rank_score = impact_annualised × harm_multiplier × confidence ÷ effort_weight
```

Effort in the denominator means a cheap fix outranks an equally valuable
expensive one — it is the one you will actually do today. Confidence is the
**Wilson score lower bound** at 95%, so a finding seen twice in thirty cases
reads `low` and says so on the card. Below thirty cases no percentage renders
anywhere: suppressing your own charts at low n is a trust feature.

Findings under the materiality floor do not render at all; they are counted
behind a disclosure. A findings list that cries about three cents trains you to
ignore it.

### The tile contract

A number earns a KPI tile only if it can miss — there is a target or a prior
period — **and** Aelio ships an action that moves it. Counts that fail the test
(cases, variants, spans, tokens) live in the context bar, not as tiles. The five
that pass each render label, value, **basis**, comparison and a CTA, and a tile
in warn or bad swaps its navigational link for the specific fix.

The important one is **wasted spend**: a single figure that is by construction
entirely recoverable, summed from abandoned sessions, loop tax, cache misses,
unused tool schemas and redundant retries. Any addend whose inputs are unknown
is **excluded from the sum and named on the tile** — never silently treated as
zero.

```sh
aelio analyze ./spool --spec rules.yaml --dashboard console.html \
  --ledger actions.jsonl --targets targets.json --tools tools.json
```

Targets are yours to set; until one exists the tile says `no target set` and
renders neutral, never green.

### Applying is a CLI verb, not a button

The console is a static file and will not edit your repo behind your back, so
the drawer hands you the exact command:

```sh
aelio apply --insight loop-tax --target C-LOOP --mode observe \
  --metric tool_repeats_per_case --predicted 0.36 --ledger actions.jsonl
aelio dismiss --insight cache-destruction --reason expected --ledger actions.jsonl
aelio revert  --id C-LOOP-1757... --ledger actions.jsonl
```

That ledger closes the loop. The next render reads it back: a finding whose fix
is applied shows `Applied 4 d ago · observe` instead of a repeat button, the
Overview ribbon carries **saved to date** from observed impact only, and the
Actions screen shows predicted against observed per action — computed across
the windows either side of the apply timestamp, normalised per case so a change
in traffic volume cannot masquerade as a saving. Until enough traffic has run
past it the column reads `measuring… (3 more days)`, never a premature number.
When observed diverges from predicted by more than half, Aelio says so on its
own screen.

**A rule cannot reach `block` without an `observe` run on record** — the drawer
refuses it and so does the CLI, because a rule whose false-positive rate has
never been measured on live traffic has no business blocking anything.

Two guardrails worth stating plainly. Whole-case rules (`response`, `init`)
preview as **detection only**: "X eventually follows Y" cannot be decided at the
moment of a call, because what it requires has not happened yet, so Aelio flags
those sessions rather than offering to block them. And every figure the console
cannot compute renders as `unknown` with the missing attribute named — never
`0`, never a dash. Partial pricing marks every derived money figure with `~`.

### The process map

The Behaviour screen's map is laid out rather than drawn: a layered pass
assigns columns by longest path from `start`, a layer-sweep pass minimises
crossings, and every edge is routed as an **orthogonal polyline through its own
port**, so no two transitions enter a node at the same point. Stroke width is
compressed (`1 + 3·√share`, capped at 4px) and volume is carried as much by
opacity as by width, which keeps heavy edges from merging into slabs.

At rest the map is quiet: three edge labels, no colour but the cream modal
path. Hover is the information channel — everything non-adjacent drops to 10%,
labels appear on every adjacent edge, and the card reports what a raw count
cannot:

```
send_reply → no terminal activity
10 cases                                   25.0%
of everything leaving send_reply           25.0%
of everything entering no terminal activity 100.0%
```

Those two shares are computed server-side, because deriving them in the browser
from a coverage-filtered edge set gives percentages that are quietly wrong.

Two structural additions. A **`no terminal activity` sink** makes the sessions
that replied and never closed a node you can click, instead of a subtraction
the reader has to notice. And **flow conservation is checked on every render** —
where a node's inbound and outbound case counts disagree the node carries a
`⚠ ±n` chip and the panel header says so, because that gap is usually spans
dropped before ingest and is worth chasing rather than hiding.

An **edge coverage slider** defaults to 80% of cases and names what it hid; the
answer to a dense graph is fewer edges, not thinner ones. `View as table`
renders the same node and edge data for anyone who would rather read it.

The canvas carries its own navigation: zoom in and out (bounded 40%–250%, the
buttons disabling at the limits), a level readout that resets to 1:1 when
clicked, fit-to-view, an `Expand` control that roughly doubles the canvas, and
a **minimap** whose viewport rectangle tracks where you are and can be dragged
to pan. A position monitor reads `x y · zoom` in the corner. Wheel zooms, drag
pans, double-click fits, and with the canvas focused `+` `-` `0` `1` and the
arrow keys do the same from the keyboard.

## Light and dark (legacy static report)

The live console applies the theme the same way before first paint (`aelio/web/theme.js`,
stored under `aelio.theme`, defaulting to the OS preference). In the static report, both themes ship, chosen from a segmented switch in the top bar — both options
visible, the active one filled, so the control says what it will do before you
press it. The choice persists in `localStorage` and a first visit follows the
OS preference. The theme is applied before first paint, so a light-theme reader
never sees a dark flash.

Light is not the dark palette with the numbers flipped. Two things had to
change for it to read:

- **Cards need a ground to sit on.** Surfaces stay pure white per the brand, but
  the page behind them is a warm off-white from the cream family. With both at
  `#FFFFFF` the only thing separating a card from the page was a hairline.
- **The mark is a badge that inverts.** Following the brand's monogram rule, it
  is a white disc with a dark particle ring on dark, and a dark disc with a
  light ring on light — the ring inset so the disc keeps a clean margin.
- **The opacity ladder is retuned, not mirrored.** Black at 42% on white is
  perceptibly weaker than white at 42% on near-black — 3.0:1 against 4.2:1 —
  so each step moves up (`--hair` to 20%, `--ink-45` to 52%) to hold the same
  relationship the brand intends. Status hues darken for the same reason, and
  their tag borders derive from the active theme's hue rather than a hardcoded
  one.

One deliberate exception: **code, YAML and trace surfaces stay `#0D0D0D` in
both themes.** The brand pins the syntax token colours to that surface and they
are illegible on white. Nothing painted onto those surfaces may use a theme
token — there is a test enforcing it, because that is exactly how the `fix`
label went invisible the first time.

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
`aelio.gate.decision` span, so enforcement generates its own audit record — alongside
an `aelio.gate.inventory` span naming the full tool surface the session was
offered, which is the only place the tools that *never* fire are observable.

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
