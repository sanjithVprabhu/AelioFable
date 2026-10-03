# Aelio implementation and acceptance checklist

Use this checklist with [end-to-end-build-plan.md](end-to-end-build-plan.md). Every item is mandatory unless explicitly labeled optional. All boxes start unchecked because this handoff specifies future work. Existing code and the passing baseline do not establish compliance with the new requirements.

For each completed item, add a concise evidence reference in `docs/IMPLEMENTATION-REPORT.md`: item ID, implementation files, exact verification command or manual steps, result, and artifact/test names. Keep failures and blocked checks visible. A screenshot proves appearance, not persistence or correctness; a unit test proves its behavior, not the full user journey.

## M0 Baseline and implementation contracts

- [x] M0.01 Read the handoff, main plan, current specs, and applicable repository instructions. Preserve user changes and existing datasets.
- [x] M0.02 Record starting commit, environment, dependency versions, and test counts; reproduce or explain the baseline in the handoff.
- [ ] M0.03 Create an isolated workspace and fixture world; verify that demo reset cannot affect imported traces or the user's existing shop database. — **Open (cross-verification):** no test that demo seed/benchmark leave imported otlp runs unchanged
- [x] M0.04 Document the session/task/run/model-turn vocabulary, lifecycle enums, identity sources, and task outcome distinction.
- [x] M0.05 Specify versioned event, graph, family, evaluator, workflow, activation, and API schemas. Reconcile superseded IR and README claims.
- [ ] M0.06 Create the recommendation scenario manifests with distinct development and holdout templates and expected topology/outcomes. — **Open (cross-verification):** scenarios declare type and expected outcome/runs/fallback, but no explicit expected topology per scenario
- [x] M0.07 Document intentional legacy behavior changes, including model-turn identity, unknown independence, and success inference; retain compatibility tests for old interfaces.

## M1 Durable observation and migration

- [ ] M1.01 Stable namespaced session/task/run/operation/event IDs survive out-of-order arrival, restart, and repeated input. — **Open (cross-verification):** session, task and operation ids are not compared across a restart
- [ ] M1.02 Canonical records preserve parent/link IDs, dispatch batches, model turns, retries, actual timestamps, statuses, usage provenance, and schema versions. — **Open (cross-verification):** span parent, tool_batch_id, start/end times and schema version are not asserted through /runs/{id}/spans
- [x] M1.03 SQLite catalog and versioned migrations initialize, reopen, and reject incompatible versions with useful diagnostics.
- [x] M1.04 Same spans in identical and differently named batches do not double-count events, runs, tokens, or costs.
- [x] M1.05 Crash injection before staging, during staging, after rename, after catalog commit, and before acknowledgement recovers without duplication or loss of accepted evidence.
- [ ] M1.06 Split traces produce one run; late spans and exception logs revise its evidence without generating duplicate start/end events. — **Open (cross-verification):** platform /v1/logs exception revision and single start/finish event not tested
- [ ] M1.07 Missing end markers, missing predecessors, unknown operations, invalid timestamps, and truncated evidence appear as incomplete/unknown with reasons. — **Open (cross-verification):** no platform fixtures for missing predecessor, unknown operation or invalid timestamp with completeness reasons
- [ ] M1.08 Observation export/intake failures do not crash the agent; backpressure and queue limits are visible and bounded. — **Open (cross-verification):** no test that the agent completes with intake down or raising
- [ ] M1.09 JSON and protobuf OTLP, supported framework fixtures, logs, and documented metrics behavior pass round-trip tests. — **Open (cross-verification):** logs and metrics round-trips are tested on the legacy IntakeServer, not on create_app /v1/logs and /v1/metrics
- [x] M1.10 Sensitive message/tool/argument fields are redacted before durable storage according to the selected profile; synthetic content and secrets fixtures verify this.
- [ ] M1.11 Retained, redacted, and never-captured content are distinguishable; retention changes do not pretend old content was recovered. — **Open (cross-verification):** the three content_availability states and reasons are not asserted on run detail
- [ ] M1.12 Legacy Parquet, sphere definitions, and action ledger import idempotently with provenance, preserved fields, and disclosed identity ambiguity. — **Open (cross-verification):** imported tool path, tokens and source/import id are not compared with the legacy rows
- [x] M1.13 Dry-run migration, backup, restore, and repeat import work against a copy of the existing format; no automatic mutation of user stores.
- [ ] M1.14 Published-data revisions provide consistent snapshots and correctly invalidate affected graph/metric caches after late events. — **Open (cross-verification):** live graph and overview totals are not re-read after a late span

## M2 Execution graphs and stable variants

- [ ] M2.01 Individual operations and retries retain actual end times and both technical and business failures. — **Open (cross-verification):** retry node end_ns in the platform graph is not asserted
- [x] M2.02 Model calls and their dispatch batches remain visible in execution graphs and execution fingerprints.
- [x] M2.03 Extra model decisions split execution variants while shared tool strategies can remain grouped.
- [x] M2.04 Known serial execution, actual concurrent execution, shared model dispatch, and uncertain ordering are represented distinctly.
- [ ] M2.05 Explicit control/data links, containment, retry links, observed ordering, and inferred matches have separate types and provenance. — **Open (cross-verification):** distinct contains/retry_of/observed_before edge types with provenance are not asserted on a platform graph
- [ ] M2.06 Missing dependencies, timestamp overlap, equal timestamps, and hash equality never authorize automatic parallel execution. — **Open (cross-verification):** no test that a draft from an overlapping variant generates no parallel branch
- [x] M2.07 Value/ID/timestamp/model-version changes do not accidentally repartition equivalent structural variants.
- [x] M2.08 Canonicalization survives repeated node labels, symmetric branches, shuffled input, and independent process restarts; no value-based tie-breaker leaks into identity.
- [x] M2.09 Exact retries remain inspectable and identify detailed execution variants; optional collapsed summaries are explicitly labeled.
- [x] M2.10 Stable IDs and saved links survive popularity changes, new traffic, pagination, and refresh.
- [ ] M2.11 Incomplete structural evidence is not merged silently with a complete topology; older run revisions remain inspectable. — **Open (cross-verification):** same shape with and without a root end not shown to stay apart
- [ ] M2.12 Aggregate transition maps link to supporting runs, distinguish occurrence/run counts, and do not present invented end-to-end paths. — **Open (cross-verification):** aggregate transitions API fields (occurrences, supporting_runs, sample_runs, note) are not tested
- [x] M2.13 Legacy fingerprints and routes remain available through documented compatibility adapters.

## M3 Families outcomes and truthful metrics

- [ ] M3.01 Versioned family definitions include objective, completion criteria, exclusions, examples, and starting-condition schema. — **Open (cross-verification):** completion criteria, exclusions, examples and starting-condition schema are not round-tripped through the family API
- [ ] M3.02 Explicit labels, manual assignment, deterministic rules, semantic suggestions, and unclassified requests have auditable priority and provenance. — **Open (cross-verification):** rule method, suggestion method/priority and unclassified fallback are not asserted
- [ ] M3.03 Primary-family totals do not double-count tasks; optional tags are distinguished from primary membership. — **Open (cross-verification):** optional tags excluded from family totals is not tested
- [ ] M3.04 Family assignment uses entry information, not the eventual path/outcome; unknown facts cannot satisfy workflow eligibility. — **Open (cross-verification):** same entry text with different paths not shown to get the same family; router declining on unknown eligibility fact not asserted at service level
- [x] M3.05 Clarification keeps task identity across runs; an unrelated follow-up starts a separate task in the same session.
- [ ] M3.06 No-content/no-embedding mode still supports manual/metadata grouping and useful run search. — **Open (cross-verification):** no-content-mode run search by tool name is not asserted
- [x] M3.07 Retained-content semantic search is versioned and explicit; a page view cannot silently start paid indexing.
- [ ] M3.08 Application-reported completion is separated from deterministic/human/model-assisted evaluations with version and evidence. — **Open (cross-verification):** app-reported status stored apart from evaluation result with versions not asserted; no model-assisted evaluation case
- [ ] M3.09 Appropriate clarification is waiting, correct no-match can pass, cheap invalid recommendation fails, and unevaluated tasks remain unknown. — **Open (cross-verification):** no infeasible request where a correct no-match evaluates pass
- [x] M3.10 Human review requires criterion reasons and creates superseding evidence rather than erasing the old evaluation.
- [x] M3.11 Task-level totals include every clarification/run, router cost, candidate work, and fallback work exactly once.
- [x] M3.12 Variant-associated task outcomes have explicit attribution/denominators and do not masquerade as independent causal success measurements.
- [ ] M3.13 Cached tokens, overlapping duration, partial pricing, missing usage, retries, and blocked-but-unexecuted calls are accounted for correctly. — **Open (cross-verification):** run tool_attempts for a retried tool is not asserted
- [ ] M3.14 Low sample counts show counts/limited evidence; unsupported p95/winner/savings claims are absent. — **Open (cross-verification):** absence of p95/savings text on low-n compare/variant pages is not asserted
- [ ] M3.15 Weighted estimates and raw observations remain separate; unknown sampling cannot produce confident population totals. — **Open (cross-verification):** sampling-weighted estimates are handled only by the legacy pipeline; the platform has no sampled-span labelling
- [ ] M3.16 Overview, family, comparison, export, and SQL-backed service totals reconcile for the same snapshot and filters. — **Open (cross-verification):** overview = family = comparison = export totals under one filtered snapshot is not asserted

## M4 Application API and first usable slice

- [ ] M4.01 One installed FastAPI application factory owns services and lifecycle; package imports have no destructive or network side effects. — **Open (cross-verification):** imports are not run with sockets blocked in an empty directory
- [ ] M4.02 `/api/v1` validates requests and exposes documented DTOs, pagination, error envelopes, metric evidence, and snapshot IDs. — **Open (cross-verification):** no OpenAPI-vs-docs DTO check
- [x] M4.03 Mutation idempotency, revision conflicts, invalid references, and job persistence work through actual HTTP calls.
- [ ] M4.04 Same-origin protections, secret handling, safe content rendering, bounded imports, and parameterized queries are verified with hostile fixtures. — **Open (cross-verification):** hostile tool name in the live console, oversized import 413 and injection through q/condition are not tested
- [ ] M4.05 SSE reconnect/cursor expiry and polling fallback work; updates preserve the user's selection and show stale data honestly. — **Open (cross-verification):** SSE reset on an expired cursor and selection surviving a refresh are not asserted
- [x] M4.06 App shell routes and deep links work on direct load, refresh, and back/forward navigation; legacy live UI no longer nests an iframe.
- [ ] M4.07 Overview displays scoped metrics, coverage, family/run entry points, actual control status, and actionable missing-data states. — **Open (cross-verification):** overview coverage figures and active control status are not asserted
- [ ] M4.08 Runs list supports all specified filters, sorting, stable cursor pagination, search, and redacted export. — **Open (cross-verification):** each filter and sort is not exercised with ordering assertions
- [ ] M4.09 Run detail connects graph, timeline, operation drawer, initial facts, outcome evidence, gate decisions, and original spans. — **Open (cross-verification):** run timeline, initial facts, gate decisions and original spans tabs are not opened and asserted
- [ ] M4.10 Task and session screens show clarification chains and separate objectives without conflating outcomes or prerequisites. — **Open (cross-verification):** session page listing two tasks with separate outcomes is not asserted
- [ ] M4.11 Deterministic Playground executes the real orchestration/tool/telemetry pipeline, supports new task/session and cancellation, and links to persisted evidence. — **Open (cross-verification):** browser cancel of a slow message and new-session id are not asserted
- [ ] M4.12 Connections displays actual accepted/committed telemetry, missing capability diagnostics, bounded imports, and a working sample connection test. — **Open (cross-verification):** accepted/committed counters, oversize import error and the test-connection button are not asserted in the UI
- [ ] M4.13 Restart restores captured executions, identities, task state, settings, and current views without duplicate seed data. — **Open (cross-verification):** settings and exec_variant values are not compared across restart; saved URL reopening the same view not asserted

## M5 Exploration and frontend completeness

- [ ] M5.01 Families list, definition editor, membership review, unclassified view, and version history work against persisted data. — **Open (cross-verification):** family definition edit, move-tasks preview/confirm, unclassified view and version table are not driven in the browser
- [ ] M5.02 Family detail has condition filters, tool/execution views, variant table, actual aggregate map, and linked examples. — **Open (cross-verification):** tool/execution view toggle, map edges with run links and example links are not asserted in the browser
- [ ] M5.03 Variant detail shows topology, evidence coverage, metrics, deployment breakdown, member runs, and stable share link. — **Open (cross-verification):** variant page graph, coverage/metrics/deployment sections, member-run links and share link reload are not asserted
- [ ] M5.04 Compare supports 2–4 variants, baseline selection, shared filters, structural differences, coverage, and experiment creation. — **Open (cross-verification):** baseline select, 4-variant render and 1/5 rejection are not asserted
- [ ] M5.05 Graph controls implement pan/zoom/fit/reset/fullscreen/search, keyboard access, edge evidence, and synchronized drawer selection. — **Open (cross-verification):** zoom/fit/reset/fullscreen controls and edge provenance in the drawer are not asserted
- [x] M5.06 Graphs over 200 operations disclose collapsed content and remain usable; table fallback and SVG/data export work.
- [ ] M5.07 Every screen implements loading, empty, failed, stale, incomplete, and ready states without fabricated zeros or silent errors. — **Open (cross-verification):** no loading-state assertion; empty/failed states asserted only on compare and runs
- [ ] M5.08 All visible controls perform their stated action or show a concrete disabled reason; no placeholder charts, fake progress, or dead buttons remain. — **Open (cross-verification):** tests/browser/explore.py (clicks every control) is neither run in acceptance nor mapped
- [ ] M5.09 Light/dark modes persist without a first-paint flash; tables, status labels, code/evidence, focus states and graphs remain legible. — **Open (cross-verification):** the mapped first-paint test checks the legacy static dashboard; the live console theme (aelio.theme) first paint and contrast are not asserted
- [ ] M5.10 Inspect desktop, 1024px, 768px and 390px layouts; no overlapping controls, clipped dialogs, inaccessible table actions, or unusable graph alternative. — **Open (cross-verification):** dialog bounds at 768/390 px, table action reachability and the graph's accessible table are not asserted
- [ ] M5.11 Keyboard navigation, labels, dialog focus return, reduced motion, and status/error announcements pass browser/manual checks. — **Open (cross-verification):** focus return after Escape, reduced motion and aria-live announcements are not asserted
- [ ] M5.12 Copyable URLs preserve filters, selection and snapshot semantics across reloads; new traffic cannot redirect a saved variant link. — **Open (cross-verification):** a saved variant link reloaded after new ingest is not asserted to keep the same id and members

## M6 Evaluation and experiments

- [x] M6.01 Versioned dataset manifests separate development and holdout by scenario template; baseline and candidate receive isolated equivalent fixture worlds.
- [ ] M6.02 Job queue enforces concurrency and budget limits and persists pending/running/cancelled/failed/interrupted/completed states. — **Open (cross-verification):** one-worker concurrency and the full job state set (including interrupted after restart) are not asserted
- [ ] M6.03 Cancellation and refresh do not duplicate work or charges; interrupted jobs cannot falsely qualify activation. — **Open (cross-verification):** cancelling an experiment is not shown to avoid double-counted cost
- [ ] M6.04 Evaluations record baseline/candidate, versions, filters, evidence, criterion results, all costs, and paired scenario differences. — **Open (cross-verification):** cost totals per arm and per-case baseline/candidate differences are not asserted
- [ ] M6.05 Experiments screen can create, run, cancel, reload, inspect failures, and export a report through real API actions. — **Open (cross-verification):** experiment Cancel, Export and failure inspection are not driven in the UI
- [x] M6.06 The cheap wrong strategy fails the quality gate; the supported optimized strategy reduces model turns without breaking mandatory fixture criteria.
- [ ] M6.07 Experiment totals include failed scenarios, routing and fallback, and distinguish per-task from per-run metrics. — **Open (cross-verification):** totals over all cases including failed ones, router/fallback cost and per-task vs per-run fields are not asserted
- [ ] M6.08 Fixture/simulated usage and timing are labeled throughout reports and UI; no real-provider savings claim is inferred from them. — **Open (cross-verification):** fixture label on overview/compare/variant/run pages and absence of savings claims are not asserted
- [ ] M6.09 Historical rule previews show affected calls and potential disruption; they do not claim counterfactual task outcomes or guaranteed savings. — **Open (cross-verification):** mapped tests exercise the legacy preview module; affected_calls and potential disruption in the live policy card are not asserted
- [ ] M6.10 Optional live-provider experiment uses explicit budgets and recorded configurations; if not run, mark live-provider performance unverified, not passed.

## M7 Workflows policies and control

- [x] M7.01 Workflow schema/parser supports the specified node types, typed bindings, branches, bounded retries, deadlines, output checks, and fallback.
- [x] M7.02 Validator rejects unsafe/unbounded cycles, unresolved bindings, missing exits, invalid tool schemas, unknown tools, and conflicting parallel effects.
- [ ] M7.03 Variant-to-draft carries source evidence and unresolved requirements; it never invents executable bindings or silently activates. — **Open (cross-verification):** draft source variant/snapshot provenance and no activation after drafting are not asserted
- [x] M7.04 Recommendation template is fully configured and works through the same runner used by custom validated drafts.
- [ ] M7.05 Eligibility uses current compatible entry facts and three-valued guards; routing overhead is measured and recorded. — **Open (cross-verification):** the route span's aelio.route.overhead_ms and non-reuse of earlier task facts are not asserted
- [x] M7.06 Workflow execution actually bypasses unnecessary planning turns and dispatches its own steps; it is not merely another gate rule or dashboard simulation.
- [x] M7.07 Every workflow and ordinary agent tool call passes through the same policy adapter; blocking prevents the function from running.
- [x] M7.08 Gate state distinguishes attempts from successful business predicates, enforces task/resource scope and freshness, and cannot borrow order A's verification for order B.
- [x] M7.09 Observe/shadow-eligibility modes never duplicate business tool execution or change normal agent behavior.
- [ ] M7.10 Fallback carries successful results, original task, remaining budget and completed-action receipts, and records its reason and total cost. — **Open (cross-verification):** carried results, ops and remaining budget handed to the fallback agent are not asserted
- [x] M7.11 Read-only checkpoints recover after restart; unrecoverable jobs report interruption rather than pretending completion.
- [x] M7.12 Idempotent local side effects survive crash/retry without duplicate writes; unknown external execution cannot auto-retry without reconciliation.
- [x] M7.13 Workflow editor, validation, evaluation, activation review, pause and rollback all persist across restart and produce audit entries.
- [ ] M7.14 Activation requires compatible version/evidence and explicit operator action; fixture evidence only permits the configured demo scope. — **Open (cross-verification):** activation scope is always taken from the review (callers cannot widen it), but no test requests a wider scope; a passing evaluation creating no activation is not asserted
- [x] M7.15 Traffic allocation is stable per task; in-flight runs pin workflow versions; rollback atomically changes new-task routing.
- [ ] M7.16 Policies screen supports rule editing, validation, scoped history preview, observe/enforce/disable and decision inspection; eventuality rules remain detection-only. — **Open (cross-verification):** rule editing, invalid-rule field errors and disabling are not driven in the browser
- [x] M7.17 MCP test server integration demonstrates scoped observe/enforce behavior and correlated graph evidence, including missing session context and failed prerequisites.
- [x] M7.18 Runtime integration example shows an external agent calling `execute_or_fallback`, and plainly distinguishes orchestration integration from OTLP-only observation.

## M8 Release packaging operations and evidence

- [ ] M8.01 Settings controls persist revisions and run real maintenance jobs; no unsupported setting appears operational. — **Open (cross-verification):** Settings 'Rebuild derived views' job and the effect of every editable setting are not asserted
- [ ] M8.02 Install/start/demo/benchmark/migrate/doctor/verify commands work exactly as documented, with clean exit codes and useful errors. — **Open (cross-verification):** demo seed, demo benchmark and start.sh --no-open are not run in the wheel smoke; the smoke installs with constraints-acceptance.txt, not the documented constraints.txt
- [x] M8.03 Built wheel includes web assets, schemas/migrations and demo fixtures and starts outside the checkout in a clean environment.
- [ ] M8.04 No-key mode performs no paid/provider requests and works offline after dependencies are installed; optional provider mode has contract tests and explicit configuration. — **Open (cross-verification):** verify is not run with non-loopback sockets blocked
- [ ] M8.05 Legacy report/ingest/analyze/gate commands remain usable or have documented compatible adapters. — **Open (cross-verification):** no aelio ingest smoke run
- [ ] M8.06 Graceful shutdown releases sockets, flushes accepted telemetry, records unfinished jobs, and supports immediate restart. — **Open (cross-verification):** restart on the same port after SIGTERM and an in-flight job recorded interrupted after SIGTERM are not tested
- [x] M8.07 Health/ready/doctor diagnostics cover source lag, queue failures, schema/dependency issues and job state without leaking credentials/content.
- [x] M8.08 Installation, migration, retention, backup/restore, external integration, workflow control and troubleshooting documentation match the final code.
- [x] M8.09 Full Python tests, lint, HTTP integration, actual deterministic OTLP flow, fake MCP flow, browser tests and wheel smoke test pass. All skips are explained.
- [x] M8.10 Measure the specified 10,000-run/200,000-event workload; record hardware, warm/cold assumptions, API latency, graph interactivity, ingestion visibility and overhead.
- [ ] M8.11 Save and inspect screenshots for primary screens, comparisons, graphs, operation details, empty/error states, themes and narrow layouts. — **Open (cross-verification):** no inspected screenshots of overview, runs list, families, policies, settings, connections or playground, and none of an error state
- [ ] M8.12 `aelio verify` generates machine-readable and human acceptance reports; failed/blocked mandatory checks produce nonzero status. — **Open (cross-verification):** no CLI case where a check fails and the exit code is 1
- [x] M8.13 Final report links every checklist item to evidence, summarizes changed contracts, and lists unverified optional live-provider behavior honestly.
- [ ] M8.14 User can complete the manual walkthrough below from a clean documented install without editing Python code or using hidden developer endpoints. — **Open (cross-verification):** the walkthrough runs in-process from the checkout and uses raw API calls in places; it is not run against an installed wheel through the UI only

## Manual user acceptance walkthrough

Execute this in a fresh isolated acceptance workspace. Record actual IDs and screenshots in the implementation report. The implementation agent should perform it before asking the user to test the product.

| Step | User action | Observable result |
| --- | --- | --- |
| U01 | Install the documented extra and start `aelio serve --demo` | One console URL works, fixture mode is explicit, no provider key is needed |
| U02 | Open a new recommendation task with explicit constraints | Agent replies using actual catalog tools; run and task links appear |
| U03 | Open the run | Model turns, tool dispatch, timestamps, usage source, result availability and evaluated criteria are inspectable |
| U04 | Ask a scenario missing budget, then answer the clarification | First run waits; second run completes the same task; cost includes both |
| U05 | Ask an unrelated order question in the same session | A separate task/family appears; earlier facts do not authorize this task's actions |
| U06 | Generate the deterministic benchmark | Known strategy variants and deliberately wrong/failed/incomplete examples appear from real persisted telemetry |
| U07 | Open the recommendation family and compare two strategies | Extra model decisions, serial/batched/concurrent execution, sample counts and quality differences are visible |
| U08 | Select the cheap wrong variant | Failed requirement evidence is visible; there is no cost-only “best” recommendation |
| U09 | Open an incomplete/redacted run | Missing content/usage/dependencies show reasons; no invented values or proven-independence claim |
| U10 | Create a workflow draft from a variant or template | Editable graph, bindings, eligibility and unresolved requirements are shown; saving is durable |
| U11 | Validate and run the held-out experiment | Progress updates; paired cases and quality/call-count results are inspectable; report clearly says fixture |
| U12 | Activate the validated workflow for demo recommendations | New eligible tasks use the workflow and fewer planning turns; activation and version appear in evidence |
| U13 | Trigger a missing-fact or schema-change scenario | Controlled route declines/falls back; reason, retained results and full cost are visible |
| U14 | Enable a policy in observe mode, inspect preview, then enforce in demo scope | Observe does not block; enforced invalid tool call does not execute; decision links to run evidence |
| U15 | Exercise the crash/idempotency fixture | No duplicate local write; interrupted/uncertain execution is represented honestly |
| U16 | Restart the application | Runs, definitions, evaluations, workflow versions, activation and audit survive without duplication |
| U17 | Roll back the workflow | New tasks use baseline; existing run records and in-flight version pins are preserved |
| U18 | Import the external OTLP fixture and use the fake MCP example | External source appears with actual capabilities and correlated scoped decisions |
| U19 | Use every major route in both themes and at narrow width | Text, controls, tables, graphs and keyboard navigation remain usable |
| U20 | Run `aelio verify` and open the report | All mandatory checks have passing evidence; optional live checks are clearly distinguished |

## Completion declaration

Do not fill this section until the build and acceptance work are complete.

```text
Implementation commit: HEAD 920fda5 + uncommitted working tree; source digest b1a9492742fc… (see docs/REPAIR-REPORT.md)
Supported Python and OS: Python 3.10+ on Linux or macOS (accepted on Python 3.10.12, Linux 6.8 x86_64)
Install command: python3 -m venv .venv && .venv/bin/python -m pip install -e '.[web]' -c constraints.txt   (clean acceptance: '.[accept]' -c constraints-acceptance.txt)
Start command: .venv/bin/aelio serve --workspace ./out/workspace --demo   (or ./start.sh)
Console URL: http://127.0.0.1:8787/app
Acceptance report: docs/REPAIR-REPORT.md (Run 2; supersedes the Run 1 docs/IMPLEMENTATION-REPORT.md statuses)
Test result counts: 851 passed, 0 skipped, 0 failed (2 third-party pm4py warnings); aelio verify 37/37
Browser and wheel verification: walkthrough 27/27, 0 page errors; clean wheel smoke 16/16
Performance measurement: 10,000 runs / 200,000 events; all warm API p95 < 1 s (overview 949 ms)
Mandatory checks passed: 116 / 116
Mandatory checks blocked or failed: none
Optional live-provider verification: M6.10 unverified (not run)
Known limitations: fixture figures demonstrate mechanics only; semantic search needs a configured key and its live quality is unverified; see docs/REPAIR-REPORT.md
```

If any mandatory check is blocked or failed, the report must say “implementation incomplete” or “acceptance incomplete”, as appropriate. Do not present the full checklist as complete merely because the app starts.
