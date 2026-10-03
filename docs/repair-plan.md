# Aelio Run 2 — repair and completion implementation plan

**Next execution entry point (2026-10-03): [final-completion-handoff.md](final-completion-handoff.md).** It carries the independent Run 2 findings, remaining acceptance gaps, implementation order and final tests. The specification below remains the underlying repair contract; its initial-status statements describe the original assignment.

Date: 2026-10-02. Status: implementation specification, **not completed repairs**.

## 0. Run 2 entry point and document authority

Start with [repair-agent-handoff.md](repair-agent-handoff.md), execute this plan, and record each result in [repair-checklist.md](repair-checklist.md) and [REPAIR-REPORT.md](REPAIR-REPORT.md). Sections 3–13 define the repairs; sections 14–17 below supply implementation boundaries, test fixtures, execution commands and final acceptance accounting. The report is initially an unfilled implementation ledger, not a claim that Run 2 has begun or passed.

This lowercase file is the **current Run 2 implementation contract**. [REPAIR-PLAN.md](REPAIR-PLAN.md) is a preserved alternative draft, not a second execution sequence. Its conflicting directions are superseded as follows:

| Conflicting draft instruction | Run 2 decision |
| --- | --- |
| Sign off a repair release while mandatory completion work remains | R0–R9 and all original mandatory requirements must pass before full sign-off. Intermediate milestones are progress only. |
| Automatically stage/commit every untracked file and require an unchanged historical inventory | Preserve and inventory current work; never blanket-stage user material. A commit is not a prerequisite to repair. Record a content manifest when the tree is uncommitted. |
| Keep regressions green using `xfail` | Record actual failing-before assertions, then passing-after assertions. A mandatory failure, skip or expected failure cannot satisfy a stage or release gate. |
| Implement revision-number temporal queries as the snapshot design | Use the materialized immutable snapshot contract in R6. A historical `rev-N` without retained evidence is explicitly unavailable. |
| Fall back from required task/resource identity to session-only authorization | Unknown required task/resource scope cannot satisfy the protected prerequisite. Legacy weaker rules are separately labeled compatibility behavior. |
| Treat a future timeout as cancellation of its running thread | Apply R4's bounded execution and uncertain-effect contract, including process isolation when required by the local tool capability. |
| Treat omitted retry policy as zero everywhere | Omitted node policy inherits the documented registry default; explicit zero always means one attempt, bounded by shared budgets. |

The original [end-to-end-build-plan.md](end-to-end-build-plan.md) and [execution-checklist.md](execution-checklist.md) remain the product contract outside these explicit repair refinements. Historical implementation prose and old checkmarks do not override a reproduced failure. Later direct user instructions still take precedence.

### Starting evidence, not new acceptance

During the context review immediately before this handoff, both existing audit scripts were rerun in temporary fixture workspaces. They still produced the serial-order and repeated-label topology collisions, false visible-answer pass, failed/wrong-order MCP authorization, observe-mode filtering, duplicate idempotent execution, incorrect condition filters, current-data snapshot response, repeated waiting state, ignored timeout and extra zero-policy retry. This is current counterexample evidence; the **659-test count remains the historical audit run**, not a fresh full-suite result. F10 is an inspected authoring gap and F11 an inspected route/coverage error; do not describe all eleven as runtime reproductions from those two scripts.

This plan closes the eleven findings in [IMPLEMENTATION-AUDIT.md](IMPLEMENTATION-AUDIT.md), the four disclosed omissions, and the missing frontend interactions. It supplements [end-to-end-build-plan.md](end-to-end-build-plan.md); the original product scope and [execution-checklist.md](execution-checklist.md) remain required. Execute with [repair-checklist.md](repair-checklist.md) and [repair-agent-handoff.md](repair-agent-handoff.md).

The earlier root documents [aelio-spec.md](../aelio-spec.md) and [aelio-build-plan.md](../aelio-build-plan.md) supply legacy context. The later user-requested end-to-end plan and this repair contract govern this assignment where they supersede the September scope, schedule or abstraction: detailed execution identity retains retries/model turns, while collapsed tool strategies are separate; the unified console and workflow interpreter are required now. Do not use an older document's “canonical” label to remove the later authorized scope. Preserve useful legacy behavior and tests explicitly.

## 1. Outcome and fixed decisions

The release must let a user trust the complete chain: recorded execution → distinct variants → comparable starting conditions → evaluated visible answers → reproducible experiment → bounded workflow → scoped enforcement → inspectable fallback and rollback. A cheaper path with incorrect answers, unknown coverage, or different inputs cannot be presented as the best path.

Repair the current Python/FastAPI/SQLite/Parquet application and ES-module frontend. Preserve the existing legacy interfaces and sound implementations. Do not replace the frontend framework, graph engine, storage architecture, or provider SDK as a shortcut. Proposed new modules, tables, endpoints and test filenames below are deliverables, not claims that they already exist. Adapt names to repository conventions while preserving these contracts and documenting any mapping.

The deterministic shop application remains the mandatory, no-key acceptance environment. Real-provider evaluation is optional M6.10 and must be reported separately. Implement real semantic-search backend integration, but never start paid indexing merely because a page is opened or a provider key exists. No deployment or real customer mutation is required to prove this release.

The audit established **659 passing tests, including one collected browser test**, despite the reproduced defects. This is historical baseline evidence, not release acceptance. Audit artifacts live in ignored `out/audit-2026-10-02/`; promote counterexamples into maintained tests and fixtures so another checkout does not depend on that directory.

## 2. Work order and dependency gates

| Stage | Deliverable | Dependencies | Exit evidence |
| --- | --- | --- | --- |
| R0 | Baseline, failing regressions, contract/evidence ledger | None | Reproductions assert the actual defects; user work preserved |
| R1 | Correct execution identity and typed condition filters | R0 | F01/F07 regressions and derived-data migration pass |
| R2 | Grounded visible output and honest evaluation coverage | R0 | F02 adversarial answer tests pass |
| R3 | Atomic operations and execution receipts | R0 | F04 concurrency/crash tests pass |
| R4 | Durable resume and enforced execution budgets | R2, R3 | F05/F06 and restart tests pass |
| R5 | Shared scoped gate semantics and transparent observation | R3, R4 receipt contracts | F03/F09 MCP and direct-dispatch tests pass |
| R6 | Immutable comparison snapshots and evidence invalidation | R1, R2, R3 | F08 pagination, late-data and promotion tests pass |
| R7 | Unified framework adapters and retained-content search | R1; R6 for saved search views | Adapter/privacy/search tests pass |
| R8 | Complete forms, comparison actions, large-graph handling, browser coverage | R4, R6, R7 | F10/F11 and populated browser journeys pass |
| R9 | Integrated migration, packaging, verification and acceptance | All above | Both checklists and U01–U20 have current evidence |

This is an execution order, not a reason to defer all integration until R9. Keep a working vertical slice after each stage. Do not approve new workflow promotion using legacy fingerprint/evaluator evidence while those contracts are being replaced. Migrate activation eligibility explicitly; do not silently keep calling invalidated evidence current.

## 3. R0 — Establish a reliable starting point

Inspect applicable instructions, current code and `git status`, including untracked files. Most of the implementation is untracked; `git diff` alone misses it. Preserve `Aelio Findings — Documentation.md`, existing workspaces, local configuration, telemetry and generated user material. Work on disposable copied/temporary workspaces for tests and migration drills.

Create `docs/REPAIR-REPORT.md` at implementation start. For each repair checklist ID, record status, affected original checklist IDs, code paths, test node IDs, exact commands, artifact paths and remaining limitations. Keep the original audit and historical implementation report intact; append a dated supersession link to the latter when appropriate. Do not rewrite the historical audit to make findings disappear.

Turn both audit reproduction scripts into proper regression tests. Record their failing assertions before the fixes. A probe that prints a defect and exits zero is not a passing regression. If generated scripts are absent, reconstruct the small counterexamples from the audit and sections below. Use independent expected values, dispatch counters and persisted records, rather than asserting a function returns the same value as another call to itself.

Inventory all routes that mutate state, all dispatch entry points, all persisted evidence references and every place a run/task/job becomes terminal. This inventory must include API helper `idem`, playground messages, jobs, workflow/experiment creation, evaluations, activations, pause/rollback, assignments, policies, import/index jobs, and checkpoint continuation. Distinguish safely repeatable updates from effects that need a durable operation reservation.

## 4. R1 — Correct graph identity and starting conditions

### 4.1 F01: make the equivalence contract explicit

Primary files: `aelio/evgraph.py`, `assembly.py`, `analytics.py`, `catalog.py`, `migrate.py`; graph/variant API and consumers.

Define two independently versioned identities:

- **Execution variant** includes semantic model/tool nodes, attempts and outcomes according to the existing detailed-view contract, dispatch batches, edge types and execution-order relations. Proven serial A→B differs from B→A. Serial differs from parallel and from unknown scheduling. Changing only timestamps, trace/span IDs, product values or arrival order does not change identity.
- **Tool strategy** deliberately abstracts the documented model/scheduling details. It has its own version and explanation. A strategy match never establishes identical execution or safe concurrency.

Retain tool-to-tool `observed_before` relations required to distinguish serial execution. Do not introduce an ordering solely because unrelated parallel callbacks arrived in a particular order. Keep temporal evidence distinct from data dependency: observed serial execution does not prove B consumes A. Preserve provenance and unknowns; do not label missing dependency evidence as independence.

Replace multiset-only refinement as the final identity algorithm. Use the existing refinement as a fast partition step, then bounded exact canonical labeling for tied partitions: individualize tied nodes, refine, explore candidate permutations, and choose the lexicographically minimum serialization of node labels plus the full typed directed edge relation and batch membership. IDs and input values must not break ties. Preserve edge multiplicity if meaningful in the schema. Symmetry pruning is allowed only when correctness is maintained.

Use a deterministic search-state limit so results do not depend on machine speed. Default to 50,000 search states, documented/configurable; retain a separate operational deadline. On exhaustion, return `identity_status=unresolved`, reason and a run-scoped identity. Never merge unresolved graphs merely because their approximate hashes match. Exclude unresolved groups from definitive variant rankings and promotion. Small supported fixture graphs must resolve. Validate malformed/cyclic evidence explicitly; do not silently erase troublesome edges to make it a DAG.

Introduce a new fingerprint contract version, e.g. `exv3`/`tsv3`. Store algorithm version, exact canonical representation/digest, resolution status and source run revision. Where digests coincide, compare canonical representations before treating them as identical. Stable ID behavior must hold across input permutation and process restart.

### 4.2 Migration of derived identity

Add a versioned derived-index generation rather than overwriting old IDs in place. Recompute from retained canonical events, persist old→new mappings, verify counts/references, then atomically change the active generation. Resume an interrupted rebuild or discard its uncommitted generation; rerunning must not duplicate records.

An old variant may split into several new variants. Store one-to-many aliases with source run membership. A legacy URL must return a split explanation and candidate links; never arbitrarily redirect to one child. Retain source graph revisions for existing workflows and experiment reports. Mark their evidence stale for new promotion until re-evaluated under current contracts. Do not reinterpret historical snapshots using the new graph silently. Runs whose retained evidence cannot support reconstruction remain explicitly unresolved.

### 4.3 F07: typed condition matching

Implement a shared typed filter parser using the declared fact schema. Bind scalar parameters as matching SQLite values or extract both sides consistently. Distinguish JSON boolean, number and string; `true`, `1` and `"true"` must not become interchangeable by accident. Use `json_type` where needed. Reject unknown fields/operators or malformed values with field-level 422 errors. Parameterize values and allowlist paths.

For this release, absent and explicit-null facts are both unknown for eligibility; `known=false` matches both, while `known=true` requires a non-null typed value. Unknown comparisons yield unknown, including under negation, and do not satisfy eligibility. If the UI needs an explicit-null diagnostic, provide a separate presence/type filter rather than changing eligibility semantics. Use the same typed semantics in family cohorts, comparisons, eligibility and policy conditions, with each surface's appropriate fact namespace.

### Required tests

Proposed `tests/test_variant_identity.py` and `tests/test_condition_filters.py`:

1. Same-batch serial A→B and B→A yield different execution IDs and correctly ordered previews; deliberate strategy abstraction is tested separately.
2. The audit's repeated-label pair differs: sources s0..s3 and targets t0..t3 with edges s_i→t_i,t_(i+1 mod 4), versus two disconnected K2,2 components. Test exact graph structure, not only labels.
3. Permuted IDs, event order and equal timestamps leave an equivalent graph unchanged; changed dependency type, model-turn boundaries, retry structure and scheduling produce the specified distinction.
4. Use a small brute-force canonicalization oracle on bounded generated graphs (up to six nodes) to check equivalence/non-equivalence, in addition to the audit pair. Test deterministic unresolved behavior at the search limit and no false merging.
5. Migration split aliases, historical links, interrupted rebuild, repeat rebuild and unreadable/missing source evidence.
6. Service and HTTP tests for true/false, strings, numeric zero, empty string, missing/null, invalid types, `known`, negation and combined family/deployment filters. The audit's `budget_known=true` and `locale=en-US` each return the matching run.

## 5. R2 — Evaluate the answer the user actually sees

Primary files: `aelio/outcomes.py`, `providers.py`, `demo/agent.py`, `runtime.py`, recommendation schemas, result rendering and experiment report/UI.

Choose a single safe demo contract: models may select/rank product IDs and produce allowed structured selections; the application validates selections against the current tool results and deterministically renders all displayed factual prose from validated fields. Model-generated factual prose must not be passed through as the verified answer. Support product names, prices/currency, availability, supported attributes and the no-match answer through the renderer. Explanations must be composed from validated predicates; do not introduce arbitrary free text as a loophole.

Store renderer version, rendered output hash, structured result hash, evaluator version, relevant catalog/tool-result version and coverage. At evaluation, verify that the actual delivered text matches the canonical rendering before issuing a factual pass. Never replace the evaluated text with regenerated correct text and pretend the delivered text was correct. If stored content has been removed/redacted, report the present re-evaluation as unknown; a prior immutable evaluation can remain historical evidence with its original scope and timestamp.

For imported arbitrary prose, structured-claim validation covers only structured claims. Report separate structured validity and visible-answer coverage (`verified`, `partial`, `unknown`, `failed`). Unchecked external prose cannot receive “every displayed claim matches the catalog.” An overall fully grounded success requires complete required coverage. Preserve raw completion status separately from evaluated success. Unknown must not count as pass or disappear from denominators.

Bump output/evaluator/prompt contracts when their semantics change; keep compatibility readers for old records. Historical scores remain labeled with their versions and no longer qualify current activation automatically. Recompute only where retained evidence supports it. Update the evaluator explanation, task view, experiment gates, export and ranker together.

### Required tests

Proposed `tests/test_visible_answer_evaluation.py`: fabricated $1 price; lifetime warranty; unavailable item described as available; wrong currency/product/name; a false no-match claim; empty/missing claims; valid structured claims paired with modified visible text; malicious provider output; redacted/missing output; and a valid canonical response. Test both demo and injected provider paths through the actual API/UI result. Assert that failed/unknown coverage blocks promotion even if the cheaper variant's tool outputs and hidden JSON look correct.

## 6. R3 — Reserve logical operations before dispatch

Primary files: `aelio/services.py`, `api/__init__.py`, `jobs.py`, `catalog.py`; proposed shared `aelio/operations.py`.

### 6.1 Atomic operation contract (F04)

Create a durable operation record with a unique `(workspace, operation_scope, idempotency_key)` constraint. Store canonical request hash, operation ID, state, response/status or error, reserved entity IDs, timestamps, claim/fencing token and recovery metadata. Scope includes the action/target and principal where authentication exists. Do not add a new authentication system to this local release. Request hashes include behavior-affecting inputs and defaults; exclude transport-only request IDs and timestamps.

In one short transaction, attempt the claim and reserve any task/run/job IDs. The winning caller owns dispatch. On conflict, compare request hashes: same request returns the existing operation, different request returns 409 `idempotency_conflict`. Never execute after losing `INSERT ... ON CONFLICT`. Use transaction/CAS semantics across connections and processes; a Python lock alone is insufficient. Do not hold a database transaction during a provider/tool call.

Responses: a bounded wait may return the completed original response; otherwise return 202 with the same operation ID, state and polling URL. Add `GET /api/v1/operations/{id}`. A replay after completion returns the original entity/result without a new run. The browser retains the key across network retries and polling; a genuinely new user action gets a new key. CSRF/validation still applies before dispatch.

Implement states `pending → running → succeeded|failed|interrupted|uncertain`. State transitions use the current fencing token. A worker that lost ownership cannot publish a terminal result or authorize downstream work. Recovery can requeue safely undispatched or explicitly replay-safe work; lease expiration alone does not authorize repeating an uncertain external effect. Pending operations must not remain stuck forever without an observable recovery state.

For local metadata-only mutations, combine mutation, audit event and operation completion in one database transaction. For jobs, atomically create the operation/job and claim job execution; duplicate scheduling cannot run the handler twice. For playground requests that outlive the HTTP wait, the worker must still finalize live task/run records, messages, receipts and the operation; response timeout is not cancellation.

### 6.2 Durable dispatch receipts

Share receipts across runtime and MCP policy evaluation. A receipt identifies logical execution/node/attempt, operation ID, tool/schema, task, resource, argument hash, dispatch status, transport outcome, business outcome, result reference/hash, timestamps and downstream idempotency key. Only a verified successful receipt can establish a prerequisite fact.

Persist intent before dispatch and outcome after dispatch. An external write can succeed before its receipt is committed; represent this as `uncertain` after a crash. Reconcile through the tool's idempotency key or explicit status lookup if supported. Otherwise require an explicit resolution and stop dependent effects. Never promise exactly-once external behavior without an external contract that makes it possible. A local fixture side effect can and should be committed atomically with its receipt in the same store.

Key/receipt retention must outlive retry and recovery windows. Do not purge an in-flight key or reusable write receipt and then accept a duplicate as new work. Document expiry/reuse behavior in operations documentation.

### Required tests

Proposed `tests/test_atomic_operations.py`: barrier-synchronized identical requests over separate service/DB connections and actual HTTP; same key/different body; response lost after commit; in-progress replay; two job workers; duplicate activation; and a local side-effect counter that remains exactly one. Add process tests for crash after reservation, after dispatch and before response. Verify stable task/run/operation IDs, one audit mutation, fenced late completion, and an uncertain external fixture that is not blindly repeated. Avoid relying on sleeps to create the race.

## 7. R4 — Durable workflow execution and real limits

Primary files: `aelio/runtime.py`, `control.py`, `tools.py`, `providers.py`, `workflows.py`, `services.py`, `jobs.py`, `catalog.py` and task/playground UI.

### 7.1 F06 and M7.11: resume a pinned execution

Introduce a stable workflow execution ID distinct from task ID and run ID. A task route pins workflow ID/version/content hash, activation and compatibility versions. A continuation produces a new run linked to the same execution/task; it does not re-evaluate routing or start a new workflow at `start`.

Persist a revisioned checkpoint containing execution state, resume node, per-node state, actual allowed node outputs or durable references, input facts and provenance, receipt references, pending clarification schema, budget consumed/remaining, and relevant versions. Storing only output names is insufficient. Suggested node states are `pending`, `running`, `succeeded`, `failed`, `skipped`, `uncertain`; execution states are `running`, `waiting_input`, `completed`, `failed`, `cancelled`, `interrupted`, `uncertain`.

Checkpoint after durable node outcomes and before exposing a wait to the client. Use an expected revision and transactional claim/fence so only one continuation can resume a waiting execution. Reuse the existing playground message endpoint with explicit task/execution identity and revision; auto-resolve an active task only when unambiguous. An unrelated request starts a separate task. Duplicate clarification submission with the same key replays the original continuation. Two different simultaneous answers cannot both advance the checkpoint: return a revision conflict for the loser.

Validate input against the wait node's requested fields; missing/invalid input remains waiting with field errors. On valid input, merge allowed new facts, continue at `resume`, and preserve completed work. Do not grant policy prerequisites from user-supplied claims. A workflow version activated while the user was answering affects new tasks only.

Make restart recovery automatic for supported read-only checkpoints. Reconstruct the ready set and completed dependencies, reconcile receipts, enforce freshness/compatibility and resume. If an in-flight read has no result and is explicitly replay-safe, redispatch under the remaining budget. Never redispatch completed work unnecessarily. External uncertain writes follow R3 reconciliation. A checkpoint that lacks required retained data cannot be guessed back into existence: show interruption/recovery reason and use a declared safe fallback only if its preconditions hold.

Operational checkpoint storage is a separately declared retention purpose. Default checkpoints store only required allowlisted demo data; confidential inputs/results are not silently retained because the runtime wants to resume. Record expiry. Under a policy that disallows a necessary value, either retain an approved opaque reference or mark the checkpoint non-resumable. Test both the supported durable mode and the explicit limitation. Old checkpoints containing only names migrate to `interrupted` with a legacy-format reason, never pretend to be resumable.

### 7.2 F05: budget enforcement at every boundary

Implement a shared `ExecutionBudget` with cancellation signal, absolute monotonic deadline for an active segment, atomic reservations for model calls/tool attempts/fallbacks, and persisted consumed limits. Node retries default to the registry policy when omitted; explicit `retry.max=0` means one attempt. Effective retries are bounded by node setting, registry maximum, retryable error class and remaining budget. Side-effecting retries additionally require a valid idempotent/reconciliation contract.

Reserve before dispatch, including parallel branches, retries and fallback. Count every actual attempt and all fallback usage. Do not let several branches see the same remaining slot and each consume it. Reserve conservatively for tokens/cost where an upper bound exists; if cost is unknown, report unknown and decline a hard monetary guarantee. Provider-side output limits and timeouts must be passed to supported adapters; unsupported hard-limit capabilities must be exposed honestly.

Effective timeout is the minimum of tool/provider timeout, optional node timeout and remaining workflow deadline. Bound parallel joins, provider requests and fallback by the same remaining deadline. A deadline that is already exhausted does not authorize one last fallback call. Timeout, cancellation, transient failure, policy block and uncertain effect are distinct outcomes. Late output cannot satisfy a join, write over a terminal checkpoint or establish an authorization fact.

Use cooperative cancellation for adapters that support it. Do not claim that timing out a `Future` kills its thread. For non-cooperative local tools requiring a hard stop, use a bounded process worker with serializable inputs/results; keep receipt persistence and demo mutations in the parent through an explicit protocol. Reject unsupported tool configurations that advertise hard cancellation without an implementation. Bound worker count, queueing, orphan handling and shutdown time. A timed-out remote request may still have taken effect and must follow the uncertain-result rules.

Define wait time explicitly: `deadline_ms` measures active execution time and pauses while awaiting the user. Persist consumed active time and add a separate configurable clarification expiry (default 24 hours). Persist the wall-clock deadline for an active segment before dispatch; on process recovery conservatively consume downtime from that active segment, then derive a fresh monotonic deadline from remaining time. Never persist a monotonic clock value for reuse after restart. Clock anomalies must not increase the remaining budget. UI labels distinguish active deadline and clarification expiry.

### Required tests

Proposed `tests/test_workflow_resume.py`, `tests/test_execution_limits.py` and additions to `tests/test_durability.py`:

- Audit's ask/wait/done flow completes the same task on the second message; resume references a saved output from an earlier tool; completed tool dispatch count remains one.
- Identical clarification retries, conflicting simultaneous answers, invalid answers, unrelated tasks, changed active version, expiry and retention-blocked state.
- Kill a subprocess at checkpoint boundaries and restart with the same workspace: before wait response, while waiting, after answer claim, after read completion, during parallel work and after a side effect. Verify identities, receipts and outcomes, not just that the server restarted.
- Explicit zero retries, omitted retry setting, allowed bounded retry, non-retryable failure and exhausted shared budget.
- Hanging tool/provider, timed-out parallel branch, late success, cancellation, shutdown and fallback with exhausted budget. Use injected clocks/barriers for exact assertions and one generous wall-clock subprocess bound to catch actual hangs; do not use a 1 ms scheduling expectation as a reliable test.
- Parallel branches cannot exceed a one-call budget; uncertain writes do not repeat; failures and fallback remain included in task totals.

## 8. R5 — MCP and platform enforcement share the same facts

Primary files: `aelio_gate/server.py`, `aelio_gate/gate.py`, `aelio/control.py`, policy schemas, MCP examples and Connections/Policies UI.

### 8.1 F03: successful prerequisites are scoped evidence

Extract a pure policy decision core (or equivalent shared interface) used by the platform dispatcher and MCP adapter. Share fact/receipt predicates and three-valued condition semantics, not just similar test names. Keep legacy configuration readable through an explicit compatibility translation; identify unsupported stronger guarantees rather than silently interpreting session-order rules as verified authorization.

MCP tool completion establishes a fact only when the RPC succeeded, the result is not `isError: true`, and a configured business-success predicate passes. Define allowlisted JSON field selectors and typed predicates for structured output. An empty result, malformed result or prose saying “verified” does not grant permission. Do not use an LLM to turn arbitrary tool prose into an authorization decision.

Derive task/run/session from explicit metadata and bind the resource from a declared tool-argument mapping. Store the verification receipt with task, resource, rule/schema version, timestamp, TTL and consumption/reuse policy. Normalize resource IDs using declared types; do not let a missing value act as a wildcard. Refund order B must not use a receipt for order A, nor may a different task use the previous task's receipt. Missing required scope is unknown and blocks the enforcing protected action with an actionable reason. An unprotected action need not become blocked by an unrelated rule.

Use a durable fact/receipt store where the integration promises restart continuity. Do not keep a second session-only in-memory authority that bypasses the common rules. Revocation, expiry, incompatible schema and uncertain tool completion invalidate reuse. Correlate gate decisions and receipts to platform run evidence where IDs exist, otherwise mark correlation unavailable.

### 8.2 F09: observation cannot modify the offered behavior

In observe mode, forward the full upstream `tools/list` result, including ordering, schemas, metadata and pagination tokens. Compute `would_withhold` separately for telemetry; do not edit the inventory. Forward valid tool calls regardless of the policy's would-block decision. Protocol validation and actual upstream transport failures remain protocol/transport behavior, not policy enforcement.

In enforce mode, filter inventory as configured and always re-check direct `tools/call`, since an agent can call a known tool without listing it. Record which mode actually acted and why. Failed prerequisites must not become successful facts in either mode. UI previews distinguish historical simulations from decisions made during dispatch.

### Required tests

Proposed `tests/test_gate_scope.py` and `tests/test_mcp_policy_integration.py`: real fake-upstream list-then-call round trip in observe/enforce; direct call without listing; `isError`; RPC error; transport success/business false; missing predicate; malformed result; wrong order; wrong task; expired/revoked receipt; missing identity; restart; and a successful same-task/same-resource prerequisite. Compare upstream/downstream semantic inventory exactly in observe mode and assert actual dispatch counters, not only verdict text. Run the same policy vectors through the platform and MCP adapters and require equivalent decisions.

## 9. R6 — Frozen comparisons mean frozen evidence

Primary files: `aelio/analytics.py`, `catalog.py`, `services.py`, API comparison/list routes, cursors, exports, experiment/promotion logic and live-refresh helpers.

### 9.1 F08: materialized immutable snapshots

For the local v1 product, implement materialized snapshot manifests rather than reconstructing history from mutable current tables. Add `POST /api/v1/snapshots` with normalized filters, view scope and contract versions; return an opaque `snapshot_id`. A human-readable `rev-N` alone is not proof that an old view is recoverable. Until a supported snapshot exists, reject unrecognized/unavailable requests explicitly; never accept then ignore `snapshot`.

Capture a transactionally consistent published analytics generation. A snapshot contains ordered member run/task revisions, family assignments/versions, evaluation versions/results/coverage, variant identities/graph revision references, usage/pricing versions and the projected metrics/detail data needed by supported views. Versioned graph/detail objects may be referenced if immutable and retained; otherwise materialize the required projection. Never freeze only run IDs while reading current assignments or scores later.

Keep the consistent-read transaction bounded. Copy the required rows into a manifest or staging generation within the consistent view, then publish the completed snapshot atomically. Half-built snapshots are not queryable. Ingestion and assembly must expose a clearly committed generation; a source-batch commit is not automatically an assembled analytics revision.

Every query with a snapshot uses that snapshot's data. Scope mismatch is a 409; malformed/unknown token is an explicit client error; expired/deleted snapshot is 410. Bind cursors to snapshot, filter hash, stable sort and unique tie-breaker. New ingest, late spans, corrected usage, manual family reassignment, evaluation changes and pricing updates must not alter older pages or exports. Do not accept a cursor with a different filter or view.

Saved comparisons and experiment evidence pin snapshots/immutable version references. Live pages explicitly show “new data available” and create a new snapshot on refresh; no automatic refresh may silently change a frozen comparison. Drilldowns inherit snapshot context and identify the historical revision. If the user opts to open current data, label that transition.

Define TTL, disk limits and garbage collection for unpinned snapshots, and retain pinned evidence according to workspace policy. Snapshotting never defeats retention/deletion rules: a removed body must remain unavailable in all views, with an availability reason; frozen aggregate evidence can stay only as policy permits. Remove indexed content and snapshot copies when required. Do not advertise a deleted historical body as retrievable merely because its old hash exists.

### 9.2 Requalification after repairs

Experiments bind dataset/split/world, both executable arms, tool/schema/prompt/workflow/evaluator/fingerprint versions, cohort snapshot and accounting rules. Include failed cases, fallback and unknown coverage in reports. Compare paired cases under the same declared starting conditions. Repaired evaluator and identity versions require new qualifying evidence; an old passing badge is not transferable.

On migration, preserve historical activation/audit records and set affected activations to paused-for-review for new tasks. Show the concrete stale-evidence reason and require a fresh qualifying evaluation through the normal activation UI. Already-running pinned executions follow their recorded version and supported recovery rules; do not silently reroute them mid-task. This applies to the locally authorized demo integration; external deployment changes remain outside this implementation assignment.

### Required tests

Proposed `tests/test_analytics_snapshots.py`: save one-run snapshot, add another run and request the original (still one run); edit a family assignment/evaluation; apply late spans/usage/pricing changes; page forward after insert/delete; reject swapped filters/cursors; retain historical graphs; expire/delete a snapshot; enforce content deletion; restart; and simultaneous ingest during snapshot capture. Assert internally consistent counts, denominators, graph and detail references. Add promotion tests proving stale evaluator/fingerprint evidence cannot authorize a new activation.

## 10. R7 — Finish adapters and content search

### 10.1 M1.09: framework events reach the unified platform

Primary files: `aelio/canonical.py`, `ingest.py`, `otlp.py`, existing legacy normalization modules and `testdata/frameworks/`.

Port/reuse framework field extraction into the canonical adapter boundary, retaining raw span hierarchy/links and source provenance. Do not flatten through a legacy representation that discards model-turn, retry or batch information. Support the supplied OpenInference/LangChain, OpenLLMetry/LangChain and Pydantic AI fixtures through the same HTTP intake→durable parts→assembly→API path used by the console. Record adapter name/version and identity provenance. Explicit application IDs win; missing relationships remain unknown rather than inferred from proximity.

Classify framework-specific content fields before spool/part/log persistence. Apply retention and redaction to vendor message/tool arguments as well as standard fields; normalization must not uncover unredacted content after the privacy boundary. Ensure JSON/protobuf normalization, duplicate delivery, late data, failure/usage and exception semantics remain compatible. Document the tested dialect/fixture versions and behavior for unrecognized fields.

Proposed `tests/test_platform_framework_adapters.py`: golden canonical rows/graphs through the real ingest endpoint for all three supplied fixtures, no regressions in legacy adapters, split/reordered/duplicated batches, explicit ID precedence, unknown evidence, nested sensitive content and retention profiles. Inspect spool, Parquet, SQLite, API and error logs for withheld test markers.

### 10.2 M3.07: retained-content search with honest backend labels

Primary files: existing `aelio/embed.py`, `index.py`, canonical content access, jobs/settings, family/run search API and UI. Reuse `HashingEmbedder` and the real `OpenAIEmbedder` interface; the former is explicitly lexical and **must not be labeled semantic**. This task does not require adding another provider or a new vector database.

Add an explicitly configured platform content index. Default is disabled; offer lexical offline indexing and semantic indexing using the existing real embedding adapter when configured. Validate provider availability before starting; read credentials from the existing environment mechanism, not a UI secret field. An operator explicitly chooses a backend and starts an index job. GET/search/page views never start provider work. The no-key release remains usable with lexical search and clearly unavailable semantic mode.

Index only retained, scrubbed content eligible under the selected retention policy. Each vector/document reference records workspace/source, run/task/event revision, content hash, retention/redaction version, embedding provider/model/dimension, index generation, truncation/coverage and timestamp. Partition incompatible vector spaces; reject dimension/model mismatches. Use bounded batched indexing, cancellation and pre-dispatch budgets; publish a complete index generation atomically and expose partial/building status. Do not mix partially built generations in results.

Add explicit search/index endpoints under `/api/v1/search` and `/api/v1/search/indexes` (or documented repository-equivalent routes). Search returns scored matches, snippet availability, provenance, backend label, index age/coverage and links to evidence. Apply workspace/source/family/condition filters before ranking or with enough candidates to honor the requested filtered top-k; filtering only a small global top-k can hide valid matches. Empty/no-content/unindexed/provider-unavailable states have distinct messages. Semantic similarity is a retrieval hint, never an automatic family truth or policy fact.

Handle reindex, content edits, deletions, retention changes and index-generation snapshots. Delete derived vectors/snippets when their source retention requires removal. Do not send redacted-only records for embedding. A page refresh cannot trigger a paid query embedding without the explicit configured search action and disclosed backend behavior.

Proposed `tests/test_platform_search.py`: injected fixed-vector provider with independently specified paraphrase neighbors; actual query→vector retrieval/filter path; same-model stamps; mismatched dimensions; empty/nonfinite vectors; stale/deleted content; cancellation; restart; explicit indexing only; no egress on page view; retention enforcement; lexical label on hashing. These tests establish integration and retrieval mechanics, not actual model semantic quality. Test the existing real adapter contract with an injected client; report optional live-provider smoke/quality evidence separately, never fabricate it. Update Connections/Settings instructions so a user with configured credentials can actually enable semantic search.

## 11. R8 — Finish the user's inspection and authoring screens

Keep the original screen set, visual language, responsive layout, keyboard access and light/dark themes. These are targeted changes to current screens, not permission to omit other required routes.

### 11.1 F10: complete workflow forms

Primary files: `aelio/web/screens/workflow.js`, `workflows.js`, graph/forms helpers, backend workflow schema/validation. Expose a versioned descriptor endpoint for allowed node types, tool input/output schemas, condition facts/operators, prompt/evaluator versions, fallback adapters and compatibility limits. Frontend and backend must use the same capabilities, not drift through separately hardcoded lists.

Use one draft definition as the source of truth for forms, graph and YAML. A form change updates the draft/YAML; valid YAML updates forms. Invalid YAML retains the last valid draft and displays parse errors without silently overwriting edits. Do not drop unknown fields when switching modes; preserve them with an explicit read-only/unsupported explanation. If the editor cannot represent a definition safely, require a deliberate YAML edit rather than silently producing a lossy form save.

| Editor area/node | Required controls and displayed information |
| --- | --- |
| Workflow | Name, family/version, input/output schema, tool compatibility, start node, active deadline/limits, clarification expiry, eligibility condition builder |
| Tool | Registry tool selector, schema-derived argument fields, literal/reference selector, output schema, retry max including zero, timeout, success/error targets, side-effect/retry capability |
| Model | Supported prompt/version, input bindings, output schema, provider capability/limits and next/error targets |
| Branch | Nested all/any/not typed conditions, true/false/unknown destinations |
| Parallel | Add/remove branch start nodes, join target and compatibility validation |
| Join | Required predecessors, merge/binding behavior supported by the DSL, next/error destinations |
| Validate | Registered evaluator/version, input binding and pass/fail/unknown behavior as supported by the versioned contract |
| Wait input | Requested fields/types, prompt, expiry, resume target and validation feedback |
| Finish | Typed output/result binding and terminal behavior |
| Fallback | Supported adapter, reason, allowed retained bindings and remaining-budget behavior |

Provide add/delete/rename node, set start node, graph selection synchronized with the properties panel, typed reference picker (`input`, dominating predecessor outputs, approved facts), literal JSON/schema editing, and a condition builder. A reference from another branch must be disallowed unless valid after its join. Node deletion/rename shows impacted references; do not silently erase them to make validation pass. Enforce the backend's cycle, reachability, terminal, parallel-write and type constraints with field/node links.

Save draft with expected revision and an idempotency key; changing an immutable validated/published version creates a new draft. Concurrent edits produce a recoverable conflict. Validation applies to the saved content hash, not a previously validated version. Evaluation and activation buttons state why they are disabled when prerequisites are missing. Unsaved edits are not evaluated as though saved. Persist form→save→reload equivalence across restart.

### 11.2 F10/F11: comparison to evaluation

Correct the populated comparison route to `?variants=...` and centralize URL construction. Show selected variant IDs, starting-condition cohort, snapshot, run/task counts, success/failure/unknown denominators, usage coverage, tokens/cost/latency and structural differences. Preserve optional cost unknowns; do not convert them to zero.

Add **Create experiment** with the comparison's family/cohort/snapshot and chosen candidates. Observed variants are evidence, not executable programs: if an arm has no executable workflow, create a draft with unresolved bindings and route the user to the editor. For supported executable workflow/agent arms, prefill exact versions and dataset/split, validate readiness and submit a real job. Explain which steps remain before Run is enabled. Preserve the source comparison link in the experiment and link paired results back to run evidence. Never pretend an arbitrary mined graph can be replayed as a controlled workflow.

### 11.3 M5.06: usable large graphs

Primary files: `aelio/web/graph.js`, graph API, run/variant/family graph screens. For more than 200 operations, initially show at most 200 visible operation/group nodes with a prominent full/visible count and reason. Collapse deterministic model-turn/batch/repeated-sequence groups, then bounded subgraphs as needed. Preserve exact member IDs and boundary-edge mappings; internal errors, blocked nodes, retries and unknown dependencies remain signaled in summaries. Do not fabricate one total serial latency by summing overlapping work.

Expansion replaces a group or opens a bounded subgraph/detail drawer; keep rendering bounded even when the user chooses a huge group. Search for a hidden operation locates its group, expands/reveals it and preserves keyboard focus/deep links. Provide a paginated/virtualized full table and explicit exports: visible-view SVG versus complete graph JSON/data. No collapse alters canonical graph storage, fingerprint or metrics. Cache projection by run revision and view settings, not only run ID.

### 11.4 Evidence and error states throughout the app

Run/task detail: execution variant version/resolution, visible-answer coverage, receipt outcomes, resumed-run links, active/wait/uncertain state, timeout/retry facts and missing retained output reasons.

Family/variant/compare: typed filters, frozen snapshot label, unknown denominators, old-variant split links and source graph availability. Experiments/activation: stale-evidence reasons and exact versions. Policies/Connections: observe versus enforce, would-block counts, missing scope and receipt provenance. Settings: indexing backend/coverage/job/retention controls. Playground: in-progress operation polling, clarification field errors, retry using the same operation, and task versus session identity.

### Required browser tests

Add collected Playwright tests, not just uncollected walkthrough scripts. Populate deterministic fixtures through actual API/runtime paths. Before screenshots, assert selected IDs, real comparison columns, nonempty structural differences and cohort/snapshot labels. Explicitly test the empty comparison separately; an empty-state screen must fail the populated test.

Author a working workflow through form controls without typing YAML: add/change a tool, bind a predecessor output, add a condition, set zero retries, validate, save, reload and execute. Exercise every shipped node form at least through persisted round-trip and targeted validation; use an end-to-end mixed-node fixture for semantics. Test YAML/form synchronization, invalid YAML, rename/delete references, field errors, conflicts, immutable versions and keyboard navigation.

From Compare, create/resolve a candidate and run a held-out experiment; inspect failed criteria, activate eligible fixture scope, ask a clarification, resume, force timeout/fallback and roll back. Cover dark/light desktop and narrow phone layouts, no horizontal page overflow, visible dialogs, focus restoration, graph expand/search/table/export and an explicit network failure/retry. Inspect the saved screenshots. No console errors alone is not acceptance. Browser prerequisite skips must block release sign-off rather than count as passes.

## 12. Shared schema, API and migration rules

Use numbered catalog migrations after the current schema version; do not edit historical migrations to make old workspaces appear current. Update `docs/contracts.md` with each versioned semantic change. At minimum implement:

| Record/contract | New durable information | Readers that must change |
| --- | --- | --- |
| Derived graph generation / variant alias | Algorithm version, canonical status, source revisions, one-to-many mappings | Assembly, variants, URLs, comparisons, workflow sources |
| Evaluation/rendering | Renderer/output/evaluator hashes and versions, coverage, source evidence | Task result, metrics, experiments, promotion |
| Operation / dispatch receipt | Request identity, claim/fence, durable states, scoped outcomes | API, jobs, playground, runtime, gate |
| Workflow execution/checkpoint | Pinned definition, revision, outputs/refs, node states, budget, resume/expiry | Runtime, recovery, task/playground UI |
| Snapshot / immutable objects | Cohort members, projected evidence versions, cursor scope, TTL/pins | Analytics, drilldowns, exports, comparison/evaluation |
| Search generation/document | Retained source revisions, vector stamp, availability, coverage | Index jobs, search, retention/delete |

Inventory and migrate every foreign/reference path, including serialized JSON fields. Use backups and a disposable copy first. Validate event/run/task totals and checksums before and after; changes in derived variant counts are expected and explained. Backfill only derivable facts. Unknown remains unknown. Retention-sensitive output fields cannot be repopulated from invented values.

Update the existing migration CLI with a dry-run plan and explicit derived-rebuild progress; choose a documented resumable rebuild command if schema migration must stay fast. Validate backup restore as well as successful migration. Old binaries must reject newer schemas rather than damage them. Running migrations/rebuilds twice is harmless. Test an interrupted migration and an old workspace containing activations, split variants, historical evaluations and unsupported checkpoints. Do not run destructive restore tests on the user's normal workspace.

For new API contracts keep the existing envelope, error codes, CSRF and scope checks. Document 202 operation polling, 409 key/revision/snapshot conflicts, 410 expired evidence and 422 typed validation. Update `aelio/web/api.js` to preserve retry keys and distinguish pending from success. SSE/live refresh must not mutate frozen views or duplicate terminal notifications.

## 13. R9 — Release validation and completion evidence

### Automated layers

1. Targeted regression tests for every finding and missing feature, with failing-before/passing-after evidence for reproduced defects.
2. Storage/API integration covering independent DB connections, atomic reservations, snapshot consistency, ingest redaction and schema migration.
3. Subprocess crash/restart/cancellation drills proving persisted state, correct resumed execution and no duplicate supported side effect.
4. Collected browser assertions plus inspected screenshots of populated states and real authoring/actions.
5. Full regression suite, clean wheel installation outside the repository, CLI and deterministic `aelio verify`, complete original U01–U20 and repair-specific checks.

Use the existing full-suite command:

```bash
.venv/bin/python -m pytest -o addopts='' -q --tb=short
```

Run focused tests as stages change; run the full suite at integration/release boundaries. Install documented web/provider/browser extras and Chromium in the isolated release environment. Disable user-site and checkout-path leakage for the clean-wheel test. Test packaged HTML/JS/CSS, fixtures, migrations and examples outside the source directory. If the environment blocks sockets/browser execution, record the exact block and arrange a supported rerun; do not remove tests or silently accept skips.

Extend `aelio verify` with actual assertions for the audit counterexamples and integrated user journey. Maintain a fixed manifest of mandatory check IDs; missing, skipped or unknown mandatory checks cause a nonzero exit. `--no-restart` must report an incomplete acceptance result, not a full release pass. Check statuses derive from executed assertions, never Markdown checkboxes. Exercise the verifier with one intentional broken fixture/contract to prove it fails.

Evidence must include suite counts/skips/warnings, exact environment/commands, app revision or source manifest, schema/contract versions, fixtures, checksums, durations, benchmark scale and screenshots. Existing performance thresholds in the original plan remain the release targets. Repeat graph/analytics/index tests at the required scale and record results; a tiny demo does not establish large-graph performance. Document limits encountered instead of hiding work behind an endless spinner.

Recommended artifact layout: `out/repair-acceptance/<run-id>/` with `report.json`, `report.md`, test logs, `screenshots/`, migration/restart evidence and source manifest. Keep deterministic reproductions/assertions in versioned test files even when logs stay ignored. Redact secrets and user content from evidence. `docs/REPAIR-REPORT.md` must remain sufficient to reproduce checks without a private temporary file.

### User acceptance additions

Complete all original U01–U20, plus these repair-focused actions:

| ID | Action | Visible result |
| --- | --- | --- |
| RU01 | Compare reversed serial fixtures and the collision DAG pair | Distinct exact execution variants; abstraction/unknown labels are honest |
| RU02 | Filter by known budget and locale, freeze comparison, ingest more data | Correct cohort; old snapshot unchanged; explicit refresh shows new data |
| RU03 | Open fabricated-answer fixture | Visible criterion fails or is unknown; cannot qualify activation |
| RU04 | Submit the same message concurrently/retry after lost response | One operation/task/run, one effect; pending state is inspectable |
| RU05 | Answer a workflow clarification before and after server restart | Same execution/task resumes with a new run; completed tool work is retained |
| RU06 | Run zero-retry and hanging-tool fixtures | One attempt for zero retries; bounded timeout/fallback and truthful receipt |
| RU07 | Verify the wrong order unsuccessfully, then attempt refund | Enforce blocks; observe preserves tools and records would-block |
| RU08 | Build/edit a workflow through forms and start evaluation from Compare | Saved definition matches controls; actual experiment and linked evidence |
| RU09 | Open a >200-operation run and find a hidden failed node | Collapse disclosed; node reachable; complete table/data export available |
| RU10 | Import each supported framework fixture and query retained content | Unified run graph and honest lexical/semantic/index-coverage labels |
| RU11 | Open migrated old variant/evaluation/activation evidence | Split/stale/unsupported state explained; no silent reassignment or promotion |

### Definition of done

Every mandatory row in both checklists has named passing evidence. Every F01–F11 counterexample is covered by a maintained regression. All four disclosed omissions and the full workflow form/Compare transition are implemented. Packaging, migration/restore, restart, browser and user journeys have passed against the final source state. Optional live checks are separately reported and do not substantiate untested real-world quality/savings claims.

Deliver the final repair report, remaining optional limits, exact install/start commands, console URL and a short first-use walkthrough. Do not declare completion based on a test count, a screenshot collection, “indirect evidence,” or implementation alone. If a mandatory item remains blocked, name its checklist ID and concrete reason and leave the release incomplete.

## 14. Implementation boundaries and durable state

This section makes the cross-cutting work concrete. Names below are proposed interfaces, not a requirement to create a large new framework. Prefer small shared services over parallel implementations in the API, CLI and MCP paths. Define the schemas in R0, add each numbered migration with its owning stage, and integrate each producer and consumer before closing that stage. Do not reserve one migration number for every future feature or edit migrations 1–3 in place.

### 14.1 Code ownership and integration map

| Boundary | Current implementation to inspect | Run 2 implementation responsibility |
| --- | --- | --- |
| Graph identity | `evgraph.build`, `fingerprints`, `_canonical`; `assembly.Assembler.assemble` | Exact bounded canonicalization, explicit unresolved result, versioned publication and split aliases; no approximate equality exposed as exact |
| Cohort conditions | `analytics.Analytics.run_where`, `workflows.evaluate_condition`, family/routing guards | Shared typed AST/parser and truth semantics, with allowlisted SQL compilation and namespace validation |
| Visible output | `outcomes.render`, `claims_for`, `evaluate`; `providers.compose`, runtime/demo result generation, assembly evaluation | One deterministic factual renderer, output/evidence hashes, separate coverage, identical semantics in stored/API/UI answers |
| Logical mutations | `api.build_router.idem`, `services.Services.send_message`, `jobs.JobManager` | Shared durable operation repository; atomic reservation, response replay, polling and recovery before any dispatch |
| Tool execution | `control.Dispatcher.dispatch`, `tools.ToolSpec`, `PolicyGate`; MCP adapter | Explicit dispatch intent/result receipts, safe execution adapter, scoped predicate facts, shared policy vectors |
| Workflow execution | `runtime.Runtime.run_workflow`, `_checkpoint`, `recover_interrupted`, task routing | Persisted execution state machine, continuation claim, budget propagation and restart recovery |
| Workflow language | `workflows.validate`, schemas/template and frontend node forms | One capability descriptor and schema contract; binding dominance, all shipped node semantics, no editor-only features |
| Historical evidence | `analytics`, `catalog`, `assembly`, family assignment, task evaluation, exports | Materialized snapshot service capturing published generations and immutable projections; all historical readers use it |
| Platform ingest/search | `canonical`, `ingest`, `otlp`, legacy `events` adapters, `embed`, `index` | Preserve structure through normalization, redact before persistence, explicit versioned index jobs and filtered retrieval |
| UI and evidence | `web/api.js`, `graph.js`, relevant screens; `tests/browser`, `verify.py` | Pending-operation UX, frozen views, full forms, bounded graph projection, collected behavioral browser tests |

At R0, enumerate actual call sites and record the mapping in the report. A module passing its isolated tests is insufficient if the shipped path still calls the old implementation. Specifically inspect fallback, experiment workers, imports, maintenance, human evaluation, assignments, activation and MCP as independent entry points.

### 14.2 Storage records and transaction boundaries

Use SQLite constraints and compare-and-swap updates to enforce invariants. Store JSON only where the structure is versioned/validated; index fields used for recovery and filtering. Preserve the single application writer-process deployment model. Independent-connection/process tests exercise repository claims and restart ownership; they do not imply support for two live application servers writing the same workspace.

| Logical record | Required keys and contents | Atomicity and indexes |
| --- | --- | --- |
| Operation | ID; scope/key; normalized request hash; state; reserved task/run/job IDs; claim token; timestamps; response HTTP status/body or terminal error; recovery kind | Unique scope/key; claim before work; indexed state/update time; completing metadata mutations and their audit row in one transaction |
| Dispatch attempt | Receipt ID; execution/node/attempt; operation/task/resource; tool/schema; argument hash; effect capability; downstream key; intent/start/end; technical/business result; retained result reference | Unique logical attempt; persisted intent before dispatch; terminal update conditional on owner/state; prerequisite facts refer to a successful receipt |
| Workflow execution | Execution ID; task; workflow version/hash; activation; compatible schemas; lifecycle; current checkpoint revision; original request reference | At most one active execution for a task in this release; route and version pin survive continuation and rollback |
| Checkpoint | Execution/revision; per-node states; ready/waiting nodes; outputs or retained references; receipts; clarification schema/expiry; consumed budgets; active-segment deadline | Immutable revisions or retained prior versions; advance with expected revision and claim; committed wait state before HTTP response |
| Derived identity generation | Generation/version/status; source published generation; canonical result/reference per run revision; old/new membership aliases | Stage completely before publishing active pointer; unique run revision/version; one-to-many alias lookup with membership provenance |
| Evaluation coverage | Evaluation/task/run/result IDs; structured hash; delivered output hash; renderer/evaluator version; source world/evidence; per-criterion validity and visible coverage | Append/supersede only; current evaluation pointer changes atomically; do not invent an old output hash when source was not retained |
| Snapshot | Opaque ID; normalized filter/scope hash; published analytics generation; contract versions; state; pinned/expiry metadata | Publish atomically; immutable ordered member and projection records; unique member ordering; cursor binds scope/version |
| Search generation/document | Generation, backend/model/dimension; source revision/content hash; retention/redaction; vector and snippet references; coverage/build state | Complete-generation publication; indexed source revision/deletion; incompatible dimensions cannot share a query generation |

Maintain explicit enums and allowed transitions in code. Invalid transitions return a typed conflict rather than silently succeeding. A timestamp or expired lease alone cannot decide whether an external side effect happened.

For every dispatch crash window, demonstrate the following:

| Crash point | Expected recovery |
| --- | --- |
| Before operation reservation commits | No work is dispatched; retry may reserve it |
| After reservation, before dispatch intent | Existing operation is recoverable; a competing caller cannot start another logical operation |
| After intent, with no conclusive dispatch outcome | Reconcile or mark uncertain according to tool capability; do not infer failure from the missing response |
| After local atomic effect/receipt commit, before client response | Retry returns the same effect/receipt; fixture counter remains one |
| After remote success, before receipt commit | Use provider/tool idempotency or status reconciliation; otherwise remain uncertain and block dependents |
| After node success, before checkpoint advance | Recover from the retained successful receipt without replaying the effect |
| After checkpoint claim, before clarification response | Resume/recover the same execution and operation; a repeated answer cannot advance twice |

The demo world currently uses a separate store. For the required atomic local write fixture, place the effect and its receipt in one transactionally supported store, or implement and test a durable idempotency record owned by that effect store plus explicit reconciliation. Never describe two independent SQLite commits as atomic. Record which guarantee the shipped example provides.

### 14.3 Public API changes

Preserve current envelopes and CSRF validation. These are additions or deliberate compatibility changes; document final route names in OpenAPI and the report.

| Surface | Required behavior |
| --- | --- |
| Mutating API with `Idempotency-Key` | Validate request, reserve normalized scope/key/hash, then dispatch; return original completed response or 202 with operation ID and polling link; reject different payload with 409 |
| `GET /api/v1/operations/{id}` | State, reserved entity IDs, result/error availability and evidence links; no dispatch on GET |
| Playground continuation | Accept explicit task/execution identity and expected checkpoint revision; distinguish new task from answer; retain one idempotency key across retry/polling |
| `POST /api/v1/snapshots` | Materialize normalized filter/view scope and published evidence version; return immutable snapshot ID or a real pending operation |
| Historical list/detail/compare/export | Read captured projection/revision; explicit 409 scope conflict, 410 expired/unavailable evidence; current data requires an explicit new request |
| Workflow capability descriptor | Versioned node types, schemas, condition operators, binding capabilities and supported limits used by backend and form editor |
| Workflow save/validate/evaluate | Expected revision, immutable-version behavior and exact content hash; never validate old content then activate edited content |
| Search index create/status/search | Explicit backend selection/start, durable job, no provider call on page load, backend/coverage/provenance in results |
| Old variant lookup | Retained historical detail or explicit split mapping; never choose an arbitrary v3 child of an old v2 ID |

The temporary explicit rejection of unsupported snapshots is a truthful intermediate behavior, not completion of R6. All promised historical views must work before final acceptance.

### 14.4 Runtime and validator must agree

The current runner's parallel implementation directly calls `run_tool` for each branch. Do not add forms that advertise mixed branch execution while keeping a tool-only runner behind them. Implement a ready-node scheduler or equivalent bounded interpreter supporting the valid combinations of the shipped node types. Schema descriptors, validation, forms and execution must agree; constrain genuinely unsupported combinations explicitly rather than silently treating a model/branch node as a tool.

Define deterministic join semantics: a branch result is committed once, each required predecessor is satisfied once, and the join advances once. One branch error routes to its declared handler/fallback once; sibling late completion cannot finish the join afterward. Disallow conflicting writes in parallel. Persist enough scheduler state to recover mid-parallel execution without resubmitting completed branches.

Validate typed references against the nodes that dominate the consuming node, plus explicitly available joined branch outputs. Check nested object/list bindings and unknown fields, not just a string prefix. `input.*`, `facts.*` and node outputs have distinct provenance: a user input named `verified` cannot create a trusted gate fact. Use the same rules in the editor's reference picker.

Add a mixed-node fixture exercising tool → branch → parallel read/model-compatible work → join → validate → wait/finish, with an error route. Cover every shipped node's transition and persisted round-trip. No unrestricted eval/expression execution is needed.

## 15. Maintained regression and fixture suite

R0 records failing-before evidence for **existing behavioral defects**. Write tests against public service or HTTP behavior where practical, and small independent oracles for algorithms. Do not treat a missing future module/import as proof that an audited behavior failed. F10/F11 require collected browser assertions; missing features get contract/integration tests when their first implementation slice is introduced.

Store small reviewable fixtures under `testdata/repairs/` (or equivalent). Package only assets required by installed `aelio verify` under `aelio/demo/fixtures/repairs/`; avoid two drifting golden copies. Large generated data and logs remain under `out/repair-acceptance/<run-id>/`. Add a manifest giving fixture ID, purpose, expected independent values, contract versions and generation seed.

| Fixture | Independent expected behavior |
| --- | --- |
| `serial_ab`, `serial_ba` | Distinct detailed execution IDs; both previews retain order; strategy grouping follows its documented abstraction |
| `connected_dag`, `two_components` | Eight repeated-label nodes and eight `consumes` edges; connected cycle-shaped bipartite graph and two K2,2 components have different exact identities |
| `visible_fabrications` | Valid selections/claims with tampered displayed price, warranty, stock or no-match text cannot earn full visible coverage |
| `typed_facts` | Boolean true/false, numeric 0/1, strings including `"true"`, empty string, null and missing facts have explicitly listed match sets |
| `overlapping_message` | Barrier-controlled concurrent identical key creates one operation/task/run and one fixture effect; changed body conflicts |
| `clarify_resume` | A tool executes before waiting; second valid answer resumes at saved node and uses saved output, keeping that tool's dispatch count at one |
| `budget_and_timeout` | Explicit zero retries: one attempt; shared budget one across parallel calls: at most one dispatch; hung/late tool never advances terminal execution |
| `mcp_scopes` | Success/failure predicates × same/wrong/missing task and resource × fresh/expired × observe/enforce; explicit expected verdict and execution count |
| `frozen_cohort` | One-member snapshot stays one member after ingest/reassignment/evaluation/pricing change; current view changes independently |
| `large_graph` | More than 200 operations, a hidden failure, a retry and uncertain edge; full stored counts survive bounded projection/search/export |
| `legacy_workspace` | Schema-v3 definitions, activations, evaluations, names-only checkpoints and split-variant members; migrate/restore using disposable generated data |
| `mixed_workflow` | Every shipped node form round-trips; valid mixed execution completes with exact dispatch/result expectations and one join advance |

Suggested maintained test files and minimum test identities follow. Equivalent organization is fine; record actual pytest node IDs in the report instead of claiming proposed names ran.

| Stage | Proposed tests | Essential additional checks |
| --- | --- | --- |
| R1 | `tests/test_variant_identity.py::{test_serial_order,test_repeated_label_collision,test_oracle_equivalence,test_budget_unresolved,test_split_alias}` | Seeded ≤6-node brute-force oracle; subprocess stability; equal/shifted times preserve identity only when ordering/overlap evidence remains equivalent |
| R1 | `tests/test_condition_filters.py` | Service and real HTTP match sets; three-valued unknown under negation; eligibility and SQL agree; malformed input gives field errors |
| R2 | `tests/test_visible_answer_evaluation.py` | Actual delivered answer rather than regenerated replacement; mock provider adversarial prose; no-match/clarification; stale coverage blocks promotion |
| R3 | `tests/test_atomic_operations.py` | Barriers across independent connections, HTTP duplicate, request conflict, crash/lost response, pending response completion, job/activation duplicate, effect counter |
| R4 | `tests/test_workflow_resume.py`, `tests/test_execution_limits.py` | Saved output, duplicate/conflicting answers, pinned version, actual kill/restart, retention limits, mixed nodes, bounded shutdown, late results and exhausted fallback |
| R5 | `tests/test_gate_scope.py`, `tests/test_mcp_policy_integration.py` | Fake upstream subprocess: full inventory equality in observe, direct call recheck in enforce, RPC/business failures, scoped receipt freshness and restart |
| R6 | `tests/test_analytics_snapshots.py` | Frozen membership and metrics/details, cursor mismatch, assignments/evaluations/late data, deletion availability, consistent concurrent capture, migration promotion pause |
| R7 | `tests/test_platform_framework_adapters.py`, `tests/test_platform_search.py` | Existing three framework fixtures through HTTP; redaction markers at every persistence layer; injected embedding neighbors/filter order; no page-load egress |
| R8 | `tests/browser/test_repair_journey.py`, `tests/browser/test_workflow_editor.py`, `tests/browser/test_large_graph.py` | Populated compare in four widths/two themes; form authoring with actual execution; hidden failure reachable; requests/results survive reload/restart |
| R9 | `tests/test_repair_migrations.py`, `tests/test_repair_acceptance.py` | Schema upgrade/restore/repeat, installed-wheel subprocess, mandatory manifest coverage and intentional verifier failure |

Run existing affected suites alongside these: `test_platform`, `test_durability`, `test_acceptance`, `test_providers`, `test_migrate`, `test_mcp_server`, `test_m5_gate`, `test_frameworks`, `test_embed`, `test_index` and graph/legacy tests where semantics intersect. Update an obsolete expectation only with a documented contract change; preserve compatibility assertions where promised.

### Failure injection discipline

Use barriers/events around reservation, receipt commit, checkpoint commit and response publication. In production code, keep injectable clocks/adapters/repositories small and inert by default; do not add unauthenticated public crash endpoints. Kill/restart tests use a child process and temporary workspace, wait for a durable marker with a bounded timeout, terminate it, then inspect state from a new process. Every test cleans up children/sockets in `finally` and reports a failed readiness wait rather than hanging.

Timeout correctness has two layers: deterministic clock/cancellation assertions for precise budget arithmetic and a generously bounded real subprocess test for actual hangs/shutdown. Do not require a busy CI host to meet a 1 ms scheduling deadline. Count attempts with an independent tool counter, not emitted spans alone. For prevented calls, assert the function did not run.

## 16. Execution commands, environment and evidence

These commands guide the implementing agent; they are not results from this documentation pass. Resolve actual installed paths and record exit codes. Never install/upgrade blindly in the user's working environment merely to change a test outcome.

### 16.1 Baseline and first regressions

```bash
git status --short
git rev-parse HEAD
.venv/bin/python --version
.venv/bin/python -m pip list --format=json
.venv/bin/python -m pytest -o addopts='' -q --tb=short
PYTHONPATH="$PWD" .venv/bin/python out/audit-2026-10-02/reproduce_core.py
PYTHONPATH="$PWD" .venv/bin/python out/audit-2026-10-02/reproduce_runtime.py
```

The probe commands are available only when the ignored audit directory exists. Their successful process exit is **not** a behavioral pass. Once maintained regressions exist, run the actual relevant node IDs before and after the fix; record assertion output and a source manifest for each. Never rely on that ignored directory for final verification.

For example, after creating the R1 files:

```bash
.venv/bin/python -m pytest -o addopts='' -q --tb=short tests/test_variant_identity.py tests/test_condition_filters.py
```

Separate introduced failing assertions from unrelated baseline failures. Do not require exactly 659 collected tests: the current environment and new tests can change that count. A lower count requires an explanation of collection/skips, not a presumed improvement.

### 16.2 Isolated release environment

Create a fresh environment under a disposable `/tmp` directory or isolated CI workspace. Record Python/OS, installed packages, browser version, source content hashes and schema/contract versions. Install documented tested constraints and all dependencies needed by mandatory tests. Today, `web,test` alone does not include every dependency used by the legacy full suite: inspect `full`, `demo`, `shop-demo`, the OTel SDK/exporter and test imports. The implementation must provide a reproducible pinned acceptance dependency set covering these plus lint/build tooling. Do not blindly use the incomplete historical installation command as proof of a clean full-suite run.

After dependency resolution is tested and recorded, the final validation sequence includes:

```bash
.venv/bin/python -m pytest -o addopts='' -q --tb=short -ra
.venv/bin/python -m ruff check aelio aelio_gate tests examples scripts
.venv/bin/aelio verify --workspace ./out/repair-acceptance/run2-final/workspace --report ./out/repair-acceptance/run2-final/report.json
.venv/bin/python tests/browser/walkthrough.py
.venv/bin/python scripts/perf_scale.py
```

The `.venv` commands illustrate the checkout environment; run the equivalent commands with the isolated environment's interpreter for release validation. Update standalone walkthrough/performance/crawl scripts to accept explicit workspace/base-URL/output arguments if they currently hardcode Run 1 locations. Keep new evidence under its Run 2 directory and leave old reports/screenshots intact. Verify the actual CLI options before publishing final copy/paste commands.

Build a wheel, install it with required extras into a second fresh environment, change directory outside the checkout, clear `PYTHONPATH` and disable user-site loading. Check the imported `aelio.__file__` points inside the installed environment. Do not invoke repository `tests/conftest.py` as proof of wheel isolation: it inserts checkout paths into `sys.path`. The wheel smoke uses installed CLI/API and packaged fixtures, starts a real local server, drives the journey, restarts it, and checks packaged HTML/JS/schema/data availability. Source tests and wheel tests are separate evidence.

### 16.3 Browser, performance and release evidence

Use real local HTTP and Playwright Chromium. Baseline prerequisites that skip locally must be installed or reported blocked for release. Browser coverage is collected by pytest and fails if the populated view is empty, the action did not persist or the expected operation never occurred. Inspect screenshots after the assertions; a lack of console errors is only an additional check.

Preserve the original performance gates: 10,000 runs/about 200,000 events, warm paginated list/overview p95 below 1 second, a 200-operation graph interactive within 2 seconds, and newly completed demo telemetry visible within 3 seconds after flush under normal local load. Exercise >200-operation collapsed views and bounded canonicalization on repeated-label graphs too. Record cold/warm setup, hardware, sample count, index generation, queue behavior and ingestion overhead. Search indexing measurements must disclose provider/mock/offline backend and corpus coverage; do not attach a semantic-quality claim to a fixed-vector benchmark.

Store evidence separately from the verifier's disposable workspace so rerunning verification cannot delete its own logs. Capture source hashes excluding secrets/runtime data, report file checksums and exact commands/exit codes. Required failures remain visible. Review only the final source state's evidence for sign-off; if relevant code changes afterward, rerun the affected checks and final integration gate.

## 17. Run 2 completion accounting and resumption

The [repair-checklist.md](repair-checklist.md) is the authoritative list of repair IDs. The original checklist remains authoritative for the original product. [REPAIR-REPORT.md](REPAIR-REPORT.md) records both lists plus F01–F11, U01–U20 and RU01–RU11. It starts pending everywhere and must never be mechanically populated with passing statuses from checkbox state.

Use statuses `pending`, `in_progress`, `failed`, `blocked`, `passed`, and `optional_unverified` for the optional live check only. A passed row names a concrete assertion or inspected user interaction, exact command, result, source version and artifact. A unit test cannot close a browser interaction row; a screenshot cannot close a crash durability row. One test may cover multiple requirements if its assertions establish each contract explicitly.

`aelio verify` owns a fixed manifest of checks it actually runs. The release evidence aggregator additionally requires the full original/repair checklist coverage, collected browser results, clean wheel, migration/restart/restore and scale measurements. If these are outside the CLI's embedded journey, report that scope explicitly and never let the CLI's smaller green set masquerade as full release acceptance. Missing/skipped mandatory checks in either required manifest mean incomplete acceptance. Test this by deleting a check from an otherwise passing machine report and by injecting one faulty behavioral fixture.

At each stage boundary, update the report with completed IDs, still-failing tests, contract/schema changes, migration effects and the next concrete file/test to work on. If the work spans agent sessions, the successor reads that entry and the current Git tree; it must not rerun all planning or trust stale green logs.

Final delivery includes the completed report and both checklists, a fresh-install/start command, actual console URL, a short walkthrough of observe → compare → author → evaluate → activate → clarify/resume → fallback → rollback, and the optional live-provider status. Mandatory unresolved items keep the release labeled **implementation incomplete** or **acceptance incomplete**. The finish line is a working, verified user journey, not another planning document or a larger test count.
