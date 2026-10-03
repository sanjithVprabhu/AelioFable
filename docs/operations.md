# Operating Aelio

Install, run, integrate, maintain and troubleshoot the local Aelio app. Commands are the ones
exercised by the release acceptance recorded in `docs/REPAIR-REPORT.md` (which supersedes
`docs/IMPLEMENTATION-REPORT.md`).

## Install

Requirements: Python 3.10+ on Linux or macOS. No API key, network service or database server.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[web]' -c constraints.txt        # from a checkout
# or, from a built wheel:
.venv/bin/python -m pip install 'aelio-0.1.0-py3-none-any.whl[web]' -c constraints.txt
```

`constraints.txt` pins the tested versions. Add the `test` extra (`'.[web,test]'`) to run the
test suite, then `python -m playwright install chromium` for the browser tests.

If your system Python lacks `ensurepip`, create the venv with `--without-pip` and install with
an existing pip: `pip --python .venv/bin/python install ...`.

## Start

```bash
./start.sh                                  # installs if needed, runs doctor, opens the browser
# or directly:
.venv/bin/aelio serve --workspace ./out/workspace --demo
```

Open <http://127.0.0.1:8787/app>. The start-up banner prints the console and OTLP URLs, the
workspace and schema version, the retention profile, the provider mode, and which demo data
was seeded on this start.

| Option | Meaning |
| --- | --- |
| `--workspace PATH` | workspace directory (default `./out/workspace`), created if missing |
| `--demo` | enable the deterministic shop agent and seed missing demo data; never resets anything |
| `--port`, `--host` | default `127.0.0.1:8787`; binding beyond localhost is your decision |
| `--latency-scale X` | simulated tool latency in the demo agent (0 = instant) |
| `--provider openai-compatible` | optional live model (see below) |

`start.sh` options: `--workspace`, `--port`, `--no-open`, `--fresh`, and `--legacy` for the
previous static report flow. `--fresh` deletes and recreates the script's own `.venv` (unless a
virtualenv is already active, which it never touches) and reinstalls the package; it does not
create, reset or delete any workspace. To start from an empty workspace, pass a new
`--workspace` directory.

Ctrl-C shuts down gracefully: accepted telemetry is flushed, running jobs are recorded as
interrupted, and the port is released for an immediate restart.

## Other commands

```bash
aelio demo seed      --workspace W              # seed missing demo data only
aelio demo benchmark --workspace W --split holdout|development
aelio doctor         --workspace W --port 8787   # exit 1 if a required check fails
aelio verify         --workspace ./out/acceptance [--report PATH] [--no-restart]
aelio workspace migrate --workspace W --from <legacy input> [--from ...] [--dry-run]
aelio workspace restore --workspace W --backup W/backups/<stamp>
aelio workspace rebuild-identities --workspace W [--batch 500]
```

`workspace rebuild-identities` recomputes execution and tool-strategy identities into a new
generation in resumable batches. Old variant links keep resolving: a variant whose runs split
across several new identities reports `split: true` with every candidate rather than picking one.
`workspace migrate` publishes current identities before it exits and reports them under
`identities`. A server start also queues a rebuild whenever stale runs remain, including after an
earlier rebuild job failed or was cancelled.

`aelio verify` runs the deterministic acceptance journey (36 required checks, V01–V37
except V13, plus the optional OTLP protobuf intake check V13, which needs `opentelemetry-proto` from the `web` extra) in a disposable acceptance workspace and writes
`report.json` and `report.md`. Its status is `pass` only when every required check ran and
passed; a failed check gives `fail`, and a missing or unknown check (including V28 when
`--no-restart` skips the restart) gives `incomplete`. Both exit 1. It refuses to touch a
standard workspace or a directory with non-evidence files.

The CLI journey is one part of release acceptance. Full acceptance also needs the collected
browser tests, the clean-wheel smoke test, the migration/restore drill and the scale
measurement, which `scripts/release_evidence.py check` aggregates against a source manifest.

## Release acceptance

Use a clean environment that cannot see user-site or system packages, then record each piece
of evidence into one directory. Every file carries the source manifest digest (hashes of the
code, tests, fixtures and pins; docs and runtime data are excluded), so evidence recorded
before a code change is reported as stale.

```bash
python3 -m virtualenv /tmp/aelio-accept          # include-system-site-packages = false
PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s -m pip install -e '.[accept]' \
    -c constraints-acceptance.txt
PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s -m playwright install chromium
PY="env PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s"
EV=out/repair-acceptance/run2/evidence

$PY scripts/release_evidence.py run-suite  --evidence $EV --python /tmp/aelio-accept/bin/python
$PY scripts/release_evidence.py run-verify --evidence $EV --workspace out/repair-acceptance/run2/verify-ws \
    --python /tmp/aelio-accept/bin/python
$PY scripts/migration_drill.py --source out/acceptance --out out/repair-acceptance/run2/migration-drill --evidence $EV
$PY scripts/wheel_smoke.py --out out/repair-acceptance/run2/wheel --evidence $EV
$PY scripts/perf_scale.py --workspace out/repair-acceptance/run2/perf-ws --runs 10000 \
    --report out/repair-acceptance/run2/perf.json --evidence $EV
$PY tests/browser/walkthrough.py --workspace out/repair-acceptance/run2/walkthrough-ws \
    --shots out/repair-acceptance/run2/walkthrough-shots --report out/repair-acceptance/run2/walkthrough.json \
    --evidence $EV
$PY scripts/release_evidence.py check --evidence $EV      # writes release-evidence.json and .md
```

- `run-suite` runs the full pytest suite (browser tests included) and ruff; the `suite`
  artifact passes only with no failed and no skipped tests and a clean lint. A skip, usually a
  missing dependency such as the Playwright browser, is an omission and fails acceptance. An
  evidence-map reference to a skipped test is also a failure. Set `AELIO_BROWSER_SHOTS` to keep
  the browser tests' screenshots.
- The migration drill only reads the source workspace (SQLite online backup from a read-only
  connection) and does every migrate, rebuild, restore, newer-schema and start-up test on
  copies. The source must still be at an older schema; any pre-Run 2 workspace works (for example
  `out/acceptance`, written by Run 1's `aelio verify`).
- The wheel smoke test builds the wheel, installs it with the `web` extra into a fresh
  virtualenv outside the checkout, and drives the installed CLI, server, examples and restart.
- The walkthrough starts its own server on a fresh workspace and performs U01–U19 and the
  repair steps RU01–RU10 through the console, then crawls every screen at four widths in both
  themes and runs the edge-case pass.
- Screenshots referenced by `docs/release-evidence-map.json` must be copied to
  `$EV/screenshots/` and listed with their SHA-256 and what was observed in
  `$EV/inspected.json` after a person or agent has looked at them.
- `check` maps every required checklist ID (`docs/execution-checklist.md`,
  `docs/repair-checklist.md`, findings and walkthrough IDs) to its tests and artifacts through
  `docs/release-evidence-map.json`. A missing row, a missing/skipped/failed test, a failed step
  or stale evidence makes the status `incomplete` and the exit code 1. The optional
  live-provider item M6.10 is reported as `optional_unverified` unless run.

## Workspaces, safety and storage

A workspace holds everything: `catalog.sqlite` (metadata, schema v9), `parts/` (immutable
Parquet event parts), `spool/` and `staging/` (crash-safe intake), `backups/`, `exports/`,
`demo/` (the fixture shop world) and `scratch/` (temporary per-case worlds, cleared on start).

- Aelio never resets or overwrites an existing workspace. `--demo` only adds missing seed data.
- It will not adopt a non-empty directory that is not an Aelio workspace.
- Demo refunds only change the sandbox world inside the workspace. Experiments run each case in
  an isolated copy.
- A catalog with a newer schema than the installed Aelio is refused with a message telling you
  to upgrade or restore a backup.

## Migration from the legacy format

```bash
aelio workspace migrate --workspace ./out/workspace --from path/to/store --dry-run
aelio workspace migrate --workspace ./out/workspace --from path/to/store \
    --from traces/otlp-spool --from flows.spheres.json --from actions.jsonl
```

Accepted inputs: a legacy Parquet store, an OTLP JSON spool folder, `*.spheres.json` sphere
definitions, and `actions*.jsonl` ledgers. `--dry-run` reports counts, identity ambiguity and
what would be imported without writing. A real run first takes an online backup of the catalog
into `backups/<stamp>/`, then imports idempotently with provenance. Repeating the same import
changes nothing. Source files are only read.

## Backup and restore

Every migration makes a backup automatically. To restore:

```bash
aelio workspace restore --workspace ./out/workspace --backup ./out/workspace/backups/<stamp>
```

Stop the server first. Restore checks the backup's integrity, replaces the catalog atomically
and removes stale WAL files. The catalog keeps the schema version it was backed up with: a
pre-migration backup stays at its old version, so an older Aelio can open it unchanged, while
starting this Aelio migrates it again (after taking a new backup). A same-version restore runs
intake recovery immediately; otherwise it runs on the next start. Parquet parts are immutable,
and parts the restored catalog does not reference are removed by that recovery. A backup with a
newer schema than this Aelio supports is refused. For a full copy, stop the server and copy the
workspace directory.

## Operations, keys and receipts

- Idempotency keys and their operation rows are kept for 30 days after they finish
  (`operations.RETENTION_DAYS`). They are purged at startup, and never while pending, running
  or uncertain, so an in-flight key cannot expire into a duplicate execution.
- Tool receipts are kept with the run and are not purged.
- After a crash, startup marks unfinished operations `interrupted` and settles write receipts
  left `started` through the tool's status lookup. The counts are shown in Diagnostics under
  "Recovery on start".
- An `uncertain` write with no status lookup blocks further writes of that tool on that
  resource. Resolve it by checking the downstream system.
- Workflow checkpoints keep demo output values for fixture runs only, and expire after 7 days.
  A question waiting for the user expires after 24 hours
  (`workflow.clarification_expiry_s`). After a restart, read-only workflow executions continue
  automatically in a new run. Executions that cannot continue (a write at the resume point,
  missing values, an incompatible version, or an exhausted deadline) show their reason on the
  task and in Diagnostics.

## Retention and privacy

Settings → Content retention (applies to future capture only; earlier discarded content is
never "recovered"):

| Profile | Keeps |
| --- | --- |
| `redacted` (default for new workspaces) | structure, timings, usage, allow-listed tool argument names |
| `messages` (the demo sets this) | plus prompts and answers |
| `full` | plus tool payloads |

Retained content is scrubbed of known secret patterns before storage under every profile. The
patterns cover `sk-` style API keys, bearer tokens, AWS access key ids and email addresses.
Pattern matching cannot catch every secret, so use `redacted` for sensitive traffic. The UI
distinguishes retained, redacted and never-captured content. Exports are redacted and guard
against spreadsheet formula injection.

## Connecting an agent (observation only)

Point any OTLP/HTTP exporter at `http://127.0.0.1:8787/v1/traces` (JSON or protobuf; also
`/v1/logs` and `/v1/metrics`). Standard GenAI semantic conventions are enough. Optional
`aelio.*` attributes give exact identity and structure (see `docs/contracts.md`).

- Example: `python examples/otlp_external_agent.py --endpoint http://127.0.0.1:8787` sends a
  realistic multi-turn trace with only the standard library. `--write FILE` saves it for
  import instead.
- Files: Connections → Import a file (OTLP JSON). Imports are idempotent background jobs, and
  their run ids are namespaced by import.
- Connections → Send test trace exercises the real intake end to end.
- To require a token, turn on Settings → Require intake token, reveal or rotate it on
  Connections, and send `Authorization: Bearer <token>`.
- Intake limits: 8 MiB per request (413 above that). A failed batch is recorded and shown under
  Data quality; it never crashes the server or the agent.

Framework instrumentation goes through the same intake. Tested dialects (fixtures in
`testdata/frameworks/`):

| Dialect | Fixture | Mapped |
| --- | --- | --- |
| OpenInference (LangChain) | `openinference_langchain.json` | `openinference.span.kind` LLM/TOOL, `tool.name`, `llm.token_count.*`, `llm.model_name`, `llm.provider` |
| OpenLLMetry / Traceloop (LangChain) | `openllmetry_langchain.json` | `gen_ai.*`, `traceloop.span.kind`, `traceloop.entity.name` |
| Pydantic AI 2.37 (instrument v5) | `pydantic_ai_testmodel.json` | `gen_ai.*`; aggregated agent usage is not double counted |

Each run records the adapter and dialect (`adapters`, e.g. `otlp-genai-aelio/1+openinference`).
Explicit `aelio.run_id` / `aelio.task_id` win; without them the trace is the run and the task is
the run itself — nothing is inferred from timing or prompt text. Missing usage stays unknown.
Vendor content fields (`input.value`, `output.value`, `metadata`, `llm.input_messages.*`,
`traceloop.entity.*`, `pydantic_ai.all_messages`, `final_result`, `logfire.msg`, exception
messages, …) are withheld before the spool under `redacted`; vendor argument fields
(`tool.parameters`, `tool_arguments`) are masked with the argument allow-list; every other
string attribute is scrubbed for credentials and addresses. Unrecognised attributes are kept as
structure (scrubbed) and do not change graph identity.

Observation never changes the agent's behaviour. Exporters post asynchronously, so intake
latency is not on the agent's path.

## Searching retained content

Search is off until an operator builds an index (Settings → Search, or
`POST /api/v1/search/indexes {"backend": "lexical"|"semantic", "max_texts"?}`). Page views and
`GET` requests never start indexing or send text anywhere.

- `lexical` uses the offline hashing embedder: no key, no egress. It matches shared words, not
  meaning ("money back" does not find "refund"), and is labelled lexical everywhere.
- `semantic` uses the OpenAI embedding adapter. It is available only when `OPENAI_API_KEY` is set
  in the server environment (`AELIO_EMBED_MODEL` selects the model, default
  `text-embedding-3-small`). Building the index sends retained, already-scrubbed run text to the
  provider; a semantic query is an explicit `POST /api/v1/search` and sends the query too.
  `max_texts` bounds the build before any batch is sent; exceeding it publishes nothing.
- Only runs with retained content are indexed; redacted-only runs are counted, never sent. A
  generation is published atomically and replaces the previous one for that backend; a cancelled,
  failed or interrupted build publishes nothing. Documents record run revision, content hash,
  retention profile, redaction version, provider, model and dimension. A content change removes
  the run's document; a deleted run or a stricter retention profile removes documents and
  snippets. A different embedding model or dimension is refused (409 `index_mismatch`) until the
  index is rebuilt.
- Results carry score, snippet availability, provenance and evidence links; filters
  (`family`, `agent`, `source`, `condition`, …) apply before ranking. Similarity is a retrieval
  hint, never a family assignment or a policy fact.

## Controlling an agent

### MCP tool gate

`aelio-gate` wraps any MCP stdio server and applies policy rules to its tool calls:

```bash
aelio-gate --spec examples/mcp_refund_rules.yaml --observe \
    --export http://127.0.0.1:8787/v1/traces -- python your_mcp_server.py
```

`--observe` records `would_block` and forwards the call, and forwards the upstream `tools/list`
result unchanged (what enforcement would withhold is recorded separately); without it, matching
calls are blocked before execution and unearned tools are withheld from `tools/list`. A direct
`tools/call` is always re-checked, so withholding is a convenience, not the control.
`--require-session` refuses calls without session metadata. `--export` sends the decisions as
OTLP, so they appear in run graphs as gate nodes.

Prerequisites use the same scoped facts as platform policies. A fact is recorded only from a
completed call (no JSON-RPC error, no `isError`) and, when the rule declares `success`, only from
a structured result (`structuredContent` or a single JSON-object text block) that satisfies the
typed predicate; prose and malformed output establish nothing. Facts are scoped to the task
(`_meta["aelio/task"]`, defaulting to the conversation) and to the resource argument named by
`resource`, expire after `max_age`, and are revoked when the unscoped session is re-initialised.
The startup log states each rule's guarantee:

| Rule declares | Guarantee |
| --- | --- |
| `resource` and `success` | `verified_scoped` — business predicate on a structured result, same task and resource |
| `resource` only | `completed_scoped` — completed without error, same task and resource |
| neither (legacy) | `completed_in_task` — completed earlier in the task; not authorization for a resource |

Facts live in memory by default (no restart continuity). `--facts PATH` keeps them, with an
outcome receipt for every upstream result, in a SQLite file that survives restarts. Run
`python examples/mcp_gate_demo.py` for a scripted demonstration against the bundled fake MCP
server.

### Runtime integration (orchestration)

To let Aelio run a validated workflow for eligible tasks and fall back to your agent otherwise,
call `Runtime.execute_or_fallback(task_context, input_data, agent_fallback)` and route tool
calls through `Dispatcher.dispatch` so policies apply to both paths. See
`examples/runtime_integration.py`. This is different from OTLP observation, which only watches.

### Workflow lifecycle (console)

1. Workflows → New from template (or create a draft from a variant). Edit, then Validate.
2. Run sandbox evaluation: a paired experiment on the held-out scenario split against the agent
   baseline. Fixture usage and timing are labelled throughout.
3. Activation tab: the review lists qualifying evidence and problems. Activate requires a
   completed experiment for that exact version whose quality gate passed. Fixture evidence only
   authorises the demo scope.
4. Pause stops routing new tasks. Roll back atomically returns new tasks to the previous
   activation or the agent. In-flight runs keep their pinned version.

Every step is persisted and audited: the workflow's History tab, Settings → Audit log, or
`GET /api/v1/audit`.

### Policies

Policies → New policy. Start in Observe, use Preview on history to replay recorded calls (this
is not a counterfactual outcome or a false-positive rate), then Enforce for the scoped family.
`eventually` rules are detection-only.

## Optional live model provider

Off by default. Fixture mode makes no network calls and needs no key.

```bash
export AELIO_PROVIDER_API_KEY=...            # never written to disk or shown by the API
export AELIO_PROVIDER_MODEL=gpt-4o-mini
export AELIO_PROVIDER_BASE_URL=https://api.openai.com/v1   # any OpenAI-compatible endpoint
export AELIO_PROVIDER_MAX_CALLS=50           # per-process budget
aelio serve --workspace ./out/workspace --demo --provider openai-compatible
```

Scope: only the workflow's `model` step in interactive Playground tasks. Benchmarks and sandbox
experiments always use the fixture, so nothing spends implicitly. The model picks among the
retrieved candidates and writes the answer text. Product claims are rebuilt from catalog
records, and an invented product id, a provider error or an exhausted budget makes the
workflow fall back to the agent with the reason recorded. The adapter is covered by contract
tests against a local fake server (`tests/test_providers.py`). It has not been validated
against a paid provider in this repository.

## Health and diagnostics

- `GET /healthz` (liveness) and `GET /readyz` (catalog and intake ready).
- Settings → Diagnostics, or `GET /api/v1/diagnostics`: ingest lag, failed batches, jobs by
  state, recovery actions on start, schema version, provider mode and paid request count. No
  credentials or content are included.
- `aelio doctor`: dependencies, schema compatibility, failed batches, unfinished jobs, writable
  workspace, port availability and provider configuration. Key values are never printed.

## Troubleshooting

| Symptom | Cause and fix |
| --- | --- |
| `error: the console needs the web extra` | `pip install -e '.[web]' -c constraints.txt` |
| `port 8787: in use` from doctor | another server is running; use `--port` or stop it |
| `workspace ... is not an Aelio workspace` | the directory has other files; choose an empty or new path |
| `catalog schema vN is newer` | upgrade Aelio, or `aelio workspace restore` an older backup |
| Overview says "No telemetry yet" | click Run the demo benchmark (with `--demo`), import a file, or point an exporter at `/v1/traces` |
| 401 on `/v1/traces` | Require intake token is on; send the Bearer token or turn it off |
| 403 `csrf` / `cross_origin` on API writes | API mutations must come from the console origin with the token from `/api/v1/config` |
| Runs marked incomplete | read the reasons on the run page (for example `missing_end_marker` or `usage_missing`). The exporter did not send that evidence. |
| Experiment `interrupted` | the server stopped mid-job; start a new experiment. Interrupted runs never qualify activation. |
| Browser tests skip | install Chromium with `python -m playwright install chromium` |
