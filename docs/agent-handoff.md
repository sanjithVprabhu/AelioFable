# Aelio implementation agent handoff

> This is the preserved Run 1 handoff. For the current repair and completion assignment, start with [repair-agent-handoff.md](repair-agent-handoff.md) and the lowercase [repair-plan.md](repair-plan.md). The original product requirements below remain background; the Run 2 handoff governs execution and acceptance after the audit.

The user wants a complete working system for understanding and controlling an agent's execution paths. Implement the product described in [end-to-end-build-plan.md](end-to-end-build-plan.md), and verify it using [execution-checklist.md](execution-checklist.md). This is an execution assignment, not a request to produce another proposal.

## Read first

1. Read applicable repository instructions and inspect `git status` before editing.
2. Read the main plan fully, then the checklist. The main plan specifies architecture, data semantics, backend APIs, every screen, runtime behavior, migration and delivery requirements.
3. Inspect the current implementations named in the plan. Reuse sound code; do not assume documentation proves a feature works.
4. Execute milestones M0 through M8 in order, completing a usable vertical slice at each step. Keep the checklist and evidence report current.

The user has asked for decisive implementation instructions. Resolve routine engineering choices yourself within the plan. Ask only when a missing external fact, credential, or consequential scope decision truly prevents progress. Continue independent work while a dependency is unavailable. Do not turn the plan's operator activation UI into repeated permission requests during implementation. Do not deploy externally, spend on unconfigured paid APIs, or change real business state merely to demonstrate the product.

## Objective and fixed decisions

Deliver one installable local Aelio app with a no-key deterministic shop agent. The user must be able to observe tasks/runs, inspect real execution evidence, group query families and starting conditions, compare stable variants, evaluate quality/cost tradeoffs, create and validate a conditional workflow, activate it for eligible demo tasks, inspect fallback, and roll back. Include basic external OTLP observation and a working MCP gate example.

Retain Python, Parquet and DuckDB. Add SQLite transactional metadata and a unified FastAPI host. Serve a single HTML/CSS/ES-module application using the existing visual language. Reuse graph/layout and existing analytics where correct. Preserve legacy CLI/report interfaces through compatibility adapters. The detailed model-turn execution view is the default; the older tool-only abstraction remains a separate view.

Implement all specified screens: Overview, Families and family detail, Variant detail, Compare, Runs and run detail, Task and Session detail, Experiments, Workflows, Policies, Playground, Connections, and Settings. No screen may be a static mock or contain controls that pretend to work.

Build a real workflow interpreter and orchestration hook. A tool gate alone cannot remove LLM planning calls. Use explicit workflow eligibility, typed bindings, evaluation, durable checkpoints, scoped policies, bounded fallback, and audit history. Do not automatically treat a mined path as an executable recipe.

## Baseline established during planning

Repository inspected at commit `920fda5` on 2026-10-01. Existing package version is `0.1.0`. The local interpreter used was Python 3.10.12.

The existing test suite was run with:

```bash
.venv/bin/python -m pytest -o addopts='' -q --tb=short
```

Result with local sockets available: **589 passed, 2 warnings in 46.74 seconds**. Warnings concerned an optional pm4py acceleration package and ISO8601 parsing support on Python below 3.11. This is the existing baseline, not acceptance of the new specification. The installed environment included packages under the user's local site-packages; a clean wheel installation still needs verification.

The first sandboxed run could not create local sockets and produced PermissionError failures in HTTP/intake fixtures. A rerun with local sockets enabled passed all tests. If the same restriction recurs, distinguish environment limitations from regressions; do not disable the tests. The temporary planning log was `/tmp/aelio-handoff-baseline-tests.log` and may not persist in another environment.

Only the handoff documents were intentionally added during planning. No application feature was implemented. `Aelio Findings — Documentation.md` was already untracked user material before this work; preserve it. Existing `.env`, demo database, telemetry spools, Parquet parts, generated reports, and user data must not be read for secrets, overwritten, or reset as part of setup.

## Changes that must not be missed

- Stable IDs must replace popularity ranks in URLs and persisted references.
- Task success must be evaluated separately from “the agent replied” or “a terminal tool ran”.
- Sessions, tasks, runs and model turns need consistent, distinct identities.
- Preserve actual graph timestamps, failures, batches and model turns; mark dependency evidence and uncertainty.
- Do not infer safe concurrency from missing edges, equal values, adjacent tools or overlapping timestamps.
- Duplicate, split, late and interrupted ingestion must reconcile durably.
- A successful prerequisite requires actual successful execution and the required business predicate, scoped to the task and resource.
- Historical preview, deterministic experiment, and real-provider improvement are different claims.
- Workflow fallback costs and failures count in treatment results.
- Fixture mode must exercise the same core runtime/API/storage path as the product and visibly label simulated usage.
- Package frontend/fixtures/migrations so a wheel works outside the source checkout.

## Working and verification instructions

Create `docs/IMPLEMENTATION-REPORT.md` early. For each checklist ID record implementation files, verification and evidence. Keep generated logs, screenshots and machine reports under `out/acceptance/`; reference them with reproduction commands rather than committing large incidental datasets.

Run targeted tests after each substantive behavior change. Run the full relevant suite at integration milestones and the complete release checks at the end. Add actual browser tests using Playwright Python; inspect screenshots and exercise keyboard/mobile layouts. Do not use source-text assertions as substitutes for visible UI behavior. Update tests intentionally when a former semantic assumption is superseded, while retaining legacy compatibility coverage.

Choose and record tested dependency pins. Do not install upgrades blindly to make failures disappear. Validate the app in an isolated environment because the planning baseline used the existing developer environment. Verify local HTTP, OTLP, Parquet and SQLite integration, the runtime/gate boundary, browser interaction, restart, migration, and wheel package assets.

The target commands in the plan are part of the deliverable. Build and test them. `aelio verify` must run the deterministic acceptance journey and emit a report with a failure exit code for unmet mandatory criteria. It is not allowed to generate an all-green report from the checklist's checkbox state.

After all mandatory checks pass, provide the user exact install/start commands, console URL, a short testing walkthrough, the implementation/acceptance report links, and the honest scope of optional real-provider verification. If something required is blocked, name the exact remaining check and reason; do not call the system complete.

## Suggested instruction for the next agent

The user can paste the following with this repository open:

```text
Implement Aelio end to end using docs/agent-handoff.md,
docs/end-to-end-build-plan.md and docs/execution-checklist.md.
Read them fully, inspect the existing code, and execute M0 through M8.
Reuse the current system where correct, build the unified frontend and
all backend/runtime behavior, and continue through tests, packaging,
restart/migration checks and the manual acceptance journey.
Keep docs/IMPLEMENTATION-REPORT.md and the checklist updated with evidence.
Do not stop at a prototype or another plan. Mark complete only when every
mandatory acceptance check passes, and give me exact commands to run it.
```
