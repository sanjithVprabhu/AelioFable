# Aelio final completion report

Entry point: [final-completion-handoff.md](final-completion-handoff.md). Previous history, unchanged:
[RUN2-INDEPENDENT-REVIEW.md](RUN2-INDEPENDENT-REVIEW.md), [REPAIR-REPORT.md](REPAIR-REPORT.md),
[release-evidence-map.json](release-evidence-map.json).

```text
Status: implementation/acceptance incomplete
Baseline source and environment: branch platform-completion, baseline commit 7a66880
  (920fda5 + Run 2 work, committed 2026-10-03 so it can no longer be lost);
  /tmp/aelio-accept/bin/python, Python 3.10.12, PYTHONNOUSERSITE=1
Current stage / next concrete file and test: see "Progress" below
IV01–IV05 status: see table below
FC checklist status: see checklist below
Original and repair gaps remaining, with IDs: the 96 rows in handoff Appendix A remain open
  except where the ledger below closes them
Historical incident disposition: decided by the user — see FC19
New schema/contract versions and migration effects: catalog schema 10;
  recommendation_correctness_v1@3
Failing-before / passing-after evidence: out/final-acceptance/completion-001/evidence/
Full suite / lint / browser / wheel / migration / restart / performance: see Validation
Source and requirements/evidence-map manifests: not yet regenerated for final sources
Optional live-provider verification (M6.10): unverified, not run (no paid calls)
Tested install/start command and console URL: not yet re-proven on final sources
```

## IV findings

| ID | Status | Fix | Maintained regressions | Failing-before |
| --- | --- | --- | --- | --- |
| IV01 | fixed | `outcomes.constraint_mismatches`, critical criterion `constraints_match_request`; evaluator `@3`, so `@2` evidence is stale for promotion (`evidence_contracts`) | `tests/test_visible_answer_evaluation.py` (12 new: header corruption ×7, review fixture, no-match, clarification, custom-workflow stored evaluation, stale-evaluator promotion) | `failing-before/iv01.txt`: 12 failed on baseline |
| IV03 | fixed | `operations.REOPENABLE` (`not_dispatched`, `rolled_back`) replaces the HTTP ≥500 rule; playground records `reserved.dispatched_ns` and `reserved.outcome`; failures after dispatch end `uncertain`; `Services._recover_message` publishes the recorded outcome or the terminal run record under `reclaim_for_publication`; startup recovery uses the same evidence | `tests/test_atomic_operations.py` (6 new) | `failing-before/iv03.txt`: 5 failed (the 6th asserts a safe pre-dispatch retry still works) |
| IV04 | fixed | `PolicyGate.reserve_attempt`: one `tool_attempt_slots` row per attempt, inserted in the counting write transaction only if every enforcing cap has room; retries need their own slot; release only when never dispatched; `decide` counts dispatched attempts only | `tests/test_policy_capacity.py` (11 IV04 tests) | `failing-before/iv04-iv05.txt` |
| IV05 | fixed | `node_authority` per node attempt (`Executions.grant/revoke/revoke_stale`); revoked on branch abandonment, fallback, sealing, run finish and restart; checked in the publishing transaction in `Dispatcher._set`, so late results are kept but revoked (`late: …`) | `tests/test_policy_capacity.py` (5 IV05 tests, real protected dispatch with zero calls) | `failing-before/iv04-iv05.txt` |
| IV02 | open | — | — | probe still fails |

Note on failing-before for IV04/IV05: the two behavioural reproductions (parallel cap, late
authorising fact) fail on baseline behaviour. Some other new tests fail on baseline because the
v10 tables do not exist there; those are new-contract tests, not reproductions.

## FC19 — historical workspace incident

Evidence (read-only, `sqlite3 ... mode=ro`, original not opened through the application):
`out/workspace/catalog.sqlite` is at schema 9; 112 runs (108 fixture runs from the demo, 4
non-fixture runs from two local sources), 108 tasks, 1 workflow, 3 policies, 3 families, 0
experiments, 0 activations. `out/workspace/backups/` exists from later backup-on-open runs.

Disposition (user decision, 2026-10-03): the workspace held demo/development data only; no user
data was lost. R0.01/R0.06 are closed by that decision, not by a retroactive preservation
claim: the unbacked 3→9 upgrade did happen and remains recorded here and in REPAIR-REPORT.md.
No restore or downgrade was performed.

## Progress

- Step 0: work committed on branch `platform-completion` (`7a66880`).
- C1 (IV01) `9e9df66`, C2 (IV03) `14aff68`, C3 (IV04/IV05) — see git log.
- `scripts/migration_drill.py` no longer hardcodes schema 9 (uses `CATALOG_SCHEMA_VERSION`).
