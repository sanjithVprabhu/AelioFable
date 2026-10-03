# Run 2 independent verification — 2026-10-03

**Verdict: do not sign off yet.** Run 2 contains substantial repairs, but five new behavioral counterexamples fail against the current implementation. The existing release evidence also reports 96 mandatory coverage gaps. Passing the original regressions does not establish the broader repaired contracts.

Reviewed source digest: `23236b4b0fef35bea98d95fce37586395b185b096a9894dcd43f301df3b871eb`, 230 source files, HEAD `920fda5` plus uncommitted implementation. Application code, user workspaces and the existing evidence map were not changed in this review. New probes use disposable synthetic workspaces and make no paid provider calls.

## What was verified

| Check | Result |
| --- | --- |
| Recompute source manifest and resolve existing release evidence | Digest matches the reported final Run 2 source; no stale/missing artifact input problems |
| Existing release aggregation | `incomplete`: 165 passed, 96 partial, one optional unverified; 261 mandatory IDs plus optional M6.10 |
| Original audit finding evidence | F01–F11 resolve to passing mapped regressions/journeys; these are specific counterexamples, not proof of every related contract |
| Fresh full suite and lint | **910 passed, 0 failed, 0 skipped**, two third-party warnings, 458.57 seconds; lint exit 0 |
| Independent boundary regressions | **5 failed** in approximately 1.5 seconds, asserting required behavior rather than printing observations |
| Visual inspection | Existing populated frozen comparison and workflow form screenshots inspected; they show implemented controls/data, not proof of every interaction |
| Clean wheel, performance, migration/restore, standalone walkthrough | Existing source-matched artifacts checked; these expensive scripts were not independently rerun in this review |

The 96 partial IDs are **not 96 newly demonstrated product defects**. They include missing assertions, implementation limitations and a requirement-wording mismatch. The five findings below are separately reproduced behavior failures.

## IV01 — P1: rendered answer can still contain false verified claims

Locations: [outcomes.py](../aelio/outcomes.py), `render` lines 66–75 and `evaluate` lines 174–254.

The renderer incorporates `constraints_used.category`, `constraints_used.budget` and `constraints_used.features` into the visible assertion that products match. Evaluation checks product facts against the separate request and the `claims` array, but does not validate this rendered header's assertions.

The independent fixture starts with a valid wireless-headphones recommendation under $150, then changes only `constraints_used` to budget 1 and feature `free lifetime warranty` before using the actual canonical renderer. The delivered answer begins:

```text
Here are headphones with free lifetime warranty under $1 that match:
• Breeze Open-Ear — $79.00 — in stock
```

Evaluation still returns `pass` with verified visible coverage and zero critical failures. This is a different path from Run 1's direct replacement of `answer_text`, which is now detected. The canonical renderer's input contract remains incomplete. The fixture demonstrates evaluator behavior; it does not establish that the default provider currently generates this corrupt field itself.

Required repair: derive header constraints from validated request/evidence, validate their relationship to the selected products, and include every displayed factual field in evaluation. A matching renderer hash proves text consistency, not factual correctness. Test altered budget, invented feature, wrong category and false no-match headers through the evaluator and imported/custom-workflow output path.

Reopen R2.01–R2.03, R2.05, M3.09 and related promotion evidence. Regression: `test_renderer_header_cannot_introduce_unverified_claims`.

## IV02 — P1: side-effecting tools ignore their execution timeout

Locations: [tools.py](../aelio/tools.py), `Registry.add`; [control.py](../aelio/control.py), `invoke` lines 62–72.

Registration silently changes a side-effecting tool's default isolation from `thread` to `inline`. The inline adapter directly calls the function and never applies the supplied timeout. A tool configured for 20 ms slept for 150 ms, committed its synthetic effect and returned success after approximately 160 ms. No timeout or uncertain outcome was reported.

The public capability does disclose `hard_timeout=false`, but the tool/node timeout and shared workflow deadline still cannot bound this path. A forever-blocked function would not return to the between-node budget checks. This is not a demand to pretend that killing a wait undoes an external write.

Required repair: enforce supported deadline/cancellation behavior at the actual effect adapter; bound local database waits and remote requests. Reject unsupported bounded-workflow configurations explicitly instead of accepting a limit that is ignored. Preserve honest late/uncertain outcomes and reconciliation. Also bound resource-lock acquisition and shutdown; those adjacent paths were inspected but not independently demonstrated here.

Reopen R4.11–R4.13, M7.01 and M7.10. Regression: `test_side_effect_timeout_is_not_silently_ignored`.

## IV03 — P1: an error after execution permits duplicate same-key execution

Locations: [operations.py](../aelio/operations.py), `Operations.reserve` lines 89–97; [services.py](../aelio/services.py), `_run_task.go` and `send_message`.

`reserve` automatically reopens any failed operation whose HTTP status is at least 500. It does not require proof that work was undispatched or replay-safe. The playground worker records an unhandled post-execution exception as such a failure.

The fixture calls the real runtime to completion, injects an exception before the caller records success, then retries the same message with the same key. The real runtime completes **twice**, and the operation's `claim_count` becomes 2. This proves duplicate agent work/possible model charges, not duplicate payment in the separately idempotent refund fixture.

Required repair: distinguish confirmed undispatched/rolled-back work from an unknown post-dispatch outcome. Replay the stored result or reconcile reserved run/receipt state before allowing recovery. HTTP 500 is not a replay-safety signal. Keep metadata-only rollback retries separate from agent/tool execution retries, and retain the original entity identity during recovery.

Reopen R3.03, R3.06, R3.09, M4.03 and relevant M7.12 evidence. Regression: `test_retry_after_post_execution_failure_does_not_execute_again`.

## IV04 — P1: concurrent calls bypass a one-call policy limit

Locations: [control.py](../aelio/control.py), `PolicyGate.decide` lines 267–275 and `Dispatcher.dispatch` lines 328–332.

A `max_calls` policy counts current receipts, but checking the count and reserving capacity are separate steps. The dispatcher only takes a task/resource lock when a resource exists; it does not reserve the policy's task-wide capacity atomically.

The fixture enforces `max_calls=1` on a resource-free tool and uses a barrier after the two policy decisions to force the real race. Both decisions see available capacity, both return allow, and the tool executes **twice** in the same run/context. Shared execution budgets are a different mechanism and do not repair a specific policy cap.

Required repair: transactionally reserve policy capacity at the rule's actual task/tool scope before dispatch, count in-flight reservations, and define when failed/blocked attempts consume capacity. Exercise same-context parallel calls, separate contexts and different resources under the same task-wide policy.

Reopen R5.01, R5.06–R5.07, M7.07–M7.08 and task budget/control evidence. Regression: `test_parallel_max_calls_policy_reserves_before_dispatch`.

## IV05 — P1: an abandoned parallel branch can grant authorization later

Locations: [runtime.py](../aelio/runtime.py), `run_tool` lines 426–445 and parallel failure handling; [control.py](../aelio/control.py), `Dispatcher.dispatch` lines 428–433.

The runtime suppresses the late branch output after a sibling fails, but the dispatcher independently marks its receipt successful and stores authorization predicates before checking whether the execution still accepts that branch.

The fixture validates and executes a workflow with two read branches. Verification waits on an event; the sibling fails and routes the workflow to fallback. Only afterward does verification return `eligible=true`. The abandoned branch creates a successful `refund_eligible` receipt, and `PolicyGate.has_fact` returns **true** for the same task/order. The probe does not execute a refund; it proves that the shared authorization lookup accepts the late fact.

Required repair: carry an execution/node claim or generation through dispatch and check it atomically when publishing authorization facts. Retain the late transport result for audit/reconciliation, but do not let it authorize dependent work or overwrite a terminal checkpoint. Test failure, cancellation, timeout and restart races, including direct protected-action decisions after the late result.

Reopen R4.13–R4.15, R5.03 and M7.08/M7.10. Regression: `test_failed_parallel_branch_cannot_publish_a_late_authorizing_fact`.

## Remaining acceptance and improvement work

1. Promote these five probes into maintained `tests/` regressions and repair the shared boundaries. Record failing-before and passing-after behavior; do not narrow the asserted contracts to preserve green checks.
2. Close the existing high-risk gaps next: restart/fencing across processes, remaining budgets and cancellation, scope/freshness, unknown evaluation denominators and filtered-snapshot reconciliation. Many can be covered by extending current fixtures; another architecture rewrite is unnecessary.
3. Complete the actual installed-wheel user journey, including UI cancel/export/edit actions, required error/loading states and accessibility checks. A successful in-process/API walkthrough is not the same evidence as the promised fresh-install UI journey.
4. Reconcile wording separately from defects. For example, R3.08 asks for one transaction, while plan section 14.2 explicitly permits an effect-store idempotency record plus tested reconciliation. If that alternative is the shipped contract, align the requirement/evidence precisely; do not rewrite historical behavior or weaken the actual durability guarantee.
5. Preserve the documented incident in which the normal user workspace was upgraded before backup-on-open existed. Passing the later backup test cannot retroactively prove preservation of that earlier workspace. Assess any remaining data impact from available backups/evidence before closing preservation claims; this review did not open or modify that workspace.
6. Improve operator clarity after correctness: show the readable execution pattern before long fingerprint IDs, summarize comparison changes in plain language with raw edge detail available on demand, and keep validation errors linked to the relevant form fields. These are usability recommendations based on the inspected screenshots, not new release blockers or authorization to redesign the frontend.

## Reproduction and evidence

The independent assertions and their output are under [out/independent-review-2026-10-03](../out/independent-review-2026-10-03/):

- `test_review_boundaries.py`: self-contained pytest probes using disposable Services workspaces;
- `probe-results.txt`, `probes.xml`: five failed expected-behavior assertions;
- `source-manifest.json`: reviewed source identity;
- `existing-evidence-recheck.json`: recomputed existing coverage status, without overwriting the original report.
- `full-suite/suite.json`, `full-suite/suite.log`, `full-suite/junit.xml`: fresh complete suite and lint evidence copied from the temporary execution directory;
- `summary.json`: concise machine-readable review verdict and failed independent contracts.

```bash
PYTHONPATH="$PWD" PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s -m pytest \
  -o addopts='' -q --tb=short \
  out/independent-review-2026-10-03/test_review_boundaries.py
```

Expected current exit code: **1**, because all five asserted contracts fail. The probes remain ignored audit artifacts until promoted into maintained tests; this report also spells out their fixtures and expected behavior so a missing temporary directory does not hide the findings.

Fresh-suite command:

```bash
PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s scripts/release_evidence.py run-suite \
  --evidence /tmp/aelio-independent-review-20261003/evidence \
  --python /tmp/aelio-accept/bin/python
```

Local socket creation was unavailable in the default sandbox; the full suite was launched with localhost-capable execution. That environmental limitation is separate from the five probe failures, which reproduce without sockets.

## Final fresh-suite result

**910 passed, 0 failed, 0 skipped; two warnings; 458.57 seconds.** Lint also passed. Warnings concern optional PM4Py acceleration and Python 3.10 ISO8601 parsing support. The suite artifact names the same reviewed source digest and confirms user-site packages were disabled.

These 910 maintained tests do not include the five independent probes under ignored `out/`; those were run separately and failed. Both results must be reported together. No failed assertion was removed or weakened to achieve the existing suite's passing result.

This review is targeted verification of the repair contract and high-risk boundaries, not a claim that every possible defect has been enumerated. Demo exploration is useful; full acceptance and reliance on verified correctness/enforcement remain premature.
