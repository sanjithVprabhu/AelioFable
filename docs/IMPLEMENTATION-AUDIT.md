# Aelio implementation audit

Audit date: 2026-10-02. Reviewed the working tree against commit `920fda5`, the original end-to-end plan, the 117-item checklist, and the implementation report.

**Verdict: do not mark the build accepted yet.** There is a substantial working application, and the current suite passes. However, independent probes demonstrate defects in the product's central promises: distinguishing execution paths, comparing equivalent starting conditions, evaluating success, and enforcing controlled execution. The four incomplete requirements already disclosed in the implementation report are not the only remaining work.

Application code was not changed during this audit. This report and isolated audit artifacts were added. Findings below distinguish reproduced behavior from inspection-only gaps; the existing acceptance report was preserved.

## Change inventory and verification

The implementation is still on the same commit as the planning handoff. At audit start, Git showed seven modified tracked files and 82 untracked files. The tracked diff is 184 added and 27 removed lines. Most implementation work is in the untracked files, so `git diff` alone substantially understates the change.

Tracked changes: README, CLI registration, legacy gate/MCP server, packaging, startup script, and removal of an unused test import. New files include the platform's persistence/assembly/analytics/runtime modules, FastAPI application and API, browser screens, deterministic agent, examples, fixtures, dependencies, tests, and implementation documentation. The earlier untracked findings document and three handoff documents are part of that untracked count; they are not all new implementation changes.

The three original handoff documents are still present and have the same line/word counts as their final versions in this conversation. Since they were never tracked, Git cannot provide a historical diff of edits to them. I did not find a narrowed replacement plan that authorizes the omissions below.

| Check | Result and scope |
| --- | --- |
| Full regression run | **659 passed, 2 warnings, 155.88 seconds**, including the collected browser test |
| Separate non-browser run | **658 passed, 2 warnings, 129.37 seconds** |
| Tracked whitespace diff | `git diff --check` passed |
| Independent behavioral probes | Eleven counterexamples recorded across the two reproduction scripts |
| UI inspection | Read screen implementations and inspected existing desktop comparison and mobile overview screenshots; the comparison screenshot exposed a crawl coverage defect |
| Paid/live model calls | None made |
| Fresh wheel/performance/full manual walkthrough | Existing evidence inspected where relevant; not rerun in this audit |

The warnings in the regression run concern the optional pm4py acceleration dependency and Python 3.10 ISO8601 parsing support. The current test count is one higher than the implementation report's 658; use the audit's saved current logs for this checkout.

Artifacts are in [out/audit-2026-10-02](../out/audit-2026-10-02/): tracked patch, untracked-file inventory, full/core test logs, reproduction scripts, and JSON results. The generated artifact directory follows the repository's existing ignored `out/` convention.

Reproduce the focused checks from the repository root:

```bash
PYTHONPATH="$PWD" .venv/bin/python out/audit-2026-10-02/reproduce_core.py
PYTHONPATH="$PWD" .venv/bin/python out/audit-2026-10-02/reproduce_runtime.py
```

These use temporary workspaces, deterministic providers, and synthetic data. They print observed results; a zero script exit code means the probes ran, not that the application passed them. The fixes should turn the reported counterexamples into proper regression assertions.

## F01 Execution fingerprints merge different paths

**Priority P1. Reproduced.** Locations: `aelio/evgraph.py:295` and `aelio/evgraph.py:258`. Reopen M2.04, M2.07, M2.08 and related comparison evidence.

Two serial executions in the same model dispatch batch produce different previews but the same execution variant:

```text
LLM → [A ; B] → done    exv2_1943a55c7ccd42fb
LLM → [B ; A] → done    exv2_1943a55c7ccd42fb
```

`fingerprints` explicitly removes `observed_before` edges whose source is a tool. The remaining labels say only that the batch was serial, so the order is lost. The fingerprint therefore collapses a scheduling difference that the detailed execution view is supposed to preserve. A tool-strategy summary may choose to abstract this difference, but the default execution identity cannot silently do so.

There is a second independently reproduced collision in `_canonical`: a connected bipartite dependency DAG and two disconnected components, with the same repeated source/target labels, yield an identical digest. Iterative neighborhood refinement followed by multisets is permutation-invariant but is not a complete graph canonicalization. This is an algorithmic collision before cryptographic hashing, not a improbable SHA collision.

Required fix: preserve the relevant execution-order relations and disambiguate non-isomorphic graphs when refinement ties remain. Use a bounded canonical labeling/isomorphism check or explicitly decline definitive fingerprinting for unresolved shapes. Add regressions for reversed serial batches and the repeated-label DAG pair in the probe. Stable IDs must identify the intended equivalence class, not merely remain repeatable.

## F02 Unsupported visible answers pass factual evaluation

**Priority P1. Reproduced.** Location: `aelio/outcomes.py:134`; relevant provider path: `aelio/providers.py`. Reopen M3.08, M3.09, M6.04 and the grounded-output portion of M7.01.

The evaluator checks the structured `claims` array but never checks `answer_text`. Taking a valid result and replacing the visible answer with this text still produces an overall pass:

```text
This item costs $1 and includes a free lifetime warranty.
```

The passing criterion says **“every displayed claim matches the catalog”**. That statement is false for this result. The optional provider accepts model-written `answer_text` while rebuilding structured claims independently from catalog data, so this is a reachable boundary rather than only a malformed fixture.

Required fix: either render user-visible factual prose exclusively from the validated structured claims, or evaluate the visible prose separately and report its coverage/unknown status honestly. Do not call hidden JSON validation proof of the correctness of the answer the customer reads. Test fabricated prices, warranties, availability and no-match prose in addition to product IDs.

## F03 MCP failed verification can authorize a later refund

**Priority P1. Reproduced; inherited legacy behavior remains in the shipped integration.** Location: `aelio_gate/server.py:205`, with session-only rule state in `aelio_gate/gate.py`. Reopen M7.08 and M7.17.

`on_upstream_message` calls `record_tool` whenever the RPC has a `result` member. It does not reject MCP `isError: true`, evaluate a business success predicate, or bind prerequisite state to the target resource. The probe supplies a failed verification response for order 1, then checks a refund on order 2 in the same session. The gate returns **allow**.

The new platform `PolicyGate` has stronger task/resource predicates, but the MCP server continues using the old `Gate`. Its happy-path integration test does not establish the new contract for failed verification or different resources.

Required fix: connect MCP dispatch to equivalent successful-predicate, task and resource semantics; inspect MCP error results and business outcomes before establishing facts. Verify that failed/ineligible checks, different orders, and separate tasks never satisfy each other's prerequisites. Preserve legacy rule compatibility explicitly rather than claiming it provides the stronger guarantee.

## F04 Concurrent idempotent requests execute twice

**Priority P1. Reproduced.** Locations: `aelio/services.py:258` and `aelio/api/__init__.py:207`. Reopen M4.03 and mutation-related M6/M7 evidence.

Two concurrent messages using the same idempotency key produced two distinct run IDs. `send_message` only reuses a record when it already has a response. If the first request is still running, the second ignores the existing reservation, attempts `INSERT OR IGNORE`, and executes a newly generated run anyway.

The generic API helper has the same check-then-execute pattern: it records the key only after the mutation returns. Concurrent retries can therefore repeat work before the response cache exists.

Required fix: atomically claim the logical operation before dispatch; associate it with a request hash and durable operation ID. A concurrent caller must receive the existing operation/pending state or wait for its response. It must not perform the action again. Reject key reuse with a different payload. Test overlapping requests, crashes while running, and responses lost after completion, including at least one side-effecting mutation.

## F05 Declared timeout and retry controls are not enforced

**Priority P1. Reproduced, with additional deadline issues visible in code.** Locations: `aelio/control.py:250`, `aelio/control.py:272`, `aelio/runtime.py:343`, `aelio/runtime.py:366`. Reopen M7.01, M7.02 and M7.10.

The tool specification exposes `timeout_s`, but dispatch directly invokes the function without using that timeout. A tool configured for 1 ms slept approximately 68 ms and succeeded. A stuck tool can consequently keep execution blocked indefinitely; parallel branches use unbounded `join()` calls.

The workflow validator accepts `retry: {max: 0}`, but the runner does not pass that setting to dispatch. Dispatch takes retry count only from the registry. A validated zero-retry catalog node retried a transient failure and completed after two attempts.

The workflow deadline is checked between nodes, while fallback receives no remaining deadline. It is not an end-to-end execution bound.

Required fix: carry an absolute deadline and explicit per-node retry budget into dispatch, provider calls, joins, and fallback. Handle tools that cannot be cancelled without pretending their effects were undone. Track late/uncertain side-effect results safely. Add bounded execution tests and demonstrate that the form/YAML controls change actual behavior.

## F06 Waiting workflows do not resume after an answer

**Priority P1. Reproduced during normal operation, without a restart.** Locations: `aelio/runtime.py:291`, `aelio/runtime.py:456`, `aelio/runtime.py:472`. Reopen M7.01 and M7.11; the disclosed restart limitation understates the gap.

A valid workflow `ask → wait_input(resume=done) → finish` returns `waiting_input`. Executing the next run for the same task with the requested budget supplied returns `waiting_input` again. Each invocation starts a fresh workflow run at `defn['start']`; it never loads the waiting checkpoint's resume node.

Checkpoint `node_outputs` stores `dumps(sorted(outputs))`, which retains output names rather than the values required to reconstruct execution. Both probe checkpoints point to `done`, but neither is consumed.

Required fix: bind a task to its active workflow execution, persist the needed output/receipt state under the retention policy, validate clarification input, and resume at the recorded node with a new run ID. Test both same-process clarification and process restart without repeating completed tool work.

## F07 Starting-condition filters miss matching runs

**Priority P1. Reproduced.** Location: `aelio/analytics.py:217`. Reopen M3.04, M3.16, M5.02 and M5.04.

One recorded run had `budget_known: true` and `locale: "en-US"`. Filtering by either `budget_known=true` or `locale=en-US` returned zero runs. The query compares SQLite `json_extract`, which returns a native scalar, with `json(?)`, which returns serialized JSON text. Consequently `1` is compared with `true` text and `en-US` with quoted JSON text.

Required fix: compare like scalar types, preserving unknown/null behavior. Test every supported boolean/string condition at both the service and API level, including intersections with family/deployment filters. Cohort comparison is a central feature; an empty filtered table must not hide this mismatch.

## F08 Snapshot parameters do not freeze a comparison

**Priority P1. Reproduced.** Locations: `aelio/analytics.py:116`, `aelio/analytics.py:127`, `aelio/analytics.py:227`. Reopen M1.14, M3.16 and M5.12.

The API accepts a `snapshot` filter but does not apply it. The probe captured `rev-3` with one run, ingested another task, and requested that original snapshot. It returned two runs under `rev-5`.

This breaks reproducible comparisons, saved filters, and stable multi-page results. Merely emitting the current revision in the response metadata does not provide a snapshot. The individual stored run revisions also do not by themselves freeze family assignments/evaluations and query membership.

Required fix: implement snapshot-bound queries across the relevant data and metadata, or reject unsupported/expired snapshots explicitly until implemented. Bind cursors to their scope and snapshot. Add a test that inserts late data and changes an evaluation/assignment between comparison/pagination requests while preserving the old view.

## F09 MCP observe mode still changes the offered tools

**Priority P1. Reproduced.** Location: `aelio_gate/server.py:193`. Reopen M7.09 and M7.17.

`--observe` converts dispatch blocks to `would_block`, but `tools/list` still always applies `gate.filter_tools`. With a verify-before-refund rule, a list containing verification and refund is returned with only verification present, even in observe mode.

This changes the agent's choices and biases the behavior the product claims to observe. The existing observe test sends a tool call directly and misses inventory filtering.

Required fix: preserve the complete upstream inventory and response in observe mode while separately recording what enforcement would withhold. Add an actual list-then-call MCP test for observe/enforce and ensure observation does not alter the agent's available actions.

## F10 The promised workflow form editor is incomplete

**Priority P2. Confirmed by source inspection.** Location: `aelio/web/screens/workflow.js:88`. Revisit M5.08 and M7.13 against plan section 10.

The form edits only workflow name and global limits. Tool/node selection, typed argument references, branches, eligibility, and output bindings require editing YAML. The plan explicitly requires form support for the shipped node types and typed reference selection, with YAML as an advanced alternative.

The comparison screen also lacks the specified action to start an experiment from the selected comparison; evaluation creation exists elsewhere. This is a missing workflow connection, not a completely absent experiments feature.

Required fix: implement the planned node/binding forms and the comparison-to-evaluation transition, or obtain an explicit product scope revision and update acceptance claims. Test authoring/changing a node and binding through actual UI controls, not only saving the template unchanged.

## F11 The browser crawl passes without exercising populated comparison

**Priority P2. Confirmed by source and saved screenshot.** Locations: `tests/browser/crawl.py:51` and `aelio/web/screens/compare.js:6`. Revisit M5.04 and M8.11 evidence.

The crawl opens `/app/compare?ids=...`, but the screen reads `variants`. The saved `desktop-dark-compare.png` therefore shows “Choose at least two variants”, not populated comparison results. The test regards that as a successful render.

The separate manual-style walkthrough selects variants correctly, so this does not establish that all comparison UI is broken. It does establish that the claimed cross-width/theme comparison screenshots do not cover the populated comparison layout.

Required fix: correct the crawl URL and assert populated columns/variant identities/structural differences, not only the absence of console errors. Include genuinely populated and empty/error states as distinct tests. This example explains how broad green screenshot tests can coexist with missing central behavior.

## Already disclosed incomplete requirements

The implementation report correctly acknowledges these, and they remain outstanding:

| Checklist item | Missing behavior |
| --- | --- |
| M1.09 | Framework-specific normalization such as OpenInference is only in the legacy ingestion path, not the unified platform |
| M3.07 | Retained-content semantic search is not implemented |
| M5.06 | Large graphs are rendered in full rather than collapsed with explicit disclosure |
| M7.11 | Running workflow checkpoints do not resume after restart; F06 also shows normal clarification resumption is missing |

Optional real-provider experiment M6.10 remains unverified. That alone would not block the deterministic release, but it must not be counted as tested real-world quality or savings.

## Checklist assessment by milestone

| Milestone | What is present | Why I cannot sign it off |
| --- | --- | --- |
| M0 | Plan, contracts, fixture manifests, baseline records | Later claims need reconciliation with actual behavior and the stricter requirements preserved in the plan |
| M1 | Durable local workspace, canonical events, ingestion, migration/recovery code | Known adapter gap; snapshot contract is not implemented |
| M2 | Model-aware graphs and stable hash IDs | Different orders and different dependency topologies merge |
| M3 | Families, manual/rule assignment, criteria and associated outcome metrics | Broken condition filters; visible answer correctness overclaimed; semantic search absent |
| M4 | Installable API, app shell, primary evidence screens and playground | Concurrent idempotency executes duplicate logical operations |
| M5 | Major routes, themes, responsive shell, graph/table controls | Large-graph omission, comparison evidence gap, missing required form interactions |
| M6 | Deterministic jobs, paired fixture experiments and reports | Evaluator can falsely pass visible answers; snapshot/coverage limitations undermine broad completion claims |
| M7 | Conditional template runner, new platform policy gate, activation and rollback | Resume, timeout/retry, MCP prerequisite and observe behavior fail required contracts |
| M8 | Existing wheel/performance evidence, current green tests, documentation | Acceptance tests do not cover the reproduced failures; evidence and completion accounting need revision |

I would not retain “112 of 116 mandatory items fully or indirectly evidenced” as a completion measure. Indirect evidence is not enough for the rows contradicted above. Keep the existing report's overall **implementation incomplete** status, reopen the named items, and attach exact regression evidence before closing them again.

## Recommended repair order and exit conditions

1. Fix fingerprint identity and condition filtering, then regenerate derived variants in an isolated migrated workspace. Preserve old IDs with versioned aliases; do not silently reinterpret stored comparison/workflow references.
2. Fix evaluated-visible-output semantics, atomic idempotency, MCP failed-prerequisite handling, and observe-mode inventory preservation.
3. Implement actual workflow pause/resume, timeout/deadline propagation and node retry limits. Exercise failure, cancellation, fallback and uncertain side-effect paths.
4. Implement/reject snapshot requests honestly, then finish the disclosed adapters/search/large-graph work and required authoring controls.
5. Turn the independent probes into maintained regression tests, correct the populated-browser coverage, rerun the clean-install acceptance journey, and revise the implementation report/checklist based on those results.

The app is ready for exploratory demo testing, which is useful now. It has not met the agreed end-to-end acceptance contract, and I would not yet rely on its comparisons or enforcement as validated. This is a targeted audit of the changed system and its key promises, not a claim that every possible integration and runtime path has been exhaustively verified.
