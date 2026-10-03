# Aelio final completion task — implementation agent handoff

Date: 2026-10-03. **Status: implementation assignment; the work below is not completed.**

## 1. Assignment and intended result

Finish the existing Aelio application. Repair the five independently reproduced Run 2 defects, close the remaining mandatory acceptance gaps, and prove the complete product works from a clean installation. This is an implementation task, not a request for another proposal, a replacement architecture or a dashboard prototype.

Aelio observes agent execution, preserves actual model/tool paths, groups comparable tasks and starting conditions, compares quality/cost/latency, and lets the operator create, evaluate, activate and roll back an explicit conditional workflow. The no-key shop agent is the required acceptance environment. A tool gate controls actions; the workflow interpreter also removes avoidable planning calls. Both must preserve trustworthy evidence and scoped authorization.

The finished user journey is:

```text
Install → start → run a task → inspect model/tool evidence
→ compare variants under matching conditions → author a workflow
→ validate and evaluate → activate for eligible demo traffic
→ clarify/resume → inspect bounded fallback → restart → roll back
```

Retain the Python/FastAPI application, current transactional catalog, Parquet/DuckDB analytics, existing ES-module frontend, external OTLP observation and MCP integration. Preserve legacy interfaces where promised. Real-provider quality/cost validation is optional and must remain separately labeled; deterministic acceptance requires no paid calls.

### Document authority and reading order

1. Applicable repository instructions and the current tracked **and untracked** working tree.
2. This handoff and [RUN2-INDEPENDENT-REVIEW.md](RUN2-INDEPENDENT-REVIEW.md): current defects and completion order.
3. [REPAIR-REPORT.md](REPAIR-REPORT.md) and [release-evidence-map.json](release-evidence-map.json): previous execution evidence and known gaps. Their older “every executed check passed” statement excludes the newer independent failing probes.
4. [repair-plan.md](repair-plan.md), [repair-checklist.md](repair-checklist.md), [end-to-end-build-plan.md](end-to-end-build-plan.md) and [execution-checklist.md](execution-checklist.md): full existing product and repair contracts.
5. [contracts.md](contracts.md), [operations.md](operations.md) and the current code/tests implementing the relevant boundary.

This file is the next execution entry point and refines the five remaining boundaries. It does not remove any original mandatory requirement. The lowercase `repair-plan.md` remains the detailed Run 2 specification; uppercase `REPAIR-PLAN.md` is superseded. `agent-handoff.md` and `repair-agent-handoff.md` describe earlier starting points. **Do not restart Run 1 or Run 2 from scratch.** Later direct user instructions take precedence.

## 2. Verified starting point

| Item | Evidence and meaning |
| --- | --- |
| Source at the independent review | Digest `23236b4b0fef35bea98d95fce37586395b185b096a9894dcd43f301df3b871eb`, 230 files; HEAD `920fda5` plus substantial uncommitted/untracked work |
| Fresh full suite | 910 passed, zero failed/skipped, two third-party warnings; 458.57 seconds; lint passed |
| Existing release aggregation | Incomplete: 165 passed, 96 partial, one optional unverified across 261 mandatory IDs plus optional M6.10 |
| Independent extra regressions | Five failed assertions outside the maintained suite, one per IV01–IV05 below |
| Existing wheel/perf/migration evidence | Matches the reviewed source; not independently rerun during that review; final changed sources require new evidence |
| Reviewed versions | Catalog 9, canonical events 9, execution identity v3, evaluator `recommendation_correctness_v1@2`, renderer `recommendation_renderer_v2`, conditions `conditions/2`; inspect current values before migration |
| Environment used | `/tmp/aelio-accept/bin/python`, Python 3.10.12, user-site disabled; use `constraints-acceptance.txt` to recreate a tested environment if the temporary venv is gone |
| Audit artifacts | `out/independent-review-2026-10-03/` contains the five probes, failed JUnit/output, manifest and fresh suite evidence |

Recheck the manifest at start; the tree may have changed. Do not require the old file count or exactly 910 tests to remain unchanged. Inspect changes and retain working code rather than reverting to the reviewed digest. Never infer completion from test count.

Most implementation is untracked. Preserve it, `Aelio Findings — Documentation.md`, historical reports, `.env`, normal workspaces, telemetry and demo databases. Do not blanket-stage, reset, clean, overwrite, or auto-commit user material. A content manifest gives a reviewable baseline even without a commit. Tests and migration drills use disposable synthetic workspaces or explicitly read-only source copies.

### Historical workspace preservation incident

Run 2 reports that `out/workspace` was upgraded from schema 3 to 9 before backup-on-open existed. R0.01/R0.06 remain open for that reason. Preserve the incident record. Inventory available backup/provenance evidence read-only; assess data/schema impact on copies. Do not open the original through an application constructor that migrates it, and do not restore or downgrade it automatically.

A newly passing backup test cannot erase an earlier violation. Document demonstrated preservation, recoverability and any unknown/lost state separately. If unresolved historical damage needs a user decision, state the exact evidence and decision after completing independent implementation work. Do not invent recovery or silently waive the requirement; do not keep repeating an impossible historical test as though more code could change the past. Product verification and unresolved incident disposition must be reported distinctly, with overall acceptance incomplete while a required disposition remains outstanding.

## 3. Execution order and outputs

| Stage | Work | Exit condition |
| --- | --- | --- |
| C0 | Preserve baseline; promote five probes; inventory state/evidence writers; create current completion report | All five existing failures reproduced as maintained assertions, or a changed-source fix independently demonstrated |
| C1 | IV01: validate every factual renderer input and evaluation scope | Corrupt headers fail; valid recommendations/no-match/clarification work; stale evaluation evidence cannot qualify promotion |
| C2 | IV03: durable replay/recovery based on dispatch evidence | Post-execution error and response loss do not rerun work; undispatched safe retries still recover |
| C3 | IV04/IV05: policy reservations and execution-scoped fact publication | Parallel caps hold; abandoned/stale workers cannot grant authorization |
| C4 | IV02: honest bounded write execution, lock waits, cancellation and shutdown | Supported effects honor limits; unsupported configurations rejected before execution; uncertainty reconciled honestly |
| C5 | Close the 96 gap inventory, reopened clauses and required UI/package paths | Every clause has an explicit implemented behavior and direct assertion or documented required incident disposition |
| C6 | Fresh final suite, installed journey, migration/restore, performance and independent negative checks | No failed/partial/missing/stale/skipped mandatory evidence; final install/start instructions proven |

Keep the app usable at each stage. C1 is independent of the dispatch changes; C2–C4 must share one operation/receipt/execution contract, not three incompatible patches. Run focused and relevant compatibility tests during implementation; run full integration at meaningful boundaries and once on final sources. Broaden or repeat testing when new code, failures or unresolved risks justify it, not to inflate counts.

Create `docs/FINAL-COMPLETION-REPORT.md` at C0. Preserve the previous review/report as dated history; add a short pointer to the new report when implementation begins. Use `out/final-acceptance/<run-id>/evidence/` for new artifacts and separate disposable workspaces beneath that run directory. Never reuse the earlier evidence directory as a place to overwrite old results.

## 4. C0 — maintained regressions and a precise inventory

Promote the assertions from `out/independent-review-2026-10-03/test_review_boundaries.py` into the appropriate existing `tests/` files, retaining the independent expected behavior. Do not leave final acceptance dependent on ignored artifacts. The review and descriptions below fully specify the cases if that directory is unavailable.

| Finding | Existing independent test name | Maintained home to extend |
| --- | --- | --- |
| IV01 | `test_renderer_header_cannot_introduce_unverified_claims` | `tests/test_visible_answer_evaluation.py`, provider/ingestion and promotion tests |
| IV02 | `test_side_effect_timeout_is_not_silently_ignored` | `tests/test_execution_limits.py`, subprocess/side-effect recovery tests |
| IV03 | `test_retry_after_post_execution_failure_does_not_execute_again` | `tests/test_atomic_operations.py`, `tests/test_operations_api.py` |
| IV04 | `test_parallel_max_calls_policy_reserves_before_dispatch` | `tests/test_gate_scope.py`, MCP parity and workflow-control tests |
| IV05 | `test_failed_parallel_branch_cannot_publish_a_late_authorizing_fact` | execution-limit, workflow-restart and gate-scope tests |

Record failing-before commands, assertion output and source hashes. A failure caused by a bad fixture/import is not a behavioral reproduction. No mandatory test is closed using `xfail`, a skip or removal of the asserted contract. Once a repair changes the correct public behavior (for example, unsupported timeout configurations are rejected), adapt the regression to assert that documented behavior before dispatch, with the change explained; do not weaken it to accept ignored limits.

Itemize the actual call sites for: message dispatch and continuation, API `idem`, metadata edits, job scheduling/claim, workflow/experiment creation, activation/pause/rollback, family assignment, human evaluations, policy edits, maintenance/import/index, ordinary and workflow tools, fallback, MCP list/call, receipt writes, fact lookup, checkpoint transitions, and every terminal-state writer. Classify each as transactional metadata-only, never-dispatched retryable, provider/tool dispatched, or uncertain external effect. Record serialized JSON references that migrations/readers must preserve. A grouped nine-row architecture table alone does not satisfy this inventory.

## 5. C1 / IV01 — complete factual validation

### Reproduction and root cause

`outcomes.render` builds a factual header from `constraints_used`, while `evaluate` validates selected products against the separate request and the `claims` array. A canonical rendering/hash can therefore certify false prose.

Start with a valid wireless-headphone selection under $150. Set result `constraints_used` to category `headphones`, budget `1`, features `["free lifetime warranty"]`; run the actual `finalize` renderer and `evaluate` against the original request/catalog. Current behavior reports pass/verified for a header claiming a lifetime warranty under $1 above a $79 item. Direct `answer_text` tampering is already covered; this is an unchecked input to the trusted renderer.

### Required implementation

Primary code: `aelio/outcomes.py`, `providers.py`, `runtime.py`, `demo/agent.py`, `assembly.py`, experiment/promotion and task/result screens.

1. Define a validated rendering input, built from the canonical request plus actual tool/world evidence. Treat result-supplied `constraints_used` as untrusted metadata until checked. It cannot redefine the objective the evaluator uses.
2. For the supported recommendation contract, category, normalized budget/currency and requested features must match the canonical request; factual assertions that selections match them must also hold against the catalog. Do not copy arbitrary feature/category strings into asserted product properties. Preserve legitimate no-match and clarification semantics, including which requirements are still unknown.
3. Validate every field that can produce visible factual prose: header, product descriptions, price, availability, supported features, no-match reason and clarification wording. Unknown external prose stays partial/unknown. This does not require a new LLM judge or fragile free-text parser.
4. Separate generation from evaluation. Generation produces valid canonical text or a structured validation failure. Evaluation judges the actual delivered text and recorded context; it must not silently repair a bad result and then call the original answer correct.
5. Version the changed evaluator/renderer contract. Store request/world/result/output hashes and provenance where retention permits. Preserve old evaluations with their old scope; invalidate their use for new promotion where the semantics changed. Do not overwrite historical scores or reconstruct discarded content.
6. Propagate failure/unknown coverage through task results, family/variant ranking, comparisons, experiments, exports and activation. Keep unevaluated/unknown cases in denominators without counting them as passes.

### Required tests

Parameterize budget, category, invented feature, currency and no-match header corruption; retain the existing direct-text/claim tests. Assert genuine canonical answers pass, correct no-match passes, appropriate clarification remains waiting, malformed/redacted evidence is honest, and header-only corruption cannot qualify an experiment or activation. Exercise at least one actual imported/custom-workflow result path in addition to direct function tests. Assert the stored evaluator version, catalog/world reference and displayed result match the evaluation basis.

Revisit R2.01–R2.05, M3.08–M3.09, M3.16, M6.04 and M7.14 as their clauses apply.

## 6. C2 / IV03 — recover operations without replaying completed work

### Reproduction and root cause

`Operations.reserve` reopens any failed operation with HTTP status ≥500. The playground worker can record such a failure after the runtime already completed. Inject a failure immediately after the real runtime returns, then resend the same body/key: the runtime executes twice and `claim_count` becomes 2. This establishes duplicate work/possible model charges, not a proven duplicate payment in the separately idempotent refund fixture.

### Required implementation

Primary code: `aelio/operations.py`, `services.py` (`send_message`, `_run_task`), `api/__init__.py`, `jobs.py`, `catalog.py`, durable result/receipt readers.

1. Remove HTTP status as the recovery predicate. An error response alone says nothing about whether work happened. Distinguish safe metadata rollback, never-dispatched reservation, dispatched work with a durable result, and uncertain dispatched work.
2. Persist stable reserved session/task/run/job IDs before dispatch and reuse them during recovery. Resending a failed message must not allocate a new conversation/task around the old run ID. Same key/different normalized behavior-affecting body remains 409.
3. Record dispatch/result milestones durably. If a completed result exists, finish response publication from that result under a fresh fenced claim without executing the agent again. If only incomplete evidence exists, use the runtime/receipt recovery contract or return an explicit interrupted/uncertain status. A lease expiry or generic `replay_safe` flag is not proof that a paid model call or write is replayable.
4. Metadata-only actions may retry after a proven transaction rollback. Make that capability explicit and test it separately; do not forbid safe recovery everywhere just to avoid the reproduced duplicate.
5. Keep operation, entity, receipt, audit and UI terminal states consistent after HTTP timeouts and lost responses. 202 polling must eventually report a result or explicit recovery state. Old claim holders cannot publish success or dispatch dependents after losing ownership.
6. Preserve retention windows for pending/uncertain operations and reusable write receipts. Do not purge the only deduplication proof while a replay or reconciliation can still occur.

### Required tests

Use deterministic crash/failure points before reservation, after reservation, after dispatch intent, after real runtime completion, after result commit and before response. Count actual handler/model/tool executions independently. Cover concurrent same-key HTTP requests, a separate-process claim/handler counter, restart, body conflict, pending polling, duplicate activation/job scheduling and successful metadata rollback retry. Verify stable IDs and one audit mutation. For uncertain external writes, assert no second call without supported reconciliation. For the supported local write fixture, prove one effect across every crash window.

Revisit R3.02–R3.10, M4.03, M6.02–M6.03 and M7.12. Keep stronger guarantees scoped to adapters that actually support them.

## 7. C3 / IV04 — reserve policy capacity atomically

### Reproduction and root cause

`PolicyGate.decide` counts receipts, but checking and reserving capacity are separate operations. A task/resource lock is absent for resource-free tools and is the wrong scope for a task-wide tool cap across different resources. Two parallel decisions can both see zero calls and dispatch under `max_calls=1`.

### Required implementation

Primary code: `control.py`, `policycore.py`, `catalog.py`, `aelio_gate/gate.py`, `aelio_gate/server.py`, policy definitions and decision views.

Define `max_calls` as the documented cap on actual tool attempts for its task/tool scope, across runs and retries. Reserve capacity in a short transaction before dispatch. A proposed reservation record contains ID, task/tool/rule-version scope, operation/attempt, state and timestamps. Equivalent schema reuse is fine if uniqueness and recovery are equally explicit.

All applicable enforcing caps must reserve successfully together or none may dispatch. Count in-flight reservations. Release only on proof that dispatch never started; a dispatched failed or uncertain attempt remains consumed. Each retry needs another slot. Unknown task scope cannot become a global shared task or bypass a scoped enforcing cap. Document rule-version changes so editing a policy cannot silently reset consumption within the active task; preserve the task's pinned policy version or carry forward task consumption under an explicit migration rule.

Observe mode records hypothetical policy decisions and actual attempt counts but never withholds tools or blocks dispatch. Keep per-execution call budgets distinct from per-policy reservations. Preserve MCP/platform semantics and evidence correlation. No process-local lock alone can establish the durable guarantee.

### Required tests

Retain the barrier-controlled one-cap/two-call regression. Add resource-free and different-resource calls; separate contexts/connections under one task; separate tasks unaffected by each other's caps; one cap and several intersecting caps; retries; pre-dispatch cancellation; ambiguous post-dispatch failure; restart; and observe mode. Assert function counters and reservation/decision records. Shared pure policy vectors alone are insufficient; exercise actual dispatch and fake MCP integration where applicable.

Revisit R5.01, R5.06–R5.07, R4.10 and M7.07–M7.09.

## 8. C3 / IV05 — fence authorization publication at execution boundaries

### Reproduction and root cause

Use a validated parallel workflow. One branch waits then returns an eligibility predicate; the other fails, routing to fallback. Release verification only after fallback has been selected. The runtime discards the late node output, but the dispatcher first stores a successful predicate receipt. `PolicyGate.has_fact` accepts it afterward for that task/order.

### Required implementation

Primary code: `runtime.py`, `executions.py`, `control.py`, receipt/fact storage, `policycore.py`, compatible MCP fact publication.

1. Give a node attempt a durable authority token bound to execution, node/attempt and cancellation generation. Keep it distinct from the ordinary checkpoint revision: a sibling checkpoint update must not accidentally invalidate legitimate parallel work.
2. Persist revocation of abandoned branches before publishing fallback, cancellation or terminal state. Suppressing an in-memory output dictionary is insufficient.
3. Publish an authorization-eligible receipt/fact only if the attempt still owns valid authority and its result/schema/business predicate passes. Make the authority check and fact publication atomic with the competing revocation transition.
4. Preserve late transport/effect outcomes for audit and reconciliation, labeled late/non-authorizing. Do not erase a known committed effect or pretend cancellation rolled it back. Fact lookup must exclude revoked, late, incompatible, stale and uncertain evidence.
5. Define authority separately for workflow branches and ordinary agent calls. Fallback has its own valid execution segment; it cannot inherit revoked branch facts through the old task-wide lookup. Completed accepted prerequisites may be carried forward only under the documented scope/freshness rules.
6. Propagate fencing through restart and claim transfer. Losing workers cannot update terminal checkpoints, authorize downstream actions or consume a stale join. Keep branch error routing and join advancement single-shot.

### Required tests

Test both race orders: fact commits while still valid before abandonment, versus abandonment commits before result publication. Test sibling failure, exhausted deadline, explicit cancellation, lost ownership and process restart. After each rejected late result, attempt the real protected dispatch and assert **zero function calls**, not merely a false helper result. Verify accepted on-time verification still authorizes the correct task/resource, wrong tasks/resources remain blocked, and audit shows the late result without changing terminal state.

Revisit R4.06, R4.13–R4.16, R5.03, M7.08 and M7.10.

## 9. C4 / IV02 — implement honest write timeouts and bounded shutdown

### Reproduction and root cause

`Registry.add` silently changes a side-effecting tool's default isolation to `inline`; `invoke` then calls it without applying the supplied timeout. A 20 ms configuration allowed a 150 ms synthetic write to return success after about 160 ms. `hard_timeout=false` disclosure does not make the accepted bounded-workflow contract hold.

### Required implementation

Primary code: `tools.py`, `control.py`, `executions.py`, `runtime.py`, provider/fixture-world adapters, server shutdown and workflow capability descriptors/forms.

Use explicit capabilities rather than changing isolation silently. Select a supported adapter for each shipped tool:

| Adapter | Required bound and outcome |
| --- | --- |
| Local transactional fixture write | Bound lock acquisition, SQLite busy wait and execution; check remaining time before the effect; commit its durable idempotency record atomically in the effect store; reconcile cross-store receipt publication |
| Remote effect adapter | Pass a remaining deadline to the actual client, use tool-enforced idempotency/status reconciliation where available; timed-out response may mean uncertain effect |
| Cooperative local adapter | Accept cancellation/deadline and demonstrate the implementation checks them at blocking/effect boundaries |
| Pure read process worker | Bound queue/start/execution/shutdown; terminate/reap workers as supported; no hidden parent-state mutation |
| Arbitrary non-cooperative write callable | Reject registration/use in a workflow requiring an unsupported bound with an actionable capability error; do not execute it and ignore the limit |

Keep supported demo writes usable. Rejecting every write or stripping all workflow timeouts is not completion. The registry, validator, editor, runtime and public capabilities must agree. Effective remaining time covers resource locks, queueing, provider requests, attempts/retries, joins and fallback—not just the function body. Zero remaining budget permits no dispatch. A zero retry policy still permits exactly one eligible attempt.

Distinguish the call's transport/effect outcome from the workflow's deadline outcome. A proven committed late write can be reconciled as committed while its abandoned workflow remains timed out; an unknown effect stays uncertain. Do not relabel every timeout as “definitely not executed” or redispatch it. IV03/IV05 recovery and authorization rules apply.

Avoid unbounded executor exit waits and orphan accumulation. Set finite worker/queue capacities, expire queued work before it begins, prevent late result publication, and shut down within a measured bound. Do not claim a cancelled future kills a thread. Bound subprocess termination/reaping too. Record elapsed/limit/capability/attempt/receipt fields in run detail and diagnostics.

### Required tests

Keep the existing write-timeout probe, adapting it only if the unsupported tool is rejected explicitly **before any effect**. Also prove a supported actual demo write path honors a deadline shorter than its tool timeout. Include held resource/SQLite locks, queued work, hung read/provider, cancellation while running, no post-cancel dispatch, timeout after commit, reconciliation after restart, and fallback with no remaining budget. Use injected clocks/barriers for exact arithmetic plus generous real subprocess bounds for hangs and same-port restart; do not depend on 1 ms CI scheduling.

Revisit R4.08–R4.14, M7.01, M7.10–M7.12 and M8.06.

## 10. C5 — close every remaining acceptance clause

Appendix A captures all **96** existing gap rows from `release-evidence-map.json` at handoff time. The reopened requirements from IV01–IV05 are additional to that snapshot. Reload the map at implementation start and reconcile additions/removals; an old passing row contradicted by a new probe must be reopened.

For each gap, classify it in the completion report as: missing behavioral assertion, missing implementation, already permitted contract alternative, historical preservation incident, or required environment capability. Then name the concrete implementation/test/action that closes it. Do not assume every gap is a coding defect; do not assume all are merely test-writing tasks either.

| Work package | Scope and required evidence |
| --- | --- |
| Observation/identity | Real platform OTLP traces/logs/metrics endpoints; late/error/unknown evidence; privacy states; import preservation; graph edge provenance; incomplete shapes; unresolved identity cannot qualify optimization; stable links/restart |
| Outcomes/cohorts/accounting | Family/version metadata and priority; matching starting facts; unknown denominators; sample limits; task totals including retries/router/fallback; filtered snapshot equality across API, comparison and export |
| Durable control | Process-level claims and effect counters; pending response finalization; operation/audit linkage; key retention; checkpoint fields/freshness/expiry; mixed-node bindings; no forged facts; budgets and promotion scope |
| Public API and live updates | Documented request/response validation and errors; hostile inputs; import limits; filter/sort order; expired SSE cursor; selection retained on refresh; import-time no-network/no-mutation behavior |
| Installed user experience | Browser-driven family editing, assignment, compare, run/task/session inspection, policy edits, settings jobs, experiment cancellation/export and all node forms; actual persisted outcomes |
| Packaging/operations | Documented dependency pins and real CLI actions; no-provider egress; SIGTERM/port reuse; actual installed-wheel UI journey; verifier exit failure; inspected screenshots |

### Contract clarifications that do not authorize scope reduction

- **R3.08:** repair-plan section 14.2 already allows effect-store idempotency plus explicit reconciliation instead of pretending two independent databases share one transaction. If this is retained, align the checklist wording with that authorized alternative and attach crash-window tests; do not call it cross-store atomicity.
- **M3.15:** observed counts and weighted estimates must remain distinct. Carry known sampling metadata and disclose unknown sampling in platform results; do not fabricate population estimates or use the legacy pipeline's behavior as proof for the platform.
- **M3.08:** preserve/evaluate provenance and separate completion from success. A test of model-assisted evaluation metadata does not require adding a new paid LLM judge; test only supported imported/registered evaluation sources and label their coverage truthfully.
- **R2.05:** test that invalid/unknown evaluation cannot qualify workflow promotion. Do not confuse that promotion decision with an unrelated tool prerequisite rule.
- **Runtime preservation:** a past unbacked migration remains a historical fact. Follow section 2; do not “pass” it by removing the gap text after a prospective test.

### Browser and installed-wheel acceptance

Extend the walkthrough to target a real externally started **installed wheel** server (for example a new `--base-url` mode), and state which options are new deliverables rather than existing commands. The browser driver may live in the source test tree, but the server imports must resolve solely from the wheel environment. Clear `PYTHONPATH`, disable user-site, run outside the checkout and record `aelio.__file__`.

Set up deterministic synthetic fixtures using supported seed/import/benchmark paths. For UI acceptance steps, use the visible controls rather than performing the action through a hidden Python/service call and only taking a screenshot afterward. Read-only API/database checks may verify persistence after a UI action; they do not replace that action. Failure injection belongs in test adapters/subprocess controls, never an unauthenticated production crash endpoint.

Cover original U01–U20, repair RU01–RU11 and the five new failure boundaries where visible. Exercise all four documented widths and both themes on populated states, including live-console first paint, dialogs, keyboard focus/return, reduced motion, announcements, hidden graph-node discovery, export and network errors. Inspect the resulting screenshots. Add assertions to `explore.py` or fold its useful actions into collected tests; raw click counts alone cannot close controls/UX requirements.

Complete the optional readability improvements within the existing frontend where they help: readable path labels before opaque IDs, a plain-language structural-difference summary with raw details available, and field-linked validation messages. Preserve all exact IDs/data exports. These improvements do not displace mandatory repair work or authorize a frontend rewrite.

## 11. Evidence and migration requirements

Extend the current numbered migrations after the **current** catalog version, not a hardcoded historical version. Additive fields may be needed for operation recovery classification, attempt authority, policy reservations and evaluator provenance. Update producer and consumer paths together. Missing historical proof remains unknown; do not backfill guessed dispatch outcomes or authorization generations.

Exercise old-schema and current-Run-2 workspace copies, including active operations, waiting executions, uncertain writes, existing caps and stale evaluation/activation evidence. Back up before migration, support dry-run, repeat/restart and restore, preserve counts/references and make old binaries reject newer schemas. Pause new-task routing when required evidence becomes stale, retaining in-flight pins under supported recovery rules. Do not use a normal user workspace as the mutation target.

The current `scripts/release_evidence.py.required_ids` discovers M*, R*, F*, U* and RU* only. **It does not yet require IV01–IV05 or this file's FC checklist.** Extend discovery/sorting/reporting to include both families from this handoff, and add behavior-specific map entries. Do not just cite the old 261-ID green subset.

Use source-bound machine evidence. Also record a digest of the requirement/evidence-map contract in the final report so changed mappings cannot be hidden behind an unchanged application digest. Exclude mutable output reports from the application-source digest to avoid self-invalidating evidence. A `doc:` reference alone cannot substantiate a runtime requirement.

Negative tests must make acceptance fail for a missing IV/FC row, uncollected/failed/skipped mandatory test, known `gaps` entry, stale source, missing installed journey or modified/uninspected screenshot. Exercise an actual `aelio verify` failure subprocess and assert its exit code; testing a helper object alone does not establish CLI behavior. Keep the embedded verifier's executed scope distinct from full release acceptance.

Close a `gaps` entry only when named assertions cover the missing clause, or when a documented already-authorized contract clarification applies with matching evidence. Keep a before/after gap-closure ledger in the report. Counts are diagnostic summaries, not a substitute for clause review.

## 12. Commands and final validation

These are execution instructions, **not evidence that this planning pass ran them**. Temporary interpreters/artifacts may disappear; recreate the acceptance environment with the tested pins when necessary. Inspect CLI help before publishing final commands, and record all actual paths, exit codes, versions and source hashes.

Baseline/current checks:

```bash
git status --short
git rev-parse HEAD
PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s scripts/release_evidence.py manifest
PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s scripts/release_evidence.py check \
  --evidence out/repair-acceptance/recheck/evidence
```

The last command currently reports incomplete and writes only aggregation files in that existing directory. Prefer a read-only invocation of its `check()` function or copied evidence for baseline inspection if preserving all historical artifact bytes. Do not replace old evidence with newly generated results under the old source identity.

The current five extra probes can be reproduced before promotion:

```bash
PYTHONPATH="$PWD" PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s -m pytest \
  -o addopts='' -q --tb=short \
  out/independent-review-2026-10-03/test_review_boundaries.py
```

They currently exit 1 with five failures. After promotion, use their maintained pytest node IDs; capture failing-before and passing-after outputs in the new completion evidence root.

Example final artifact layout (choose a unique run ID; do not overwrite an earlier run):

```text
out/final-acceptance/<run-id>/
  evidence/                suite/JUnit, verify, wheel, migration, perf, walkthrough, inspections
  source-manifest.json
  requirements-manifest.json
  workspaces/              disposable verifier/perf/installed-demo workspaces
  migration-drill/          mutated copies only
  wheel/                   wheel smoke output and installed-server evidence
  screenshots/
  gap-closures.json
```

Current script invocations, with paths deliberately distinct from Run 2:

```bash
PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s scripts/release_evidence.py run-suite \
  --evidence out/final-acceptance/completion-001/evidence \
  --python /tmp/aelio-accept/bin/python

PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s scripts/release_evidence.py run-verify \
  --evidence out/final-acceptance/completion-001/evidence \
  --workspace out/final-acceptance/completion-001/workspaces/verify \
  --python /tmp/aelio-accept/bin/python

PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s scripts/wheel_smoke.py \
  --out out/final-acceptance/completion-001/wheel \
  --evidence out/final-acceptance/completion-001/evidence

PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s scripts/perf_scale.py \
  --workspace out/final-acceptance/completion-001/workspaces/perf --runs 10000 \
  --report out/final-acceptance/completion-001/perf.json \
  --evidence out/final-acceptance/completion-001/evidence

PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s scripts/release_evidence.py check \
  --evidence out/final-acceptance/completion-001/evidence
```

Also run `scripts/migration_drill.py --source <verified-read-only-fixture-source> --out <new-disposable-copy-directory> --evidence <new-evidence-directory>` on old and current schemas, and the extended installed-wheel browser journey. Those prerequisites must be recorded before the final aggregation. Do not pass a normal user directory as the drill's disposable output. Do not call the existing in-process `walkthrough.py` invocation proof of the new installed-server mode before implementing and exercising it.

The full suite needs the tested legacy/framework, browser, HTTP, build and lint dependencies; a minimal `web` install is not the complete test environment. The wheel must additionally work using the exact user-facing documented install/pins. CLI `--help` checks do not prove real seed, benchmark, ingest, doctor, migration or start behavior. Keep provider egress disabled in no-key tests while permitting localhost.

Retain performance gates: 10,000 runs/about 200,000 events, warm list/overview p95 <1 second, a 200-operation graph interactive <2 seconds, demo evidence visible <3 seconds after flush under normal local load. Measure collapsed larger graphs, intake overhead and queue behavior; report hardware, scale, cold/warm setup and backend. Do not claim the observed in-process telemetry overhead is zero or infer external-agent overhead from it.

If sockets/browser support is blocked by the environment, report the exact check and use a permitted execution environment; do not disable tests. Run every final artifact against the same final source state. A relevant subsequent code change invalidates its old evidence until affected checks and final integration are rerun.

## 13. Final completion checklist

Every FC item and every IV finding is mandatory. These supplement the original checklists; they do not replace them. Boxes start unchecked because this file is a handoff. Add their IDs to required evidence discovery as described above.

- [ ] FC01 Current source/environment manifest and tracked/untracked inventory captured; user data and historical artifacts preserved.
- [ ] FC02 Five independent defects promoted to maintained assertions, with correct failing-before evidence or independently verified intervening fixes.
- [ ] FC03 Actual mutation/dispatch/terminal-state/reference inventory itemized and classified by recovery semantics.
- [ ] FC04 Renderer inputs and displayed constraints validated against canonical request/evidence; no false factual header can pass.
- [ ] FC05 Changed evaluation contracts versioned; all UI/metrics/export/promotion consumers use the repaired coverage semantics.
- [ ] FC06 Operation retries use durable dispatch/recovery proof, not HTTP status; post-execution failure does not rerun work.
- [ ] FC07 Stable operation/session/task/run IDs, pending response completion, safe metadata retries and process-crash recovery proved.
- [ ] FC08 Task/tool policy capacity is atomically reserved across parallel runs/resources/retries and recovered durably.
- [ ] FC09 Observe mode preserves choices/dispatch; MCP and platform enforce equivalent policy-cap semantics where supported.
- [ ] FC10 Attempt authority and abandonment are durable; fact publication checks valid authority atomically.
- [ ] FC11 Late/cancelled/fenced results cannot authorize a protected action, advance a join or overwrite terminal execution; legitimate on-time results still work.
- [ ] FC12 Supported side-effect adapters honor deadlines and cancellation; unsupported bounds rejected before effects; demo writes remain functional.
- [ ] FC13 Lock/queue/provider/parallel/fallback/shutdown waits are bounded; uncertain/committed effects are reconciled without false rollback or automatic replay.
- [ ] FC14 All 96 initial gaps and every reopened requirement are reconciled individually with direct evidence or an explicit still-blocking disposition.
- [ ] FC15 Runtime, observation, graph, cohort, unknown/sampling and full task-accounting clauses hold through actual platform APIs.
- [ ] FC16 Required browser edits/cancel/export/restart actions succeed through visible controls and survive reload; all original and repair journeys run.
- [ ] FC17 Installed-wheel UI journey runs outside checkout; documented install/pins and real CLI operations work with no provider egress.
- [ ] FC18 Migrations, repeat/interrupted rebuild, restore and newer-schema rejection pass on disposable old/current workspace copies.
- [ ] FC19 Prior user-workspace incident documented with available evidence and required disposition; no retroactive preservation claim or automatic restore.
- [ ] FC20 IV/FC evidence discovery, gap coverage and stale/missing/skipped/failed checks are enforced, including actual verifier failure exit.
- [ ] FC21 Final full suite, lint, fake MCP/HTTP, installed verifier/wheel/journey and performance pass on one final source manifest.
- [ ] FC22 Populated screenshots, all required states, keyboard/mobile/themes and usable graph alternatives are asserted and inspected.
- [ ] FC23 Current report, contracts, operations and evidence map reflect actual implemented guarantees, limits, migrations and optional live-provider status.
- [ ] FC24 Final delivery includes exact tested install/start commands, console URL, short user walkthrough, final evidence links and no hidden mandatory omissions.

| Finding ID | Required closure evidence |
| --- | --- |
| IV01 | False rendered constraint/header assertion cannot receive fully verified pass or qualify promotion |
| IV02 | Supported write bounds enforced or unsupported configuration rejected before dispatch; no silent timeout bypass |
| IV03 | Post-dispatch error/response loss replays or reconciles one logical execution without duplicate work |
| IV04 | Concurrent calls cannot exceed a scoped policy cap, including retries and in-flight attempts |
| IV05 | Rejected late branch results cannot establish authorization; real protected function remains unexecuted |

## 14. Completion report and stopping rule

For each closed requirement record: original/repair/IV/FC IDs, implementation files, precise missing clause, actual assertion or user action, command/exit status, source/contract versions, artifact and limitations. One test can cover several IDs only when its assertions prove each clause. Do not equate indirect coverage with a pass.

Start the new report with:

```text
Status: implementation/acceptance incomplete
Baseline source and environment:
Current stage / next concrete file and test:
IV01–IV05 status:
FC checklist status:
Original and repair gaps remaining, with IDs:
Historical incident disposition:
New schema/contract versions and migration effects:
Failing-before / passing-after evidence:
Full suite / lint / browser / wheel / migration / restart / performance:
Source and requirements/evidence-map manifests:
Optional live-provider verification:
Tested install/start command and console URL:
```

At an interruption, update the next action and known failures so another agent can resume. Continue authorized local implementation without repeatedly asking permission for routine design choices. External deployment, paid experiments or real business mutations are not required to prove this task. If a genuinely missing external fact or unresolved consequential decision blocks a requirement, finish independent work and report that exact requirement rather than claiming completion.

The finish line is all mandatory product, repair, IV and FC requirements satisfied with final-source evidence. No `partial`, failed, missing, stale or skipped mandatory item may be disguised as optional. Optional M6.10 remains separately unverified unless explicitly configured and authorized. No promise of universal compatibility, exactly-once arbitrary external effects or proven live savings follows from fixture tests.

## 15. Prompt to start the implementing agent

```text
Finish Aelio using docs/final-completion-handoff.md as the entry point.
Read the current review, Run 2 report, evidence map and underlying plans/checklists.
Preserve the existing tracked/untracked implementation and all user data.

Implement C0–C6: promote IV01–IV05 into maintained regressions; repair factual
rendering, operation recovery, atomic policy caps, late-result authorization and
bounded write execution; close every remaining mandatory acceptance gap.
Use the existing architecture and working code. Do not produce another plan.

Maintain docs/FINAL-COMPLETION-REPORT.md and the evidence map with actual results.
Extend acceptance discovery for IV/FC IDs. Continue through real installed-wheel
browser actions, crash/restart, migration/restore, full tests and performance.
Do not mark complete while mandatory evidence or a required incident disposition
remains unresolved. Finish with exact tested startup commands, console URL,
walkthrough and final report links; distinguish optional live-provider validation.
```

## Appendix A. Initial 96-gap inventory

This is a handoff snapshot copied from `docs/release-evidence-map.json` on 2026-10-03, not a fresh claim that each row is a product defect. Original wording is preserved for traceability. Resolve each row under section 10, and recheck the live map at implementation start. New IV findings also reopen previously passed clauses.

| Requirement | Recorded missing coverage or unresolved issue |
| --- | --- |
| M0.03 | no test that demo seed/benchmark leave imported otlp runs unchanged |
| M0.06 | scenarios declare type and expected outcome/runs/fallback, but no explicit expected topology per scenario |
| M1.01 | session, task and operation ids are not compared across a restart |
| M1.02 | span parent, tool_batch_id, start/end times and schema version are not asserted through /runs/{id}/spans |
| M1.06 | platform /v1/logs exception revision and single start/finish event not tested |
| M1.07 | no platform fixtures for missing predecessor, unknown operation or invalid timestamp with completeness reasons |
| M1.08 | no test that the agent completes with intake down or raising |
| M1.09 | logs and metrics round-trips are tested on the legacy IntakeServer, not on create_app /v1/logs and /v1/metrics |
| M1.11 | the three content_availability states and reasons are not asserted on run detail |
| M1.12 | imported tool path, tokens and source/import id are not compared with the legacy rows |
| M1.14 | live graph and overview totals are not re-read after a late span |
| M2.01 | retry node end_ns in the platform graph is not asserted |
| M2.05 | distinct contains/retry_of/observed_before edge types with provenance are not asserted on a platform graph |
| M2.06 | no test that a draft from an overlapping variant generates no parallel branch |
| M2.11 | same shape with and without a root end not shown to stay apart |
| M2.12 | aggregate transitions API fields (occurrences, supporting_runs, sample_runs, note) are not tested |
| M3.01 | completion criteria, exclusions, examples and starting-condition schema are not round-tripped through the family API |
| M3.02 | rule method, suggestion method/priority and unclassified fallback are not asserted |
| M3.03 | optional tags excluded from family totals is not tested |
| M3.04 | same entry text with different paths not shown to get the same family; router declining on unknown eligibility fact not asserted at service level |
| M3.06 | no-content-mode run search by tool name is not asserted |
| M3.08 | app-reported status stored apart from evaluation result with versions not asserted; no model-assisted evaluation case |
| M3.09 | no infeasible request where a correct no-match evaluates pass |
| M3.13 | run tool_attempts for a retried tool is not asserted |
| M3.14 | absence of p95/savings text on low-n compare/variant pages is not asserted |
| M3.15 | sampling-weighted estimates are handled only by the legacy pipeline; the platform has no sampled-span labelling |
| M3.16 | overview = family = comparison = export totals under one filtered snapshot is not asserted |
| M4.01 | imports are not run with sockets blocked in an empty directory |
| M4.02 | no OpenAPI-vs-docs DTO check |
| M4.04 | hostile tool name in the live console, oversized import 413 and injection through q/condition are not tested |
| M4.05 | SSE reset on an expired cursor and selection surviving a refresh are not asserted |
| M4.07 | overview coverage figures and active control status are not asserted |
| M4.08 | each filter and sort is not exercised with ordering assertions |
| M4.09 | run timeline, initial facts, gate decisions and original spans tabs are not opened and asserted |
| M4.10 | session page listing two tasks with separate outcomes is not asserted |
| M4.11 | browser cancel of a slow message and new-session id are not asserted |
| M4.12 | accepted/committed counters, oversize import error and the test-connection button are not asserted in the UI |
| M4.13 | settings and exec_variant values are not compared across restart; saved URL reopening the same view not asserted |
| M5.01 | family definition edit, move-tasks preview/confirm, unclassified view and version table are not driven in the browser |
| M5.02 | tool/execution view toggle, map edges with run links and example links are not asserted in the browser |
| M5.03 | variant page graph, coverage/metrics/deployment sections, member-run links and share link reload are not asserted |
| M5.04 | baseline select, 4-variant render and 1/5 rejection are not asserted |
| M5.05 | zoom/fit/reset/fullscreen controls and edge provenance in the drawer are not asserted |
| M5.07 | no loading-state assertion; empty/failed states asserted only on compare and runs |
| M5.08 | tests/browser/explore.py (clicks every control) is neither run in acceptance nor mapped |
| M5.09 | the mapped first-paint test checks the legacy static dashboard; the live console theme (aelio.theme) first paint and contrast are not asserted |
| M5.10 | dialog bounds at 768/390 px, table action reachability and the graph's accessible table are not asserted |
| M5.11 | focus return after Escape, reduced motion and aria-live announcements are not asserted |
| M5.12 | a saved variant link reloaded after new ingest is not asserted to keep the same id and members |
| M6.02 | one-worker concurrency and the full job state set (including interrupted after restart) are not asserted |
| M6.03 | cancelling an experiment is not shown to avoid double-counted cost |
| M6.04 | cost totals per arm and per-case baseline/candidate differences are not asserted |
| M6.05 | experiment Cancel, Export and failure inspection are not driven in the UI |
| M6.07 | totals over all cases including failed ones, router/fallback cost and per-task vs per-run fields are not asserted |
| M6.08 | fixture label on overview/compare/variant/run pages and absence of savings claims are not asserted |
| M6.09 | mapped tests exercise the legacy preview module; affected_calls and potential disruption in the live policy card are not asserted |
| M7.03 | draft source variant/snapshot provenance and no activation after drafting are not asserted |
| M7.05 | the route span's aelio.route.overhead_ms and non-reuse of earlier task facts are not asserted |
| M7.10 | carried results, ops and remaining budget handed to the fallback agent are not asserted |
| M7.14 | activation scope is always taken from the review (callers cannot widen it), but no test requests a wider scope; a passing evaluation creating no activation is not asserted |
| M7.16 | rule editing, invalid-rule field errors and disabling are not driven in the browser |
| M8.01 | Settings 'Rebuild derived views' job and the effect of every editable setting are not asserted |
| M8.02 | demo seed, demo benchmark and start.sh --no-open are not run in the wheel smoke; the smoke installs with constraints-acceptance.txt, not the documented constraints.txt |
| M8.04 | verify is not run with non-loopback sockets blocked |
| M8.05 | no aelio ingest smoke run |
| M8.06 | restart on the same port after SIGTERM and an in-flight job recorded interrupted after SIGTERM are not tested |
| M8.11 | no inspected screenshots of overview, runs list, families, policies, settings, connections or playground, and none of an error state |
| M8.12 | no CLI case where a check fails and the exit code is 1 |
| M8.14 | the walkthrough runs in-process from the checkout and uses raw API calls in places; it is not run against an installed wheel through the UI only |
| R0.01 | out/workspace (the user's console workspace) was upgraded from schema 3 to 9 by a restart before the backup-on-open fix existed; this overwrote user work without a backup and is recorded as an open R0 violation |
| R0.03 | repair rows list ID, status and evidence only; affected original IDs, code paths, exact commands and per-ID limitations are not tabulated |
| R0.05 | the inventory is grouped (9 rows); activations, pause/rollback, assignments, policies, human evaluations, maintenance and checkpoint continuation are not itemised, persisted JSON references are not listed, and routes are not classified repeatable vs reservation |
| R0.06 | the user workspace upgrade without backup (see R0.01) is an open violation of 'do not overwrite user material' |
| R1.01 | no assertion that serial runs carry no invented consumes edge |
| R1.06 | no test that an unresolved identity cannot start a qualifying experiment or activation, or that repeated calls return the same unresolved id |
| R1.10 | deployment intersection is tested only with a non-existent deployment; missing-fact negation is not exercised through /api/v1/runs |
| R2.02 | stored evaluator_version and source catalog/world version on the evaluation row are not asserted |
| R2.04 | aggregates and denominators are not checked for unknown cases being kept out of passes |
| R2.05 | no case with correct hidden JSON but tampered visible text blocked by the gate; coverage in variant ranking and exports not asserted |
| R3.02 | no cross-process handler counter (thread-level only) |
| R3.04 | audit row tied to the operation and handler-call count for a real job kind are not asserted |
| R3.05 | after a 202 completes, live_tasks terminal status and the session's user/agent messages are not asserted |
| R3.07 | receipt task_id, resource, schema_version, argument_hash, transport/business outcome, downstream key and a started row before return are not all asserted |
| R3.08 | the shipped fixture refund is NOT one transaction with its receipt: the guarantee is a durable UNIQUE idempotency record in the effect store plus reconciliation (plan section 14.2 alternative, documented in docs/contracts.md); the requirement text as written is not met |
| R3.09 | no same-key duplicate activation test; no subprocess crash at reservation or before response |
| R3.10 | purge is not tested against pending/uncertain operations or reusable write receipts |
| R4.02 | revision increments, persisted facts, resume target, receipt refs and budget in the checkpoint are not all asserted |
| R4.06 | no stale or incompatible checkpoint is rejected after a restart |
| R4.07 | no uncertain-write checkpoint (reconcile=None) asserted to keep no fabricated output |
| R4.08 | expiry is tested in one process only, not across a restart |
| R4.10 | max_model_calls and max_fallbacks limits are not tested; failed-attempt usage in task totals not asserted |
| R4.11 | no case with a deadline shorter than the node timeout |
| R4.12 | no cancellation during a running tool asserting no further dispatch |
| R4.13 | late prerequisite success not shown to leave the refund blocked; shutdown with a hung tool not bounded in a test |
| R4.15 | descriptor endpoint is not compared with validator/runtime node types; single on_error routing on branch failure not counted |
| R4.16 | no sibling-branch-before-join or nested ref validator case; no mid-parallel kill/resume; answer text not shown unable to forge facts |
