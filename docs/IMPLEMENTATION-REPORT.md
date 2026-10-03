# Aelio implementation report

> **Superseded 2026-10-03.** This is the historical Run 1 report, kept unchanged below. The
> audit in [IMPLEMENTATION-AUDIT.md](IMPLEMENTATION-AUDIT.md) found defects behind several of
> its passes; the current status for every checklist item is in
> [REPAIR-REPORT.md](REPAIR-REPORT.md) (Run 2).

**Status: implementation incomplete.** The product works end to end. The deterministic
acceptance journey (28/28), the 19-step browser walkthrough, 658 tests, the clean-wheel smoke
test and the 10,000-run performance targets all pass. Four mandatory checklist items are only
partly met; they are listed under [Open items](#open-items) and marked ⚠ in the tables below.
The optional live-provider experiment (M6.10) was not run.

## Environment and how to reproduce

| | |
| --- | --- |
| Starting commit | `920fda5` (work is uncommitted on top of it) |
| OS / Python | Linux 6.8 x86_64, 12 cores, Python 3.10.12 |
| Pinned dependencies | `constraints.txt` (FastAPI 0.116.1, Starlette <0.48, uvicorn 0.52.4, pyarrow 21.0.0, pydantic 2.13.5) |
| Baseline before this work | 589 passed (`out/acceptance/baseline-tests.txt`) |

```bash
python3 -m venv .venv && .venv/bin/python -m pip install -e '.[web,test]' -c constraints.txt
.venv/bin/python -m playwright install chromium
.venv/bin/python -m pytest -o addopts='' -q                                # 658 passed
.venv/bin/python -m ruff check aelio aelio_gate tests examples scripts    # clean
.venv/bin/aelio verify --workspace ./out/acceptance                       # 28/28, exit 0
.venv/bin/python tests/browser/walkthrough.py                             # U01-U19, 19/19
.venv/bin/python tests/browser/crawl.py http://127.0.0.1:8787 out/acceptance/screenshots
.venv/bin/python scripts/perf_scale.py                                    # 10k runs / 200k events
```

## Results

| Check | Result | Evidence |
| --- | --- | --- |
| Full test suite | 658 passed, 0 skipped, 2 third-party warnings (pm4py) | `out/acceptance/pytest-full.txt` |
| Lint | clean | `out/acceptance/ruff.txt` |
| `aelio verify` | 28/28 mandatory checks pass, exit 0 | `out/acceptance/report.json`, `report.md`, `verify-console.txt` |
| Browser walkthrough U01–U19 | 19/19, 0 page errors, 54 s, includes a server restart | `out/acceptance/walkthrough.json`, `screenshots/walkthrough/U*.png` |
| Screen crawl | every screen × desktop/1024/768/390 px × light/dark: no console errors, 5xx, error states or horizontal overflow | `out/acceptance/crawl-console.txt`, 140 screenshots in `out/acceptance/screenshots/` |
| Exploratory pass | every visible control on every screen clicked and its effect recorded (0 errors, 0 unexplained disabled controls); 17 edge cases (not-found routes, back/forward, search, live-update refresh, invalid ids, Escape, keyboard focus, phone drawer) pass; API fuzz of list/mutation/OTLP endpoints with malformed input: 0 server errors | `out/acceptance/explore.json`, `edgecases.json`, `tests/browser/explore.py`, `tests/browser/edgecases.py` |
| Browser pytest | `tests/browser/test_console_browser.py` ran (not skipped) | in the suite |
| Clean wheel | built wheel installed into a fresh venv in `/tmp`: doctor healthy, verify 28/28, serve with HTTP 200 on health/ready/app/static/API, port released after SIGINT, restart without reseeding | `out/acceptance/wheel-smoke.txt` |
| Performance | all plan targets met (below) | `out/acceptance/perf.json` |

### Performance (10,000 runs, 200,000 events, single local process)

| Measure | Result | Target |
| --- | --- | --- |
| Ingest | 200,000 events in 126 s (1,586 events/s); per-document acknowledgement p50 0.86 s, p95 3.3 s for 100-run documents | measured |
| Warm p95: overview, runs page, filtered runs, families, variants | all under 1 s (overview is the slowest, about 0.53 s) | < 1 s ✓ |
| Fresh run visible after POST | median 39 ms, max 259 ms (n=10) | < 3 s ✓ |
| 200-operation graph interactive in Chromium | worst of 3 warm loads 387 ms (199 nodes, 474 edges) | < 2 s ✓ |
| Restart | all runs present (10,011, including 11 from an aborted measurement run) | |

Overhead: observation is out of the agent's path. Exporters post asynchronously, and intake
backpressure is a bounded concurrency limit that returns a retryable status.

### Representative IDs (final walkthrough)

Run `demo:run_bbd144d9034a` (U02) · task with two runs `demo:task_c36c85fca098` (U04) ·
incomplete run `demo:run_eae932a6792d` (U09) · workflow `recommend_walk` v1 (U10) · experiment
`exp_3cdd3c877b5c4ff3` (U11) · controlled run `demo:run_464a7eb84de3`, 1 model call (U12) ·
imported run `imp80cf434b:ext-fixture-1` and MCP run `otlp:mcp-enforce-bf425a` (U18).

## Defects found and fixed during acceptance

- Workflow conditions: every boolean condition evaluated to unknown because the operator table
  was evaluated eagerly (`workflows.evaluate_condition`). This had stopped any workflow from
  routing.
- Crash between catalog commit and assembly: the committed run was never assembled after
  restart. Added `Assembler.reconcile()` on start-up (`tests/test_durability.py`).
- A run whose root span had no end time was reported complete. It is now `missing_end_marker`.
- Under the `full` retention profile, log bodies and span-event attributes were stored without
  secret scrubbing.
- The Connections screen referred to an `intake.require_token` setting that did not exist. It is
  now a real, audited setting with a Settings control.
- The demo benchmark was unreachable once any run existed. It is now always available in demo
  mode.
- Large runs: the full path text pushed the graph off-screen, and fit-to-view centred the graph
  off the left edge.
- Family moves: an operator move over an application label now reports "skipped" instead of
  silently not applying.
- Job toasts replayed on every page load (SSE now starts at the current cursor). Scratch worlds
  collided with intake directories. Backup directory names could collide.
- Settings, family moves and token reveals said "recorded in the audit log", but there was no
  audit view. Added one to Settings.
- Found by the exploratory pass:
  - Elements with the `hidden` attribute but a `display` style (the playground Cancel button)
    stayed visible. A global `[hidden]` rule now wins.
  - The API accepted workflow and policy ids containing spaces, slashes or punctuation, which
    break URLs. Ids are now validated (422).
  - Not-found detail pages logged a console error and offered a pointless Retry. They now link
    to the overview.
  - `serve --port 99999` claimed to be listening, and a busy port printed the banner and then
    failed. Ports are now range-checked, and the bind is checked before the workspace is touched.
  - `workspace migrate --from` with a missing path said "not recognised". It now says the path
    does not exist and points single OTLP files at Import.

## Checklist evidence

Legend: ✓ verified by a focused test or journey step · ◐ implemented and exercised by broader
journeys, without a dedicated assertion · ⚠ partly met (see Open items) · ○ optional, not run.
`V..` are `aelio verify` checks, `U..` walkthrough steps; test files are under `tests/`.

### M0 Baseline and contracts

| ID | | Evidence |
| --- | --- | --- |
| M0.01 | ✓ | Handoff, plan and checklist followed. User files preserved (`Aelio Findings — Documentation.md` untouched, `.env` and existing stores not read or reset). |
| M0.02 | ✓ | Starting commit, environment and baseline (589 passed) above; pins in `constraints.txt`. |
| M0.03 | ✓ | `workspace.json` kind `standard`/`acceptance`; `test_acceptance.py::test_verify_refuses_*`, `test_platform.py::test_workspace_refuses_to_adopt_a_non_empty_directory`; demo world lives inside the workspace. |
| M0.04 | ✓ | `docs/contracts.md` § Vocabulary, Lifecycles. |
| M0.05 | ✓ | `docs/contracts.md` (event v9, graph, families, workflow v1, activation, API, storage). |
| M0.06 | ✓ | `aelio/demo/fixtures/scenarios/{dev,holdout}.json`, `testdata/recommendations/`; V05, V15. |
| M0.07 | ✓ | `docs/contracts.md` § Intentional changes; legacy tests retained and passing. |

### M1 Durable observation and migration

| ID | | Evidence |
| --- | --- | --- |
| M1.01 | ✓ | `test_durability.py`: shuffled order, restart, retried batches give the same ids and variants. |
| M1.02 | ✓ | `canonical.COLUMNS`; V12; `test_durability.py::test_late_span_*`. |
| M1.03 | ✓ | `catalog.migrate`; `test_migrate.py::test_newer_catalog_schema_is_refused_with_a_diagnostic`. |
| M1.04 | ✓ | `test_durability.py::test_overlapping_batches_do_not_double_count`; V12. |
| M1.05 | ✓ | `test_durability.py::test_crash_at_any_intake_stage_*` at before_spool, after_spool, staged, after_rename, after_commit and before_ack: no loss, no duplicates, no orphan parts. |
| M1.06 | ✓ | V12 split traces; `test_late_span_revises_the_run_and_keeps_the_old_revision`. |
| M1.07 | ✓ | Reasons in `evgraph`/`assembly`; `test_missing_end_marker_is_incomplete_with_a_reason`; V12 invalid bodies; U09. |
| M1.08 | ✓ | `test_overload_is_bounded_visible_and_retryable` (retryable status with Retry-After, counted in stats); failed batches recorded, never raised into the agent. |
| M1.09 | ⚠ | OTLP JSON (V12) and protobuf (V13), logs, and metrics (accepted and counted, documented) on the platform path. Framework-specific conventions (for example OpenInference) are handled only by the legacy intake (`test_frameworks.py`), not by the platform normaliser. |
| M1.10 | ✓ | `canonical.redact_doc` before spooling; `test_full_retention_still_scrubs_secrets_*`; V23; `test_doctor_never_prints_secrets`. |
| M1.11 | ✓ | `content_availability` (`retained`/`redacted`/`never_captured`) plus `aelio.redacted.keys`; retention changes audited with "future capture only". |
| M1.12 | ✓ | `test_migrate.py::test_import_is_idempotent_backed_up_and_restorable` (Parquet, spheres, ledger with provenance). |
| M1.13 | ✓ | `test_migrate.py` dry run, backup, restore, repeat import, refusal of non-workspaces. |
| M1.14 | ✓ | Revisions per batch, `run_revisions`; old revision retrievable after a late span (`test_late_span_*`); snapshot ids in every response. |

### M2 Execution graphs and variants

| ID | | Evidence |
| --- | --- | --- |
| M2.01 | ◐ | `status`, `error_category`, `business_error`, actual `ts_end_ns` per attempt; fault scenarios in the benchmark (U06, U13). |
| M2.02 | ✓ | `test_extra_model_turn_splits_execution_but_not_tool_strategy`; V06. |
| M2.03 | ✓ | Same test; V06 (tool view merges model-turn strategies). |
| M2.04 | ✓ | Overlap classes `single/serial/concurrent/unknown`; `test_equal_start_times_are_not_reported_as_concurrent`; benchmark strategies serial vs concurrent (U07). |
| M2.05 | ◐ | Edge `type`/`provenance`/`reason` (`declared`, `observed`, `inferred`); legend in every graph view. |
| M2.06 | ✓ | `test_equal_start_times_*`; validator rejects undeclared parallel effects (V14). |
| M2.07 | ✓ | `test_ids_values_timestamps_and_model_do_not_change_the_variant`. |
| M2.08 | ✓ | `test_shuffled_spans_and_independent_processes_give_the_same_variant`; symmetric two-tool batches in the benchmark group stably (◐ for repeated labels). |
| M2.09 | ◐ | Retries are separate operations linked by `retry_of`; transient-fault scenarios show `search_catalog!` / `#2` variants. |
| M2.10 | ✓ | Hash-based `exv2_`/`tsv2_` ids; V10 stable pagination; links use ids. |
| M2.11 | ◐ | Completeness is part of the variant key; incomplete benchmark runs form separate variants (U09); revisions kept. |
| M2.12 | ◐ | Family map edges carry occurrence and run counts plus sample runs (`analytics` map). |
| M2.13 | ✓ | `legacy_fingerprint` on every run; legacy CLI and its tests pass. |

### M3 Families, outcomes, metrics

| ID | | Evidence |
| --- | --- | --- |
| M3.01 | ✓ | V22 family create/edit versioned. |
| M3.02 | ✓ | Priority `app_label > operator > rule > semantic`; V22; `test_operator_cannot_override_an_application_label`. |
| M3.03 | ◐ | One primary family per task; V09 reconciles totals. |
| M3.04 | ✓ | Entry facts drive assignment and eligibility; `test_condition_is_three_valued`; U13. |
| M3.05 | ✓ | V04, U04, U05, `test_clarification_continues_the_same_task`. |
| M3.06 | ◐ | `redacted` profile keeps structure; manual/metadata grouping and id search work without content. |
| M3.07 | ⚠ | Semantic search is not implemented. No page view can start paid indexing (nothing indexes), but retained-content semantic search does not exist. |
| M3.08 | ✓ | Run completion separate from versioned evaluations; V03, V21. |
| M3.09 | ✓ | V04 (waiting), V07 (cheap path fails), honest no-match in fixtures, unknown when unevaluated. |
| M3.10 | ✓ | V21 human review needs per-criterion reasons and supersedes with history. |
| M3.11 | ✓ | U04 task totals over both runs; V15 includes routing and fallback in totals. |
| M3.12 | ✓ | V11 association warnings; variant outcomes labelled "associated". |
| M3.13 | ◐ | Cached tokens column; unpriced/missing usage shown as Unknown, not zero (big-graph screenshot); blocked calls `executed=false`. |
| M3.14 | ✓ | V08 rates withheld below 30, p95 below 20. |
| M3.15 | ◐ | Only raw observations are reported; no population extrapolation is offered. |
| M3.16 | ✓ | V09 overview/family reconciliation; exports from the same snapshot (V23). |

### M4 Application and first slice

| ID | | Evidence |
| --- | --- | --- |
| M4.01 | ✓ | `aelio.app.create_app`; imports are side-effect free; V01. |
| M4.02 | ✓ | V02 envelope, V10 pagination, snapshot ids; OpenAPI at `/api/v1/openapi.json`. |
| M4.03 | ✓ | V02, V22 revision conflicts; idempotency keys on creates; jobs persisted (V05). |
| M4.04 | ✓ | `test_mutations_need_csrf_and_same_origin`; CSP and security headers (`test_health_config_and_security_headers`); formula guard (V23); 8 MiB limit (V12); parameterised filters. |
| M4.05 | ◐ | V27 SSE hello and run updates; cursor expiry sends `reset`; poll fallback; live refresh keeps the route. |
| M4.06 | ✓ | Direct loads of every route (crawl); deep links in the walkthrough; back/forward restores screens (`tests/browser/edgecases.py`, `out/acceptance/edgecases.json`). |
| M4.07 | ✓ | Overview metrics, coverage, families, control and data-quality states (U01, U06). |
| M4.08 | ✓ | V10; filters, sort, search, redacted export (V23). |
| M4.09 | ✓ | U03 graph, inspector and result/criteria; gate decisions on runs (U14). |
| M4.10 | ✓ | U04/U05 task and session screens. |
| M4.11 | ✓ | U02–U05, U12–U15 run through the real runtime, tools, telemetry and storage. |
| M4.12 | ✓ | V26 connection test; U18 import; capability diagnostics. |
| M4.13 | ✓ | V28, U16 (119 runs before and after, activation active, no reseed). |

### M5 Exploration and frontend

| ID | | Evidence |
| --- | --- | --- |
| M5.01 | ✓ | V22; families screens in the crawl. |
| M5.02 | ◐ | Family detail with variants, map and examples (U07, crawl). |
| M5.03 | ✓ | U08 variant detail with member runs and stable link. |
| M5.04 | ✓ | U07, V11; compare supports 2–4 and starting an experiment. |
| M5.05 | ✓ | Pan/zoom/fit/reset/fullscreen/find/SVG/JSON; Enter/Space selects nodes; inspector (U03, `graph-200-ops.png`). |
| M5.06 | ⚠ | 200-op graph renders and is interactive in 0.39 s, with table fallback and SVG/JSON export. Larger graphs are not collapsed or disclosed (`truncated` is always false). |
| M5.07 | ✓ | Crawl asserts no error states on ready routes; empty states and unknowns verified (U01, U09). |
| M5.08 | ✓ | Walkthrough drives every primary control; disabled buttons carry reasons (Run sandbox evaluation, Activate). |
| M5.09 | ✓ | `theme.js` runs before first paint; 140 light/dark screenshots. |
| M5.10 | ✓ | Crawl at 1440/1024/768/390 px with no overflow; U19. |
| M5.11 | ◐ | Labels, dialog focus return (`dom.dialog`), `prefers-reduced-motion`, keyboard nodes, `role=status/alert` toasts; no screen-reader audit. |
| M5.12 | ◐ | Filters and selection in URLs; variant links use stable ids. |

### M6 Evaluation and experiments

| ID | | Evidence |
| --- | --- | --- |
| M6.01 | ✓ | Separate dev/holdout templates; isolated per-case worlds (`scratch/`); V15. |
| M6.02 | ✓ | Job states persisted; budget shown and enforced; V05. |
| M6.03 | ◐ | Jobs found running at start become `interrupted`; activation review requires a completed experiment. |
| M6.04 | ✓ | U11 report: arms, versions, criteria, paired differences, costs (`U11.png`). |
| M6.05 | ✓ | U11; report export (Markdown/JSON) buttons. |
| M6.06 | ✓ | V15: cheap arm fails the gate; workflow passes with 23 vs 50 model calls. |
| M6.07 | ✓ | U11 totals include failed scenarios and fallbacks; per-task totals stated. |
| M6.08 | ✓ | Fixture banner on reports and experiment screens. |
| M6.09 | ✓ | U14 preview disclaimer: "not a measured false-positive rate". |
| M6.10 | ○ | Not run. Experiments are fixture-only by design; live-provider performance is unverified. |

### M7 Workflows, policies, control

| ID | | Evidence |
| --- | --- | --- |
| M7.01 | ✓ | Node types, bindings, branches, retries, limits, validate, fallback (`workflows.py`); V14. |
| M7.02 | ✓ | V14 invalid definitions report node errors. |
| M7.03 | ✓ | "Draft workflow from variant" (`draft_from_variant`) records the source variant and unresolved requirements; drafts never activate themselves. |
| M7.04 | ✓ | The template runs through the same runner (V16, U12). |
| M7.05 | ✓ | Three-valued eligibility; routing span recorded (`routing:route` node). |
| M7.06 | ✓ | U12: 1 model call vs 3 for the agent; workflow dispatches its own tool steps. |
| M7.07 | ✓ | Single `Dispatcher` for both paths; V19 blocked function not executed. |
| M7.08 | ✓ | Predicate scoped to task and resource (V19, U14). |
| M7.09 | ◐ | Observe records `would_block` and forwards (MCP observe in `test_examples.py`); shadow mode does not execute business tools twice. |
| M7.10 | ✓ | V17, U13: reason, carried results, full cost. |
| M7.11 | ⚠ | Unfinished runs and checkpoints become `interrupted` after restart (never shown as completed, U15). Read-only checkpoints do not resume automatically. |
| M7.12 | ✓ | V20, U15, `test_refund_is_never_issued_twice_for_an_order`. |
| M7.13 | ✓ | U10–U12, U16, U17; audit entries (V18, Settings → Audit log). |
| M7.14 | ✓ | Activation review requires a qualifying experiment for the exact version; scope `fixture_only`. |
| M7.15 | ✓ | Stable hash allocation; version pinned per run; V18 rollback. |
| M7.16 | ✓ | U14 observe, preview, enforce; `eventually` rules detection-only. |
| M7.17 | ✓ | `test_mcp_gate_enforce_and_observe_land_on_their_runs`; U18 block on the run graph. |
| M7.18 | ✓ | `test_runtime_integration_routes_through_execute_or_fallback`; docs separate orchestration from OTLP. |

### M8 Release

| ID | | Evidence |
| --- | --- | --- |
| M8.01 | ✓ | V24; `test_intake_token_requirement_is_a_real_setting`; reindex job runs. |
| M8.02 | ✓ | `serve`, `demo seed/benchmark`, `workspace migrate/restore`, `doctor`, `verify` exercised in the wheel smoke test and tests. |
| M8.03 | ✓ | `out/acceptance/wheel-smoke.txt`. |
| M8.04 | ✓ | Fixture mode makes no provider calls (`paid_requests` 0); optional provider gated by flag and env with contract tests (`test_providers.py`, 10 tests against a local fake server). |
| M8.05 | ✓ | Legacy CLI and `aelio-gate` tests pass; `start.sh --legacy`. |
| M8.06 | ✓ | SIGINT releases the port; jobs recorded as interrupted; immediate restart (wheel smoke test, U16). |
| M8.07 | ✓ | `/healthz`, `/readyz`, diagnostics, doctor; `test_doctor_never_prints_secrets`. |
| M8.08 | ✓ | `docs/operations.md`, `docs/contracts.md`, README quickstart. |
| M8.09 | ✓ | Results table above; no skips. |
| M8.10 | ✓ | Performance table above. |
| M8.11 | ✓ | 140 crawl screenshots, 19 walkthrough screenshots, `graph-200-ops.png`; inspected for overlap and clipping. |
| M8.12 | ✓ | `aelio verify` writes JSON and Markdown and exits 1 on a mandatory failure, 2 on refusal; it runs the journey and never reads checklist state. |
| M8.13 | ✓ | This report. |
| M8.14 | ✓ | The walkthrough is done through the UI only (no hidden endpoints, no code edits); clean install verified separately with the wheel. |

### Manual walkthrough U01–U20

U01–U19 pass in `tests/browser/walkthrough.py` (Chromium, real clicks). Each step's checks and
screenshot are in `out/acceptance/walkthrough.json` and `out/acceptance/screenshots/walkthrough/`.
U20 is `aelio verify` (28/28). Two walkthrough limits:

- U18 runs the MCP example from a script, the way a developer would. The resulting run and its
  gate decision are then inspected in the UI.
- U19 checks the major routes at 390 px in dark mode through the drawer. All routes in both
  themes and at all widths are covered by the crawl.

## Open items

These mandatory items are not fully met, so acceptance is incomplete:

1. **M1.09** Framework-specific span conventions (for example OpenInference) are normalised
   only by the legacy intake. The platform path accepts OTel GenAI conventions plus `aelio.*`
   attributes.
2. **M3.07** Retained-content semantic search is not implemented. Grouping uses application
   labels, operator assignment and rules.
3. **M5.06** Graphs larger than about 200 operations are rendered in full rather than collapsed
   with disclosure. 200 operations are measured as usable.
4. **M7.11** After a restart, unfinished workflow checkpoints are marked `interrupted`. They do
   not resume.

Observed but not reproduced: once, a walkthrough run executed in parallel with the screen crawl
stalled at U11 for about 50 minutes. The helper had no request timeout, so it now has one. Two
later parallel runs and every serial run passed. The cause is unknown.

## Fixture versus real-provider behaviour

Everything above was verified with the deterministic fixture model and the synthetic shop world.
Token counts, costs and latencies in the demo are fixture values, labelled as such in the UI and
reports. They show the mechanics, not real-provider savings. The optional OpenAI-compatible
adapter (`aelio serve --provider openai-compatible`, see `docs/operations.md`) is covered only by
contract tests against a local fake server. **No paid provider was called, and real-provider
quality, cost and latency are unverified.** External agents were verified with the bundled OTLP
fixture and the fake MCP server, not with a production agent.

## Completion declaration

```text
Implementation commit:       uncommitted changes on top of 920fda5
Supported Python and OS:     Python 3.10+ (tested 3.10.12), Linux (tested); macOS expected, untested
Install command:             python3 -m venv .venv && .venv/bin/python -m pip install -e '.[web]' -c constraints.txt
Start command:               .venv/bin/aelio serve --workspace ./out/workspace --demo   (or ./start.sh)
Console URL:                 http://127.0.0.1:8787/app
Acceptance report:           out/acceptance/report.md (aelio verify), out/acceptance/walkthrough.json
Test result counts:          658 passed, 0 skipped, 0 failed; ruff clean
Browser and wheel verification: walkthrough 19/19; crawl clean (4 widths x 2 themes); wheel smoke passed outside the checkout
Performance measurement:     10k runs / 200k events; all targets met (out/acceptance/perf.json)
Mandatory checks passed:     112 of 116 mandatory items fully or indirectly evidenced (see tables)
Mandatory checks blocked or failed: M1.09, M3.07, M5.06, M7.11 partly met
Optional live-provider verification: not run; real-provider behaviour unverified
Known limitations:           see Open items and Fixture versus real-provider behaviour
```

Result: **implementation incomplete** (4 mandatory items partly met).
