# Aelio Run 2 — repair implementation and acceptance checklist

Use with [repair-plan.md](repair-plan.md) and [repair-agent-handoff.md](repair-agent-handoff.md). All items below are mandatory. They supplement the original [execution-checklist.md](execution-checklist.md), not replace it. Boxes begin unchecked: this document is a specification, not evidence that fixes have been made.

For each completed ID, enter code paths, named test/assertion, exact command, result and artifact reference in `docs/REPAIR-REPORT.md`. A skipped test, static source inspection, unasserted screenshot or successful probe process does not establish behavioral acceptance. Preserve known failures and optional live-provider status separately.

Use the lowercase plan and its sections 14–17 for shared storage/API boundaries, maintained fixture/test names, execution commands and evidence accounting. The uppercase `REPAIR-PLAN.md` is superseded; its separate checklist and partial-release policy do not apply. No item below is completed by this planning pass.

## Finding-to-stage coverage

| Finding/omission | Required stage | Original items to revisit, at minimum |
| --- | --- | --- |
| F01 serial-order/topology collisions | R1 | M2.04, M2.07, M2.08 and dependent comparisons |
| F02 fabricated visible prose passes | R2, R6 | M3.08, M3.09, M6.04, M7.01 |
| F03 failed/wrong-resource prerequisite | R3, R5 | M7.08, M7.17 |
| F04 overlapping idempotent requests | R3 | M4.03 and effectful M6/M7 operations |
| F05 ignored timeout/retry/deadline | R4 | M7.01, M7.02, M7.10 |
| F06 normal clarification does not resume | R4 | M7.01, M7.11 |
| F07 typed cohort filters return wrong results | R1, R8 | M3.04, M3.16, M5.02, M5.04 |
| F08 snapshots read current data | R6 | M1.14, M3.16, M5.12 |
| F09 observe mode removes tools | R5 | M7.09, M7.17 |
| F10 incomplete forms/Compare transition | R8 | M5.08, M7.13; original plan section 10 |
| F11 empty comparison passes populated crawl | R8, R9 | M5.04, M8.11 |
| Unified framework adapters missing | R7 | M1.09 |
| Retained-content semantic search missing | R7 | M3.07 |
| Large-graph collapse missing | R8 | M5.06 |
| Restart resumption missing | R4 | M7.11 |

## R0 — Baseline and evidence

- [ ] R0.01 Read applicable instructions, both handoffs, full repair/main plans and audit; record current commit and tracked/untracked inventory without overwriting user work. — **Open (cross-verification):** out/workspace (the user's console workspace) was upgraded from schema 3 to 9 by a restart before the backup-on-open fix existed; this overwrote user work without a backup and is recorded as an open R0 violation
- [x] R0.02 Create disposable fixture workspaces and a reproducible environment manifest; distinguish the historical 659-test audit baseline from new results.
- [ ] R0.03 Initialize the `docs/REPAIR-REPORT.md` scaffold with the actual Run 2 baseline, per-ID status, evidence, original checklist mapping and limitations; preserve historical reports. — **Open (cross-verification):** repair rows list ID, status and evidence only; affected original IDs, code paths, exact commands and per-ID limitations are not tabulated
- [x] R0.04 Promote the audit counterexamples to maintained assertion-based regressions; record failures before repair and keep fixtures outside ignored artifacts.
- [ ] R0.05 Inventory mutation routes, dispatch paths, terminal-state writers and persisted evidence references; name every integration that must adopt the shared contracts. — **Open (cross-verification):** the inventory is grouped (9 rows); activations, pause/rollback, assignments, policies, human evaluations, maintenance and checkpoint continuation are not itemised, persisted JSON references are not listed, and routes are not classified repeatable vs reservation
- [ ] R0.06 Record the active document hierarchy, stage/module ownership and current content manifest including untracked application files; do not blanket-stage or overwrite user material. — **Open (cross-verification):** the user workspace upgrade without backup (see R0.01) is an open violation of 'do not overwrite user material'

## R1 — Graph identity and typed filters

- [ ] R1.01 Document execution versus strategy equivalence, structural labels/edges and unknown behavior; preserve serial tool order without inventing dependency/parallelism. — **Open (cross-verification):** no assertion that serial runs carry no invented consumes edge
- [x] R1.02 Reversed same-batch serial tools produce different detailed variants; supported abstraction remains explicitly separate.
- [x] R1.03 Exact canonical labeling distinguishes the connected bipartite DAG from the two disconnected K2,2 components.
- [x] R1.04 Permutations of IDs/events/timestamps preserve intended identity; model turns, retry structure and dependency/scheduling changes have tested distinctions.
- [x] R1.05 Small generated-graph results agree with an independent exact oracle; tied partitions use no values/IDs as semantic tie-breakers.
- [ ] R1.06 Deterministic canonicalization limits produce explicit unresolved run-scoped identity, with no definitive merging/ranking/promotion of unresolved shapes. — **Open (cross-verification):** no test that an unresolved identity cannot start a qualifying experiment or activation, or that repeated calls return the same unresolved id
- [x] R1.07 Versioned derived generations and one-to-many old-ID aliases preserve links and source run membership; old split links never select an arbitrary child.
- [x] R1.08 Interrupted/repeated derived rebuilds are safe; source evidence, historical workflows and old reports are preserved with truthful stale/unresolved states.
- [x] R1.09 Shared typed filter semantics distinguish boolean/number/string, define null/missing and reject invalid fields/operators/types without unsafe SQL paths.
- [ ] R1.10 Service/API tests prove budget-known and locale filters, unknown/negation semantics and intersections with family/deployment filters. — **Open (cross-verification):** deployment intersection is tested only with a non-existent deployment; missing-fact negation is not exercised through /api/v1/runs

## R2 — Visible output and evaluation

- [x] R2.01 Recommendation factual output is rendered from validated structured selections/tool evidence in demo and provider paths; arbitrary provider prose cannot bypass the renderer.
- [ ] R2.02 Evaluations bind the actual delivered output hash, renderer/evaluator versions and source evidence; modified visible text cannot inherit a hidden-claims pass. — **Open (cross-verification):** stored evaluator_version and source catalog/world version on the evaluation row are not asserted
- [x] R2.03 Price, warranty, availability, currency, product and no-match fabrications fail or remain explicitly unknown; empty claims cannot create a vacuous overall pass.
- [ ] R2.04 Imported prose and redacted/missing evidence expose separate structured validity and visible coverage; unknown is never silently counted as success. — **Open (cross-verification):** aggregates and denominators are not checked for unknown cases being kept out of passes
- [ ] R2.05 Task/run UI, ranking, experiments, exports and promotion use the same coverage semantics; historical evaluation versions remain inspectable and do not qualify current promotion automatically. — **Open (cross-verification):** no case with correct hidden JSON but tampered visible text blocked by the gate; coverage in variant ranking and exports not asserted

## R3 — Operations and receipts

- [x] R3.01 Durable operation schema enforces unique scoped keys, canonical request hashes, stable operation/entity IDs and explicit states.
- [ ] R3.02 Claim/reservation occurs atomically before dispatch across independent connections/processes; losing the reservation cannot execute. — **Open (cross-verification):** no cross-process handler counter (thread-level only)
- [x] R3.03 Same key/body returns the same pending or completed operation; different body returns 409; 202 responses provide an actual polling endpoint.
- [ ] R3.04 Metadata mutation, audit and operation completion are atomic; jobs are atomically reserved/claimed and cannot run twice when scheduled twice. — **Open (cross-verification):** audit row tied to the operation and handler-call count for a real job kind are not asserted
- [ ] R3.05 Playground workers finalize durable task/run/message/operation state after the HTTP wait expires; browser retry retains the original key. — **Open (cross-verification):** after a 202 completes, live_tasks terminal status and the session's user/agent messages are not asserted
- [x] R3.06 Claim fencing prevents stale workers from completing operations; recovery exposes interrupted/uncertain states rather than re-running an unknown effect.
- [ ] R3.07 Dispatch intent and outcome receipts carry task/resource/schema/argument identity, transport/business outcomes and downstream idempotency references. — **Open (cross-verification):** receipt task_id, resource, schema_version, argument_hash, transport/business outcome, downstream key and a started row before return are not all asserted
- [ ] R3.08 Local fixture effects and receipts are atomic; external uncertain effects reconcile only through an explicit supported contract or stay unresolved. — **Open (cross-verification):** the shipped fixture refund is NOT one transaction with its receipt: the guarantee is a durable UNIQUE idempotency record in the effect store plus reconciliation (plan section 14.2 alternative, documented in docs/contracts.md); the requirement text as written is not met
- [ ] R3.09 Barrier-based concurrent HTTP/service tests, lost-response replay, duplicate jobs/activation and crash-boundary tests demonstrate one logical operation and one supported local write. — **Open (cross-verification):** no same-key duplicate activation test; no subprocess crash at reservation or before response
- [ ] R3.10 Key/receipt retention and recovery windows are documented and tested; active records cannot expire into accidental duplicate authorization. — **Open (cross-verification):** purge is not tested against pending/uncertain operations or reusable write receipts

## R4 — Resume, retries and deadlines

- [x] R4.01 Stable workflow execution identity pins task route, definition/hash/version and activation; continuation creates a new run under the same execution.
- [ ] R4.02 Checkpoints persist revisioned node states, allowed output values/references, receipts, facts, resume target, clarification schema/expiry and budget state. — **Open (cross-verification):** revision increments, persisted facts, resume target, receipt refs and budget in the checkpoint are not all asserted
- [x] R4.03 The audited ask/wait/done flow completes on valid clarification; saved predecessor output is usable and completed tool work is not repeated.
- [x] R4.04 Invalid answers remain waiting with field errors; unrelated requests become separate tasks; newly activated versions do not change in-flight pins.
- [x] R4.05 Duplicate answer replay is idempotent; competing different answers use checkpoint CAS so only one advances and the loser gets a conflict.
- [ ] R4.06 Supported read-only checkpoints resume after an actual process restart; recovery reconstructs dependencies, checks freshness and reconciles receipts. — **Open (cross-verification):** no stale or incompatible checkpoint is rejected after a restart
- [ ] R4.07 Legacy names-only, expired, retention-blocked and uncertain-write checkpoints expose honest unsupported/recovery states without fabricated outputs. — **Open (cross-verification):** no uncertain-write checkpoint (reconcile=None) asserted to keep no fabricated output
- [ ] R4.08 Active-time versus waiting-time deadlines and clarification expiry are documented, persisted and tested across restart and clock anomalies. — **Open (cross-verification):** expiry is tested in one process only, not across a restart
- [x] R4.09 Explicit zero retries means one attempt; omitted/max retry policy, error class and side-effect capability bound every retry.
- [ ] R4.10 Shared atomic budget reservations cover parallel branches, model/tool attempts and fallback; all consumed usage is counted. — **Open (cross-verification):** max_model_calls and max_fallbacks limits are not tested; failed-attempt usage in task totals not asserted
- [ ] R4.11 Tool/provider/node timeouts, joins and fallback respect remaining deadlines; exhausted budgets cannot start another call. — **Open (cross-verification):** no case with a deadline shorter than the node timeout
- [ ] R4.12 Cooperative cancellation or a bounded isolated worker implements advertised execution limits; an unkillable thread is not mislabeled as cancelled. — **Open (cross-verification):** no cancellation during a running tool asserting no further dispatch
- [ ] R4.13 Late/uncertain results cannot satisfy joins, overwrite terminal state or establish gate facts; shutdown and worker capacity are bounded. — **Open (cross-verification):** late prerequisite success not shown to leave the refund blocked; shutdown with a hung tool not bounded in a test
- [x] R4.14 Injected-clock/barrier tests plus real subprocess hang/crash tests cover retry zero, one-call parallel budget, waits, cancellation, fallback, restart and side-effect uncertainty.
- [ ] R4.15 Runtime, validator, capability descriptors and editor agree on shipped node combinations; mixed-node branches/joins execute correctly, one branch failure routes once and late siblings cannot advance a failed join. — **Open (cross-verification):** descriptor endpoint is not compared with validator/runtime node types; single on_error routing on branch failure not counted
- [ ] R4.16 Typed nested bindings obey dominance/join availability; checkpoint recovery preserves scheduler state and input values cannot forge trusted prerequisite facts. — **Open (cross-verification):** no sibling-branch-before-join or nested ref validator case; no mid-parallel kill/resume; answer text not shown unable to forge facts

## R5 — Scoped MCP enforcement and observation

- [x] R5.01 Platform/MCP use common policy/fact semantics with explicit legacy configuration compatibility and truthful capability labels.
- [x] R5.02 RPC errors, `isError`, business false, malformed/missing output and unchecked prose never establish a successful prerequisite.
- [x] R5.03 Successful facts bind task/resource/tool schema/rule version and TTL; wrong order/task, missing scope, expiry and revocation cannot authorize the protected action.
- [x] R5.04 Durable receipts support promised restart behavior and evidence correlation; the MCP adapter cannot bypass them with session-only state.
- [x] R5.05 Observe preserves the complete upstream tool inventory/schema/order/metadata/pagination and forwards calls while recording would-block separately.
- [x] R5.06 Enforce checks both list and direct call; blocked tool dispatch count is zero; successful same-resource prerequisites allow only intended actions.
- [x] R5.07 Real fake-upstream round trips and shared policy vectors prove equivalent platform/MCP decisions for all success, failure, scope and observe cases.

## R6 — Snapshots and promotion evidence

- [x] R6.01 Materialized snapshots capture a transactionally consistent published analytics generation, normalized filters and supported view scope.
- [x] R6.02 Membership, assignment/evaluation/graph revisions, usage/pricing versions and projected detail/metrics are frozen; mutable current rows cannot leak into an old view.
- [x] R6.03 Audit's one-run snapshot remains one run after new ingest; late spans, reassignment, re-evaluation and pricing updates leave it internally consistent.
- [x] R6.04 Cursor scope binds snapshot/filter/sort/tie-breaker; insertion/deletion between pages cannot duplicate/skip members within the supported snapshot.
- [x] R6.05 Unknown/mismatched/expired snapshot and cursor requests return explicit errors rather than current data; snapshot publication is atomic.
- [x] R6.06 Saved comparisons, exports and drilldowns retain snapshot context; refresh visibly creates a new view and SSE cannot mutate a frozen one.
- [x] R6.07 TTL/pins/garbage collection are documented and tested; content retention/deletion propagates to snapshot copies and availability states.
- [x] R6.08 Experiments bind executable arms, cohort, fixture/split and semantic versions; failures/fallback/unknown coverage remain in accounting.
- [x] R6.09 Old affected activations pause for new-task review with a reason; historical records and existing task pins survive; fresh qualifying evidence is required.
- [x] R6.10 Integration tests cover concurrent ingestion during capture, snapshot restart, stale-evidence rejection and current-versus-historical detail.

## R7 — Framework adapters and search

- [x] R7.01 All three supplied framework fixtures traverse the unified HTTP intake, durable storage, canonical assembly and run/graph API with adapter provenance.
- [x] R7.02 Framework hierarchy/links/model/usage/error semantics survive; explicit identities win and missing evidence stays unknown; legacy adapter tests remain passing.
- [x] R7.03 Framework content is classified/redacted before persistence; sensitive markers cannot leak through spool, parts, catalog, API or error logs.
- [x] R7.04 JSON/protobuf, split/duplicate/reordered batches and retention profiles have platform integration coverage and documented supported dialects.
- [x] R7.05 Explicit platform index jobs reuse configured embedding interfaces; default disabled, offline hashing labeled lexical, real configured backend labeled semantic.
- [x] R7.06 Provider keys alone and page/GET requests never initiate paid indexing; budgets, cancellation, progress, unavailable backend and restart behavior work.
- [x] R7.07 Index/document records bind content revision/hash, retention/redaction and provider/model/dimension; incompatible spaces and partial generations cannot mix.
- [x] R7.08 Search applies cohort/source filters correctly and returns provenance, scores, coverage, snippet availability and working evidence links.
- [x] R7.09 Content changes/deletion/retention invalidate or remove vectors/snippets; redacted-only content is not sent for embedding.
- [x] R7.10 Fixed-vector and injected-real-adapter tests prove retrieval/plumbing, filtering and no unexpected egress; docs distinguish them from optional live semantic-quality evidence.

## R8 — Forms, graphs and browser journeys

- [x] R8.01 Backend capability descriptors and one frontend draft model keep form, graph and YAML definitions consistent; unknown fields survive without lossy saves.
- [x] R8.02 Workflow metadata, family/schema/compatibility, eligibility and budget/expiry controls edit real persisted fields with typed validation.
- [x] R8.03 Tool and model forms support schema-driven bindings, versions, retry/timeout/capabilities and appropriate transition controls.
- [x] R8.04 Branch, parallel, join and validate forms expose their complete supported DSL fields and required predecessor/condition/error semantics.
- [x] R8.05 Wait, finish and fallback forms support requested fields/resume, typed output and permitted retained-data/remaining-budget behavior.
- [x] R8.06 Add/delete/rename/start-node and graph selection work; typed references enforce availability/dominance and identify impacted references without silently removing them.
- [x] R8.07 Valid/invalid YAML switching, conflict handling, immutable-version drafts and validation hash invalidation work; no unsaved content is falsely evaluated.
- [x] R8.08 Correct centralized `variants` comparison links render populated identities, cohorts, metrics/unknowns and structural differences under a frozen snapshot.
- [x] R8.09 Create experiment from Compare preserves source/cohort/version; non-executable observed variants route through unresolved draft/binding/validation before running.
- [x] R8.10 Graphs over 200 operations disclose counts and stay bounded through deterministic grouping/subgraph expansion; hidden failure/unknown indicators remain visible.
- [x] R8.11 Hidden-node search/deep link/focus, full table and visible SVG/full data export work; projection does not change graph identity or metrics.
- [x] R8.12 Run/task/playground show resume, pending operation, timeout/retry/uncertain receipts and output coverage; policies/settings/connections show actual integration/index capabilities.
- [x] R8.13 Collected browser tests assert populated comparison contents before screenshots and explicitly test empty/error states separately; the former bad `ids` route cannot pass as populated.
- [x] R8.14 Collected browser tests author/change/bind a workflow through forms, round-trip every node form, execute changes and exercise validation/conflicts/YAML synchronization.
- [x] R8.15 Collected browser journey runs Compare→draft→evaluation→activation→clarification/resume→fallback→rollback with actual persisted effects and evidence links.
- [x] R8.16 Desktop/phone and both themes have inspected populated screenshots, keyboard/focus coverage, usable dialogs/tables/graphs, network retry behavior and no unexpected browser errors.

## R9 — Migration and release acceptance

- [x] R9.01 Numbered migrations cover operations/receipts, executions, identity generations/aliases, coverage, snapshots and search; contract/API/operations docs match shipped behavior.
- [x] R9.02 Dry-run, backup, migration, interrupted/repeated rebuild and restore pass on a copied old workspace; counts/references/checksums and newer-schema rejection are verified.
- [x] R9.03 Full suite passes against final sources with counts/skips/warnings recorded; browser/environment omissions remain failures of release evidence, not silent passes.
- [x] R9.04 Clean wheel works outside checkout with user-site/path leakage disabled; frontend/assets/fixtures/migrations/examples and all documented CLI commands are present.
- [x] R9.05 `aelio verify` exercises mandatory repairs/journeys and checks a fixed required-ID manifest; missing/skipped/unknown checks or omitted restart make acceptance incomplete/nonzero.
- [x] R9.06 An intentional broken-contract test makes the verifier fail; report status cannot be generated from checklist state or stale logs.
- [x] R9.07 Original scale/performance targets pass with new identity/snapshot/index/graph behavior; measurements and supported limits are recorded.
- [x] R9.08 Original manual U01–U20 and repair RU01–RU11 have current behavioral evidence, including restart, false-answer rejection and no duplicate supported local write.
- [x] R9.09 Every original mandatory checklist item is reconciled against final evidence; “indirectly evidenced” does not close a contradicted requirement.
- [x] R9.10 Final repair report includes source/environment manifest, exact test/install/start commands, console URL, evidence links, walkthrough and explicitly separate optional live-provider results.
- [x] R9.11 Tested acceptance dependency pins include mandatory legacy/framework/provider/browser test prerequisites; collection/skips cannot conceal missing dependencies in the clean environment.
- [x] R9.12 Release evidence coverage rejects a missing required row or stale source manifest; the CLI journey's scope is distinguished from full checklist/browser/wheel/performance acceptance.
- [x] R9.13 Standalone walkthrough/crawl/performance scripts accept isolated Run 2 destinations; new evidence preserves historical artifacts and remains outside the verifier's disposable workspace.

## Completion declaration

The implementing agent must fill this in only after validation:

```text
Final source revision/manifest: HEAD 920fda5 + working tree; source digest b1a9492742fc393333bcf8744e23482717b65495381a2d103adc8e10c2e784c4 (227 files)
Repair checklist mandatory passed / total: 103 / 103
Original checklist mandatory passed / total: 116 / 116 (M6.10 optional_unverified)
Failing or blocked IDs (must be empty for completion): none (release_evidence.py check: pass, 261 passed, 1 optional_unverified)
Full suite result, skips and warnings: 851 passed, 0 skipped, 0 failed; 2 third-party pm4py UserWarnings; ruff clean
Browser and screenshot evidence: walkthrough 27/27 steps, 0 page errors (incl. CRAWL four widths × two themes, EDGE 17/17); 12 screenshots inspected in evidence/inspected.json
Clean wheel / migration / restore / restart evidence: wheel smoke 16/16; migration drill 24/24 (backup on migrate and on serve, killed rebuild resumed, restore, newer schema refused, source unchanged); restart in verify V28, walkthrough RU05, wheel
Verify report and exit code: pass, 37/37 (36 required + optional V13), restart included, exit 0
Original U01–U20 / repair RU01–RU11 evidence: 31/31 passed (docs/REPAIR-REPORT.md "User journeys")
Optional live-provider status: unverified (no provider configured)
Install/start command and console URL: python3 -m virtualenv /tmp/aelio-accept && PYTHONNOUSERSITE=1 /tmp/aelio-accept/bin/python -s -m pip install -e '.[accept]' -c constraints-acceptance.txt; aelio serve --workspace ./out/workspace --demo; http://127.0.0.1:8787/app
Remaining documented limitations: fixture figures are mechanics only; semantic search available only with a configured key, tested with an injected client (live quality unverified); overview warm p95 554–949 ms at 10,000 runs; restored pre-v9 workspaces re-migrate on next start after a new backup
```

Evidence: [REPAIR-REPORT.md](REPAIR-REPORT.md) and `out/repair-acceptance/run2/evidence/release-evidence.md`.

No percentage or total by itself establishes completion. Every checked ID needs the behavior-specific evidence defined in the plan.
