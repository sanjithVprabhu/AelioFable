# Aelio Run 2 — implementation agent handoff

**Next execution entry point (2026-10-03): [final-completion-handoff.md](final-completion-handoff.md).** Run 2 has since been implemented and independently reviewed. Use the new handoff to fix the five remaining reproduced defects and close the acceptance gaps; retain this document as the earlier assignment and context.

This is the entry point for the agent implementing the repairs. The user wants a finished, testable application, not another proposal. The current assignment is to close the audit and complete the previously authorized end-to-end product without discarding the existing implementation.

**Use the lowercase `repair-plan.md`.** The uppercase `REPAIR-PLAN.md` is a preserved alternative draft with conflicting instructions and is superseded. Do not combine its stage numbers or completion policy with this handoff. All mandatory completion work remains in Run 2.

## Read and execute

1. Read applicable repository instructions and inspect tracked **and untracked** work. Preserve user changes and data.
2. Read [IMPLEMENTATION-AUDIT.md](IMPLEMENTATION-AUDIT.md), [repair-plan.md](repair-plan.md) and [repair-checklist.md](repair-checklist.md) in full.
3. Read the original [end-to-end-build-plan.md](end-to-end-build-plan.md), [execution-checklist.md](execution-checklist.md), [agent-handoff.md](agent-handoff.md), implementation report and contracts. Earlier root [spec](../aelio-spec.md) and [build plan](../aelio-build-plan.md) explain legacy context; the later user-authorized end-to-end/repair scope controls superseded requirements.
4. Fill the baseline and inventory in the existing [REPAIR-REPORT.md](REPAIR-REPORT.md) scaffold, reproduce counterexamples as failing maintained tests, then implement stages R0–R9 in dependency order. The checklist is an execution/evidence ledger, not a source for generating passing verifier results.
5. Continue through migration/restore, actual restart, browser interactions, clean packaging and all original/repair acceptance journeys. Deliver exact user startup/testing instructions.

The documents describe proposed work. Do not assume a named new table/module/endpoint/test already exists. Locate current code by symbol rather than relying on audit line numbers after edits. Resolve ordinary implementation choices yourself within the contracts. Do not reduce scope, substitute stubs, remove failing assertions, or call an unavailable mandatory test a pass.

## What is already known

The audit was made on 2026-10-02 against commit `920fda5` with substantial uncommitted implementation: seven modified tracked files and many untracked modules/assets/tests. The independently run full suite passed **659 tests, two warnings**, including the collected browser test, yet targeted probes exposed the listed defects. Test count alone therefore cannot close this task. Re-inspect the current tree; it may have changed since the audit.

Historical reproductions/logs are under ignored `out/audit-2026-10-02/`. They print counterexamples and may exit zero when defects exist. Convert their cases into assertions in maintained tests. If the directory is unavailable, the audit and repair plan fully specify the required counterexamples. Existing user material includes `Aelio Findings — Documentation.md`; do not remove or reset it. Never test migration/restore/reset on a normal user workspace.

This handoff package was prepared without changing application code. The original audit and implementation report remain historical records. Maintain a new repair report, and link it as the current status when implementation starts; do not erase previous findings.

## Non-negotiable implementation choices

- Distinguish exact execution identity from intentionally abstract tool strategies. Preserve serial order; resolve refinement collisions exactly or explicitly return unresolved. Version/rebuild derived identities with split aliases.
- Ground the demo's displayed factual prose through a validated deterministic renderer. Bind evaluation to actual delivered output; unchecked external prose stays partial/unknown.
- Reserve idempotent operations before dispatch. Persist operation/receipt states and stable IDs; distinguish safe recovery from uncertain external effects.
- Resume pinned workflow executions from revisioned durable state with actual allowed outputs/receipts. Same-process clarification and restart must both work.
- Enforce retry zero, shared call budgets, deadlines, bounded joins/fallback and real cancellation capabilities. Timing out a waiting thread does not undo an external effect.
- Share successful task/resource-scoped prerequisite semantics across MCP and platform. Observe mode preserves the entire upstream inventory and calls.
- Materialize immutable, scoped comparison snapshots. Cursor/detail/metrics/evaluation versions must agree; stale promotion evidence cannot remain current automatically.
- Finish unified framework adapters, explicit retained-content search, >200-operation graph handling, all workflow node forms and Compare→experiment navigation.
- Test populated UI behavior and persisted actions. Keep the no-key fixture release usable; report optional paid/live validation separately.

## Working discipline

Start with this concrete first slice: capture the source/environment manifest, inspect the existing audit scripts, add maintained assertions for the two F01 collisions and F07 typed filters, and record their failing output. Inventory every reader/writer of execution identity before changing its version. Then implement R1 with compatibility and migration checks. Continue through R2–R9; do not stop after the easy filter fix or after adding a regression file. Section 15 of the plan lists the durable fixture and test modules to create.

Capture the remaining confirmed F02–F09 counterexamples in R0 too. F10/F11 and missing features need browser/integration tests of their promised behavior; a grep of source or an expected failure from a missing import is not a meaningful behavioral reproduction. Tests for new APIs can be added alongside their first vertical slice, with their status left pending until exercised.

Do not require a clean Git tree or blanket-commit the first implementation before starting. The source manifest must include relevant untracked application files and exclude secrets/workspaces. Preserve the original audit/report; put current progress in the Run 2 report. If interrupted, fill its “Next action” entry with the exact next code/test target and known failures so another agent can resume without repeating the review.

Preserve Python/FastAPI/current storage and ES-module frontend. Reuse existing adapters, embedding interfaces, registry, rendering and test infrastructure where sound. A general architecture rewrite is not the assignment.

For each substantive repair: implement the failing regression first, make it pass, run affected compatibility tests, record evidence, then integrate its actual API/UI path. Use deterministic barriers/clocks and subprocess failure injection where appropriate. Avoid expanding testing merely to inflate counts. Run the final complete suite once final integrated sources are ready, with reruns only for changed code or unresolved failures.

Update `docs/contracts.md` and `docs/operations.md` for the implemented contracts. Use numbered migrations, explicit backups, derived-index staging and honest legacy checkpoint/evidence handling. Keep new executable acceptance fixtures/tests in normal source control locations even when generated logs/screenshots stay under ignored `out/repair-acceptance/`.

No additional user permission is needed for ordinary local fixes, docs, tests and disposable fixture actions within this task. External publication, unconfigured paid calls and real customer mutations are not part of acceptance. If a required external fact or environment capability is unavailable, finish independent work, report the exact blocked ID and keep completion status honest.

## Acceptance and final response

All original mandatory checklist items and all repair checklist items must have current passing evidence. Complete U01–U20 and RU01–RU11. `aelio verify` must fail for missing/skipped/failed mandatory checks and must not claim full acceptance when restart was omitted. Install a wheel in a clean environment outside the source checkout, exercise the real browser, inspect screenshots and prove migration/restart/restore behavior.

The final response must state what changed, test results, material remaining limits and exact commands for the user. Link the repair report and completed checklists. Include the local console URL and a short sequence for observe→compare→edit→evaluate→activate→resume→rollback. Optional real-provider results must not be implied by deterministic fixtures or mocked embedding tests.

## Paste this to the implementing agent

```text
Implement the Aelio repairs and complete the existing product using
docs/repair-agent-handoff.md, docs/repair-plan.md and
docs/repair-checklist.md. Read them fully along with
docs/IMPLEMENTATION-AUDIT.md and the original end-to-end plan/checklist.

Inspect and preserve all current tracked/untracked work. Execute R0–R9:
turn the audit counterexamples into failing regression tests, implement
the shared contracts and migrations, finish the missing backend/UI work,
and continue through browser, restart, migration/restore, clean-wheel
and full acceptance validation. This is implementation, not another plan.

Use the lowercase repair-plan.md, including sections 14–17 for shared
interfaces, fixtures, test commands and completion accounting. The uppercase
REPAIR-PLAN.md is superseded. Initialize the REPAIR-REPORT.md scaffold with
the actual baseline and keep it and both checklists current with named evidence.
Do not mark any mandatory item complete from indirect evidence or skips.
Do not stop at demo exploration. Finish every mandatory check, then give
me exact startup/testing commands and the final report. Preserve honest
unknown/uncertain states and report optional live-provider tests separately.
```
