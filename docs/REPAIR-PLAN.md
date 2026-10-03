# Superseded alternative repair draft — retained for reference

> **Do not execute this draft as the Run 2 contract.** Use [repair-agent-handoff.md](repair-agent-handoff.md), [repair-plan.md](repair-plan.md) and [repair-checklist.md](repair-checklist.md). The lowercase plan's section 0 explicitly resolves conflicts concerning release scope, automatic commits, expected failures, snapshots, authorization scope, timeouts and retry defaults. The original text below is preserved as historical drafting material; its “ready for execution” status and claims of user-approved scope are not current instructions.

---

# Aelio repair plan — audit findings F01–F11 and the open mandatory items

Status: **ready for execution** · Written 2026-10-02 against the working tree on top of commit `920fda5`
Inputs: [IMPLEMENTATION-AUDIT.md](IMPLEMENTATION-AUDIT.md) (findings F01–F11), [execution-checklist.md](execution-checklist.md) (item IDs `Mx.yy`), [end-to-end-build-plan.md](end-to-end-build-plan.md) (product contract), [IMPLEMENTATION-REPORT.md](IMPLEMENTATION-REPORT.md) (claimed evidence), [agent-handoff.md](agent-handoff.md) (working rules — still binding).

This is an execution document for the agent that takes over. It is not a proposal. Every
finding below was independently reproduced on 2026-10-02 using
`out/audit-2026-10-02/reproduce_core.py` and `reproduce_runtime.py`. The expected behavior is
already fixed by the plan and the checklist. Resolve routine engineering choices yourself.
Stop and ask the user only for the items listed in §13.

---

## 0. How to use this document

1. Read §1–§3 fully before touching code. Then execute the stages **in order**. Each stage
   leaves the suite green and is committed separately (§2).
2. Every repair follows the same loop. A failing regression test exists first (Stage 1). Make
   the minimal correct change, remove the test's `xfail` marker, run the targeted tests and then
   the full suite. Record evidence in `docs/IMPLEMENTATION-REPORT.md`, then tick the box in the
   §12 checklist.
3. Do not mark any `Mx.yy` checklist item complete on indirect evidence. The audit explicitly
   rejects "112 of 116 fully or indirectly evidenced". Evidence means a named test or a reproducible
   command whose output you inspected.

### Commands (use the project venv; it is Python 3.10.12)

```bash
.venv/bin/python -m pytest -o addopts='' -q                          # full suite (baseline 659 passed)
.venv/bin/python -m pytest -o addopts='' -q tests/test_audit_regressions.py   # the new regression file
.venv/bin/python -m ruff check aelio aelio_gate tests examples scripts
.venv/bin/aelio verify --workspace ./out/acceptance                  # deterministic acceptance journey
.venv/bin/python tests/browser/walkthrough.py                        # manual-style journey
.venv/bin/python tests/browser/crawl.py http://127.0.0.1:8787 out/acceptance/screenshots
PYTHONPATH="$PWD" .venv/bin/python out/audit-2026-10-02/reproduce_core.py     # audit probes
PYTHONPATH="$PWD" .venv/bin/python out/audit-2026-10-02/reproduce_runtime.py
```

Local sockets must be allowed. If HTTP/intake fixtures fail with `PermissionError`, that is the
sandbox (see agent-handoff.md), not a regression. Never disable those tests.

---

## 1. Scope and the release gate (decided by the user)

| Part | Contents | Gate |
| --- | --- | --- |
| **Repair release** | Step 0, Stages 1–5, Stage 7 | **Acceptance sign-off requires all of it.** These fix defects in the product's central promises. |
| **Completion work** | Stage 6 (adapters, semantic search, large-graph collapsing, workflow form editor, compare → experiment) | Planned in full and still mandatory checklist items. It runs after the repair release is green, but it **must not block** signing off the repair release. Report it separately. |

Stage 7 is run twice: once at the end of Stage 5 (repair-release acceptance) and once after
Stage 6 (full acceptance).

### Fixed decisions — do not reopen

| # | Decision | Source |
| --- | --- | --- |
| D1 | The detailed execution fingerprint **preserves tool order inside a serial dispatch batch**. The tool-strategy fingerprint deliberately does **not** (it abstracts scheduling). | Repair plan agreed with the user |
| D2 | Graph canonicalisation must separate non-isomorphic graphs. When it cannot within a bounded budget, it **declines** (`fingerprint_status = incomplete:canonicalization_budget`, variant id `null`) rather than guess. | Audit F01 |
| D3 | Fingerprint version bumps to `execution_strategy_v3` / `tool_strategy_v3`. Derived variants are rebuilt. Old IDs keep resolving through an alias table. Nothing stored is silently reinterpreted. | Audit repair order 1 |
| D4 | The demo's customer-visible factual text is **rendered from validated structured claims**. Model-written prose is never shown as verified. Prose that is not fully checked cannot earn a full `pass`. | Repair plan, audit F02 |
| D5 | MCP prerequisites use the same semantics as the application `PolicyGate`. A prerequisite counts only after a successful call whose business predicate holds, for the same task (or session) and the same resource, within its freshness window. | Audit F03, checklist M7.08 |
| D6 | Observe mode never changes what the agent sees or can do, including tool inventory. | Audit F09, M7.09 |
| D7 | An idempotency key is claimed atomically **before** dispatch. A concurrent duplicate gets the existing operation. Key reuse with a different payload is a conflict. Nothing is executed twice. | Audit F04 |
| D8 | A timeout never implies an external action was undone. A timed-out side-effecting call becomes `uncertain`, is never retried, and has its late result recorded. | Repair plan, audit F05 |
| D9 | Waiting workflows resume at the saved node with saved values. Completed tool work is never repeated. | Audit F06 |

---

## 2. Step 0 — Preserve the current work (do this first)

**Why:** about 82 files of platform work are untracked, and nothing has been committed since
`920fda5` (Sep 13). One `git clean`, or a lost disk, destroys the whole implementation. Every
later fix also needs a reviewable baseline to diff against.

1. `git status --short` and confirm the set matches `out/audit-2026-10-02/untracked-files.txt`
   plus `docs/REPAIR-PLAN.md`. Investigate any difference before continuing.
2. Make sure `.gitignore` excludes `out/`, `.venv/`, workspaces, `*.sqlite`, spools, Parquet
   parts, `__pycache__/` and `.env`. Never commit `.env`, demo databases or user telemetry.
   Check with `git status --short --ignored | head -50` and
   `git add -n . | grep -Ei 'sqlite|\.env|parquet|spool' ` (must print nothing).
3. `git switch -c platform-repair` (from the current `master` HEAD `920fda5`).
4. Commit the baseline as-is: `git add -A && git commit -m "Platform implementation as audited
   on 2026-10-02 (baseline for repairs)"`. Include `Aelio Findings — Documentation.md` and the
   docs. They are user material and must be preserved.
5. Afterwards, commit once per finding or sub-stage, with messages like
   `F07: compare starting conditions by JSON type`. Do not push or open a PR unless the user asks.

**Exit:** `git status` is clean on `platform-repair`. The full suite still reports 659 passed.

---

## 3. Codebase map for this work

| Area | Files | Notes |
| --- | --- | --- |
| Execution graph + fingerprints | `aelio/evgraph.py` (`build`, `fingerprints` L278, `_canonical` L258) | F01 |
| Run assembly → catalog | `aelio/assembly.py` (`assemble` L162, `_evaluate` L258) | writes `runs`, `run_revisions`, `variants`, evaluations |
| Catalog schema/migrations | `aelio/catalog.py` (`MIGRATIONS`, `CATALOG_SCHEMA_VERSION = 3`, `bump`, `revision`) | migration 4 is added here |
| Analytics/filters/snapshots | `aelio/analytics.py` (`RUN_SELECT` L100, `meta` L114, `run_where` L123, `runs` L227) | F07, F08. Every analytics query goes through `RUN_SELECT` + `run_where` |
| HTTP API | `aelio/api/__init__.py` (`idem` L207, `RUN_FILTERS` L190) | F04 generic path |
| Services | `aelio/services.py` (`resolve_task` L235, `send_message` L256, `_run_task` L297) | F04 playground path |
| Policy gate + dispatcher | `aelio/control.py` (`PolicyGate` L101, `Dispatcher.dispatch` L210) | F05 timeouts/retries; reference semantics for F03 |
| Runtime / workflow interpreter | `aelio/runtime.py` (`execute_or_fallback` L180, `run_workflow` L291, `_checkpoint`, `recover_interrupted`) | F05, F06 |
| Workflow DSL | `aelio/workflows.py` (validator L224, retry check L294) | node `retry`, new `timeout_ms` |
| Evaluator | `aelio/outcomes.py` (`render`, `claims_for`, `evaluate`, `_summ`) | F02 |
| Live provider | `aelio/providers.py` (`OpenAICompatibleProvider.compose`) | F02 |
| Legacy MCP gate | `aelio_gate/gate.py` (`Gate`, `filter_tools`, `record_tool`), `aelio_gate/server.py` (`on_client_message`, `on_upstream_message`) | F03, F09 |
| Unified ingestion | `aelio/canonical.py` (`_kind` L307, `_span_row` L363), `aelio/ingest.py` | M1.09 |
| Legacy framework mapping | `aelio/events.py` (`convention` L280, `_operation` L327, `_OI_KIND`) | reuse for M1.09 |
| Semantic index (legacy) | `aelio/index.py`, `aelio/embed.py` (`HashingEmbedder`, `OpenAIEmbedder`, `vector_stamp`) | M3.07 |
| Frontend | `aelio/web/graph.js` (`LIMIT = 200`, truncation L107–147), `aelio/web/screens/workflow.js` (form L88+), `compare.js`, `variant.js`, `experiments.js` (`newExperiment`) | M5.06, F10 |
| Browser tests | `tests/browser/crawl.py` (L51 wrong param), `walkthrough.py`, `test_console_browser.py` | F11 |
| Acceptance command | `aelio/verify.py` (`run`), `aelio verify` | Stage 7 |

---

## 4. Stage 1 — Regression tests first

**Why:** the audit showed that 659 green tests coexisted with the core promises being broken.
A failing test for each counterexample sets an objective finish line and stops these defects
coming back.

### 4.1 Mechanics

- New file: `tests/test_audit_regressions.py`. One section per finding, with test names
  prefixed `test_fNN_`. Reuse the probe code from `out/audit-2026-10-02/*.py`. The probes print
  JSON but assert nothing; turn each observation into an assertion of the **correct**
  behavior.
- Mark each test `@pytest.mark.xfail(strict=True, reason="F0N: <one line>")`. Run the file and
  confirm every test reports `XFAIL` (an `XPASS` fails the run under `strict=True`). Commit:
  `Stage 1: failing regression tests for audit findings F01–F11`.
- The fix commit for each finding **removes** that finding's `xfail` markers. Because `strict`
  is on, a fix that is only partial still fails the run. A test may never be weakened to pass.
  Rewriting a test is allowed only if it asserted the wrong thing, and the commit message must
  say so.
- Shared fixture: `svc` builds `Services(str(tmp_path/"ws"), demo=True, latency_scale=0,
  job_workers=1)` and calls `svc.shutdown()` in teardown, as the probes do. HTTP-level tests
  reuse the `client` fixture pattern from `tests/test_platform.py`, including the CSRF header.

### 4.2 Tests to write (assert the correct behavior)

| Test | Finding | Asserts |
| --- | --- | --- |
| `test_f01_reversed_serial_batch_is_a_different_execution_variant` | F01 | probe graphs `[A;B]` vs `[B;A]`: `exec_variant` **differs**, `tool_variant` **equal** (D1) |
| `test_f01_wl_collision_pair_is_distinguished` | F01 | probe's connected vs disconnected 4×4 bipartite graphs: `_canonical` digests differ |
| `test_f01_canonical_digest_iff_isomorphic` | F01 | seeded random DAGs (≤6 nodes, 2 labels, 2 edge types, 400 pairs): digest equality ⇔ brute-force isomorphism (permutations). No new dependency |
| `test_f01_equivalent_structures_group` | F01/M2.07 | same graph with shuffled node order, renamed ids, changed arguments/values/token counts/model version, shifted timestamps that keep the same order ⇒ identical ids |
| `test_f01_symmetric_fanout_is_stable` | F01/M2.08 | 8 identical concurrent tools under one model batch, ids permuted 20 ways ⇒ one id, computed within the budget |
| `test_f01_ids_stable_across_processes` | F01/M2.08 | digest computed in 3 subprocesses is byte-identical |
| `test_f01_budget_exhaustion_declines` | F01/D2 | monkeypatch the budget to 1 on a tie-heavy graph ⇒ `fingerprint_status == "incomplete:canonicalization_budget"`, `exec_variant is None` |
| `test_f02_fabricated_visible_text_cannot_pass` | F02 | probe's altered `answer_text` ("$1 … lifetime warranty") ⇒ result ≠ `pass`; criterion `visible_text_grounded` failed |
| `test_f02_fabrications_matrix` | F02 | wrong price, invented warranty, "in stock" for an out-of-stock item, unrecommended product named, product-recommending prose on a `no_match` result ⇒ each fails |
| `test_f02_model_prose_is_never_a_full_pass` | F02 | `answer_text_source="model_prose"` with plausible text ⇒ never `pass` unless the checker covers every sentence |
| `test_f02_rendered_text_passes_and_survives_redaction` | F02 | untouched fixture result ⇒ `pass`; same result with `answer_text=None`, `answer_text_availability="redacted"`, source `rendered_from_claims` ⇒ `pass` with a reason saying the text was not retained |
| `test_f03_failed_verification_never_authorises` | F03 | `isError: true` verify result, then refund ⇒ `block`; JSON-RPC `error` result ⇒ `block` |
| `test_f03_verification_does_not_cross_resources` | F03 | successful verify for `order_id: 1`, then refund `order_id: 2` ⇒ `block`; refund `order_id: 1` ⇒ `allow` (rule with `resource: order_id`) |
| `test_f03_resource_binding_inferred_from_inventory` | F03 | rule without `resource:`; `tools/list` advertises both tools with an `order_id` input property ⇒ same behavior as above |
| `test_f03_business_predicate_false_does_not_authorise` | F03 | verify succeeds with `{"eligible": false}` and rule `predicate: {field: eligible, equals: true}` ⇒ `block` |
| `test_f03_task_scope` | F03 | verify under `_meta["aelio/task"]="T1"`, refund under `"T2"` (same session) ⇒ `block` |
| `test_f03_prereq_contract_matches_policy_gate` | F03/D5 | one parametrized table of scenarios run against both `PolicyGate` and the legacy `Gate`; identical verdicts |
| `test_f04_concurrent_same_key_executes_once` | F04 | probe's barrier pattern ⇒ both responses have the **same** `run_id`; exactly one run row; one set of receipts |
| `test_f04_key_reuse_with_different_payload_conflicts` | F04 | same key, different text ⇒ `IdempotencyConflict` (HTTP 409 `idempotency_key_reused`) |
| `test_f04_concurrent_refund_issues_once` | F04 | two concurrent `refund ord_1002` messages with one key ⇒ one `issue_refund` receipt in `succeeded` |
| `test_f04_http_mutation_concurrent_once` | F04 | two threads `POST /api/v1/workflows` with the same `Idempotency-Key` ⇒ one workflow created; the second gets the same body or a 409 `idempotency_in_progress` |
| `test_f04_crash_while_running_is_not_re_executed` | F04 | insert a `pending` claim, reopen `Services` ⇒ the replay returns status `interrupted` with the original run id; no new run |
| `test_f04_lost_response_replays` | F04 | completed request, then the same key again ⇒ `idempotent_replay: true`, same body |
| `test_f05_tool_timeout_enforced` | F05 | probe's 1 ms tool sleeping 60 ms ⇒ outcome `ok is False`, category `timeout`, elapsed < 50 ms |
| `test_f05_side_effect_timeout_is_uncertain_and_late_result_recorded` | F05/D8 | side-effecting slow tool ⇒ outcome `uncertain`, receipt `uncertain`, **one** attempt; after it finishes the receipt records `late: true` and the final status |
| `test_f05_zero_retry_means_one_attempt` | F05 | probe's `retry: {max: 0}` with `search_transient` fault ⇒ exactly 1 `search_catalog` span; workflow falls back |
| `test_f05_node_retry_budget_used` | F05 | `retry: {max: 2}`, two transient faults ⇒ 3 attempts, completed |
| `test_f05_deadline_bounds_parallel_join_and_fallback` | F05 | parallel branch sleeping past `deadline_ms` ⇒ workflow returns within deadline + 100 ms; the fallback receives `deadline_remaining_ms ≤ 0` and ends `limit_reached` without calling tools |
| `test_f06_wait_input_resumes_at_saved_node` | F06 | probe's `ask → wait_input(resume=done) → finish`: second call returns `completed`; the old checkpoint is `resumed`; the new one points to it |
| `test_f06_resume_does_not_repeat_completed_tools` | F06 | workflow `get_preferences → wait_input → search_catalog → finish` ⇒ after the answer, `get_preferences` receipts == 1 |
| `test_f06_unanswered_clarification_stays_waiting_without_rework` | F06 | resume with the field still missing ⇒ `waiting_input`, no new tool receipts |
| `test_f06_playground_clarification_round_trip` | F06 | HTTP: "recommend headphones" (no budget) under an active workflow, then "under $150" ⇒ same task, run_seq 2, `completed`, result evaluated `pass` |
| `test_f07_boolean_and_string_conditions_match` | F07 | probe ⇒ `budget_known=true` total 1, `locale=en-US` total 1, `budget_known=false` 0, `locale=fr-FR` 0 |
| `test_f07_unknown_condition` | F07 | a run without `features_known` ⇒ matched by `features_known=unknown` and not by `=true` |
| `test_f07_condition_type_errors` | F07 | `budget_known=maybe` ⇒ `FilterError` (HTTP 400 `invalid_filter`) |
| `test_f07_conditions_intersect_family_and_deployment` | F07 | condition + `family` + `deployment` ⇒ the correct intersection (service and API) |
| `test_f08_snapshot_freezes_runs` | F08 | probe ⇒ requesting `rev-3` returns 1 run and `snapshot_id == "rev-3"` |
| `test_f08_snapshot_freezes_assignments_and_evaluations` | F08 | after snapshot R: operator reassigns family and a human evaluation supersedes the run's evaluation ⇒ query at R shows the old family/evaluation; live shows the new ones |
| `test_f08_cursor_is_bound_to_snapshot_and_filters` | F08 | page 1 at R, ingest 5 more runs, page 2 via cursor ⇒ no duplicates, no new runs, `snapshot_id` R; cursor reused with different filters ⇒ 400 |
| `test_f08_unknown_or_future_snapshot_rejected` | F08 | `rev-999` ⇒ 400 `invalid_snapshot`; below `snapshot_floor` ⇒ 410 `snapshot_unavailable` |
| `test_f09_observe_preserves_inventory` | F09 | probe ⇒ observe lists both tools; a decision record `would_withhold: ["issue_refund"]` exists |
| `test_f09_observe_list_then_call_over_stdio` | F09 | subprocess `aelio-gate --observe` with `tests/fake_mcp_server.py`: list ⇒ both tools; call refund ⇒ forwarded; decisions include `would_block` |
| `test_f09_enforce_list_then_call_over_stdio` | F09 | same without `--observe` ⇒ refund withheld, then blocked; verify, then refund ⇒ allowed |
| `test_f11_crawl_compare_is_populated` | F11 | a unit test over `crawl.targets()`: the compare URL uses `variants=` |

Browser-level F11 assertions are added to the crawl itself (§9.6) and are not unit-testable.
F10 is covered in Stage 6.

**Exit:** the new file has about 45 tests, all `XFAIL`. The rest of the suite is unchanged and
green. Committed.

---

## 5. Stage 2 — Trustworthy observation (F01, F07, F08)

All schema changes in Stages 2–5 go into **one** migration, `(4, ...)`, in
`aelio/catalog.py`. Write it once at the start of Stage 2 with every column listed in §5.4, and
bump `CATALOG_SCHEMA_VERSION = 4`. `aelio workspace migrate` already takes a backup
(`migrate.backup`). Add a test that a v3 workspace created by the baseline code migrates to v4,
reopens, and that `IncompatibleCatalog` is still raised for a v5 marker.

### 5.1 F01 — Execution fingerprints

**What is wrong.** `fingerprints()` drops every `observed_before` edge whose source is a tool,
so serial order inside a batch is lost. `_canonical()` is colour refinement (1-WL) followed by
a multiset. That is not a canonical form, so non-isomorphic graphs with equal refinement
colours collide.

**How.**

1. **Serial order (D1).** In `fingerprints()`, keep `observed_before` edges between tool nodes
   that `build()` added for `overlap == "serial"` batches. Change the filter at L297–299 to
   drop only `observed_before` edges whose provenance reason is not
   `"same dispatch batch executed one after another"` and whose source is not a model. In
   practice that means keeping all `observed_before` edges `build()` creates: model→model and
   serial tool→tool. Batches with `unknown` overlap add no such edges, so they stay
   order-agnostic. That is correct: we do not know their order. Leave the tool-strategy edge
   set unchanged (`consumes/control/retry_of` only).
2. **Canonical labeling (D2).** Replace `_canonical` with individualization–refinement:
   - Refine to a stable colouring (current loop, but iterate to a fixpoint, not a fixed 12).
     Colours are hashes of (label, sorted typed in/out neighbour colours).
   - **Twin reduction first.** Nodes in one colour class with identical typed in/out
     neighbour sets are structural twins and interchangeable. Order them arbitrarily without
     branching. This keeps symmetric fan-outs (10 identical parallel tools) cheap.
   - If any non-singleton colour class remains, branch: pick the first smallest non-singleton
     class (deterministic, by colour hash). For each member, individualize it (give it a
     unique colour), refine, and recurse. At each leaf, serialize the graph under the induced
     ordering, `nodes = [label…]` and `edges = sorted((pos[s], type, pos[d]))`. Keep the
     **lexicographically smallest** serialization. Prune a branch when its partial ordering's
     prefix already exceeds the best.
   - The digest is `sha256` of the minimal serialization. It is deterministic and
     process-independent, and node ids, values and timestamps never enter it.
   - **Budget:** count refinement calls, with `CANON_BUDGET = 20_000` as a module constant.
     When exhausted, return `None`. `fingerprints()` then returns `exec_variant/tool_variant =
     None` and `fingerprint_status = "incomplete:canonicalization_budget"`. Downstream code
     already copes with `None` variants (see the `SIZE_BOUND` path). Check that variant tables
     and compare count such runs as "fingerprint incomplete", not as a variant.
3. Bump `EXEC_VERSION = "execution_strategy_v3"` and `TOOL_VERSION = "tool_strategy_v3"`. The
   `exv2_`/`tsv2_` prefixes become `exv3_`/`tsv3_`. Update the module docstring: say that
   serial order is part of execution identity, and describe the canonicalisation and the
   budget.
4. **Rebuild + aliases (D3).**
   - Migration 4 adds `variant_aliases(old_id TEXT NOT NULL, new_id TEXT NOT NULL, kind TEXT
     NOT NULL, old_version TEXT NOT NULL, new_version TEXT NOT NULL, runs INTEGER NOT NULL,
     created_ns INTEGER NOT NULL, PRIMARY KEY(old_id, new_id))` and
     `meta('fingerprint_version')`.
   - Add a job `refingerprint`, registered next to `reindex` in `services.py` (L109). For each
     run, it loads the stored `runs.exec_variant/tool_variant` (old), re-assembles the run via
     `Assembler.assemble([run_id], force_revision=True)`, and writes an alias row
     (old → new, counting runs). One old id mapping to several new ids is a **split** and is
     legitimate (serial orders now differ). The job is resumable (progress in the job row) and
     idempotent. It bumps one catalog revision, `reason="refingerprint v3"`.
   - On `Services` start, if `meta.fingerprint_version` ≠ `EXEC_VERSION`, enqueue the job once
     and expose `{"rebuilding_variants": true, progress}` in `/api/v1/config`. The console
     shows a notice while it runs.
   - `force_revision=True` makes `assemble` write a new `run_revisions` row even when the event
     digest is unchanged. That way snapshots after the rebuild show v3 ids, while older
     revisions keep their v2 ids as historical fact.
   - Resolution: `variant_detail(vid)` checks `variant_aliases` when `vid` is unknown. One
     target returns `{"superseded_by": new_id}`, and the API answers 200 with that field so the
     UI redirects with a notice. Several targets return `{"split_into": [...]}`, and the UI
     lists them. `workflows.source.variant_id`, experiment records and saved URLs keep their
     stored old id and resolve the same way. **Never rewrite stored references.**
5. Re-check `test_ir*.py`, `test_frameworks.py` and the platform tests. Any test that encoded
   "serial order is irrelevant" in the *execution* view must be updated intentionally,
   commented with `# D1`.

**Tests:** all `test_f01_*`; migration v3→v4 + refingerprint on a workspace seeded by the
baseline code; alias resolution through `GET /api/v1/variants/{old}`.
**Checklist:** M2.04, M2.07, M2.08.

### 5.2 F07 — Starting-condition filters

**What is wrong.** `run_where` compares `json_extract(...)` (a native SQLite scalar: `1` for
true, `en-US` as text) with `json(?)` (JSON text: `true`, `"en-US"`). The two never match.

**How** (`analytics.py` L210–223):

- Take the fact type from `workflows.FACTS` (`boolean`/`string`). Validate: booleans accept
  `true|false|unknown`, strings accept any value or `unknown`. Anything else raises
  `FilterError("condition", ...)`.
- Boolean `true`/`false` ⇒ `json_type(r.entry_facts, ?) = ?` with params `('$.facts.k',
  'true'|'false')`.
- String ⇒ `json_type(r.entry_facts, ?) = 'text' AND json_extract(r.entry_facts, ?) = ?`.
- `unknown` ⇒ `(json_type(r.entry_facts, ?) IS NULL OR json_type(r.entry_facts, ?) = 'null')`.
- Comma-separated conditions stay ANDed. Add `condition` to the copyable-URL state if any
  screen drops it (family detail, compare).

**Tests:** `test_f07_*`, at service and HTTP level.
**Checklist:** M3.04, M5.02 (filters), M3.16 (totals reconcile per filter).

### 5.3 F08 — Snapshots

**What is wrong.** `snapshot` is accepted as a filter and ignored. `meta()` always reports the
current revision. Run rows, family assignments and evaluations are updated in place with no
as-of history, and only ingestion bumps `revisions`.

**Definition.** Snapshot `rev-R` is the analytic state as of the end of catalog revision `R`:
the latest stored run row with `catalog_revision ≤ R`, plus the family assignments and
evaluations created at or before `R` and not superseded at or before `R`.

**How.**

1. **Migration 4 columns:**
   - `run_revisions.catalog_revision INTEGER`, `run_revisions.row TEXT` (the full `runs` row as
     canonical JSON).
   - `family_assignments.catalog_revision INTEGER`, `family_assignments.superseded_rev INTEGER`.
   - `evaluations.catalog_revision INTEGER`, `evaluations.superseded_rev INTEGER`.
   - `meta('snapshot_floor')` = the current revision at migration time. Backfill existing rows'
     `catalog_revision` to the floor, and `run_revisions.row` from the current `runs` row for
     the latest revision.
2. **Every analytic mutation bumps a revision** and stamps rows with it:
   - `assembly.assemble`: stamp `catalog_revision` on the run_revision, assignment and
     evaluation rows it writes. Write a new `run_revisions` row when **either** the event
     digest **or** the summary row changed (a grace-sweep status change must be visible as a
     new revision). The grace sweep (`sweep_stale`) bumps its own revision
     (`reason="grace sweep"`).
   - `families.py` assignment/supersession (L158–184) and `services.py` human evaluations
     (L1150–1170): bump a revision in the same transaction, stamp `catalog_revision`, and set
     `superseded_rev` on the row being superseded.
3. **As-of row source.** Replace the constant `RUN_SELECT` with
   `run_select(snapshot: int | None) -> str`:
   - `None` → today's query over `runs`, with the assignment/evaluation joins also filtered by
     `superseded_by IS NULL`.
   - `R` → materialize `TEMP TABLE runs_at_<R>` per connection, cached (LRU of 4), with the
     `runs` schema (`CREATE TEMP TABLE … AS SELECT * FROM runs WHERE 0`). Insert the decoded
     `row` JSON of the latest `run_revisions` row per run with `catalog_revision ≤ R`, and
     select from it. Assignment join: `fa.catalog_revision <= R AND (fa.superseded_rev IS NULL
     OR fa.superseded_rev > R)`. Same predicate for the evaluation subquery.
   - Every method listed by `grep -n "RUN_SELECT\|run_where" aelio/analytics.py` (runs,
     overview, cohort_runs, variant_table, aggregate_map, variant_detail, compare, run_detail,
     task_detail) passes the resolved snapshot through. `run_detail(run_id, revision)` already
     exists, so keep it consistent.
4. **Validation** in a `resolve_snapshot(f)` helper:
   - Parse `rev-<int>`; anything else raises `FilterError("snapshot", ...)` (400).
   - `R > current` → 400 `invalid_snapshot`.
   - `R < snapshot_floor` → raise `SnapshotUnavailable`, mapped to **410**
     `snapshot_unavailable` with a message saying history starts at `rev-<floor>`.
5. **meta()** reports the *resolved* snapshot (the requested one, or the current revision when
   absent) and adds `"snapshot_pinned": bool`.
6. **Cursors** encode `{"v", "id", "snap": R, "scope": sha256(canonical filters minus
   cursor/limit)[:16]}`. A page-2 request uses the cursor's `snap` even if the caller omitted
   `snapshot`. A mismatched `scope` raises
   `FilterError("cursor", "cursor belongs to different filters")`. Keep the existing
   invalid/expired cursor message.
7. **UI:** "Copy link" actions on runs, family, variant and compare include `snapshot=<id>`
   (M5.12). Plain navigation stays live. Show a pinned-snapshot badge ("Snapshot rev-12 ·
   newer data exists") with a "Go live" link.

**Tests:** `test_f08_*`. Also reconcile Overview, family, compare and runs totals for one
pinned snapshot (M3.16).
**Checklist:** M1.14, M3.16, M5.12.

### 5.4 Migration 4 — complete column list (write once)

```
variant_aliases (table, §5.1)
run_revisions + catalog_revision INTEGER, + row TEXT
family_assignments + catalog_revision INTEGER, + superseded_rev INTEGER
evaluations + catalog_revision INTEGER, + superseded_rev INTEGER
idempotency_ops (table, §7.3)
checkpoints + state TEXT NOT NULL DEFAULT '{}', + resumed_from TEXT, + resumed_by TEXT,
            + expires_ns INTEGER
meta: snapshot_floor, fingerprint_version
```

Use `ALTER TABLE … ADD COLUMN` (SQLite-safe). Backfills run in the same transaction. Do not
alter CHECK constraints. Late results live in the receipts `result` JSON (§8.1), so the
receipts table is unchanged.

**Stage 2 exit:** `test_f01_*`, `test_f07_*` and `test_f08_*` pass without markers. The full
suite is green. Audit probes: `merged: false` for both F01 probes; condition matches 1/1;
snapshot returns `rev-3` with 1 run. Commit per finding.

---

## 6. Stage 3 — Success evaluation matches what the user sees (F02)

**What is wrong.** `outcomes.evaluate` checks the structured `claims` array, never
`answer_text`, so a fabricated visible answer passes. `OpenAICompatibleProvider.compose`
returns model-written `answer_text` beside claims that were rebuilt from the catalog.

**How.**

1. **Contract.** Add `answer_text_source` to `RESULT_SCHEMA`: `"rendered_from_claims" |
   "model_prose" | null`. Add `renderer_version` (`RENDERER_VERSION = 1`, a constant in
   `outcomes.py`).
2. **Rendering (D4).** Every producer of visible factual text sets the source:
   - `FixtureProvider.compose` (runtime.py L46), `demo/agent.py` L151/L160/L245: already call
     `render()`, so set `answer_text_source="rendered_from_claims"` and `renderer_version`.
   - `OpenAICompatibleProvider.compose`: the model still chooses `product_ids`, and those are
     still validated against candidates. **`answer_text = render(result, by_id)`**, source
     `rendered_from_claims`. The model's sentence goes in `model_text` and is never shown as
     the answer. Update `SYSTEM_PROMPT` to say the prose is advisory.
   - Order-status and refund replies in `demo/agent.py` (L254–311) are templated from tool
     results. Mark them `rendered_from_claims` only if the evaluator can re-derive them;
     otherwise `null`. They are outside `recommendation_correctness_v1`, so leave their
     evaluation untouched.
3. **Evaluator** (`evaluate`, after `claims_supported`):
   - Add criterion `visible_text_grounded` (critical).
   - Source `rendered_from_claims` and text present: `render(result, catalog)` must equal the
     text exactly. Mismatch ⇒ failed ("visible answer differs from the validated claims").
   - Source `rendered_from_claims` and text absent with `answer_text_availability ==
     "redacted"`: passed, reason "rendered from validated claims by renderer vN; text not
     retained".
   - Source `model_prose` or missing, text present: run `check_prose(text, result, catalog)`.
     - Every `$<number>` must equal the price of a recommended product claimed in `claims`.
     - Every catalog product name that appears must be in `product_ids`.
     - A deny-list of unsupported attribute vocabulary (warranty, guarantee, free shipping,
       discount, refund policy, lifetime, …) fails unless backed by a claim field.
     - Availability words ("in stock", "available", "out of stock") must agree with the
       `in_stock` claims.
     - `no_match` prose must not name products.
     - If any check fails ⇒ failed. If all pass but any sentence has no checkable token ⇒
       `passed: None` (unknown).
   - Source `model_prose` and text redacted ⇒ `passed: None`, reason "visible prose not
     retained; cannot verify".
   - `_summ`: a critical criterion with `passed is None` caps the overall result at
     `partial` with the reason "visible answer not fully verified". `pass` requires every
     critical criterion to be `True`. Keep `fail` when any critical criterion is `False`.
4. Bump `EVALUATOR_VERSION = 2`. `assembly._evaluate` supersedes older deterministic
   evaluations; it already does this for the same evaluator. Make sure it compares the
   version. The `refingerprint` job (§5.1) also re-evaluates, or add `reevaluate` to the same
   pass, so stored v1 passes are superseded, stamped with a revision.
5. UI: the run and session screens show the answer text with a provenance badge ("Rendered
   from verified claims" / "Model prose · not verified"). When `model_text` exists, show it
   collapsed under "Model's own wording (not verified)".

**Tests:** `test_f02_*`. Also update `test_m*`/`verify.py` checks that read `answer_text`
(`verify.py` L184, L430). The playground order-status assertion must still hold.
**Checklist:** M3.08, M3.09, M6.04, and the grounded-output part of M7.01.

---

## 7. Stage 4 — The action boundary (F03, F09, F04)

### 7.1 F03 — MCP prerequisites use PolicyGate semantics

**What is wrong.** `StdioGateServer.on_upstream_message` calls `gate.record_tool` whenever the
reply has a `result`, and MCP tool failures arrive as `result.isError: true`. The legacy
`Gate` keeps a session-wide `sequence` with no resource or predicate, so a failed verify for
order 1 authorises a refund for order 2.

**How.**

1. **Shared semantics module** `aelio/prereq.py`, pure with no I/O:
   ```python
   @dataclass(frozen=True)
   class Fact:  # one successful prerequisite observation
       scope: str          # task id, else session id
       resource: str | None
       tool: str
       predicates: dict    # name -> bool, evaluated on the successful result
       ts_ns: int
   def satisfied(facts, *, scope, resource, tool, predicate, max_age_ns, now_ns) -> tuple[bool, str]
   ```
   Rules: scope must match; resource must match exactly (if the rule is resource-scoped and
   the call has no resource ⇒ `False`, "no resource scope"); `predicate` (if any) must be
   `True`; age ≤ `max_age_ns`; unknown scope ⇒ `False`. The message strings mirror
   `PolicyGate.evaluate`. Refactor `PolicyGate.has_fact` to build `Fact`s from receipts and
   call `satisfied`, so both gates share one implementation.
2. **Legacy rule extension** (`aelio/constraints.py`, `precedence` only; other types
   unchanged):
   ```yaml
   - id: R-01
     type: precedence
     require: verify_eligibility
     before: issue_refund
     resource: order_id                          # optional: argument naming the resource on both tools
     predicate: {field: eligible, equals: true}  # optional: checked on the require tool's result
     max_age: 10m                                # optional freshness
   ```
   Validation errors via `SpecError`. `Rule.describe()` mentions resource and predicate. Update
   `examples/mcp_refund_rules.yaml` and `demo/*constraints.yaml` to declare `resource:
   order_id`, plus `predicate` where the tool returns eligibility.
3. **Resource binding when `resource` is absent:** when the gate has seen `tools/list` with
   `inputSchema`, bind on the property names common to both tools' schemas (all of them must
   match). With no inventory or no common property, fall back to session scope. Log one
   startup or first-use warning ("rule R-01 is session-scoped: declare `resource:`"), and give
   each decision record `scope: "session"` so the audit trail shows the weaker guarantee.
4. **Scope:** the session id comes from `params._meta["aelio/session"]` (existing). Add
   `params._meta["aelio/task"]`: when present, facts are task-scoped.
5. **Recording outcome** (`server.py` `on_upstream_message`). Keep `inflight[mid] = (sid,
   task, tool, args)`. On the reply:
   - `msg.get("error")` ⇒ `gate.record_attempt(..., outcome="failed")`.
   - `result.isError is True` ⇒ `failed`.
   - Otherwise success. Parse the result payload: `result.structuredContent`, else the first
     `content[]` item of type `text` parsed as JSON, else `None`. Evaluate rule predicates on
     it; a predicate that cannot be evaluated is `False`. Then call `gate.record_tool(...,
     ok=True, payload=...)`.
   - Upstream exits with calls still in flight ⇒ `uncertain` for each.
6. **`Gate` changes:** `record_tool(session, tool, args, ok, payload, task=None)` appends to
   `attempts` always, and to a `facts: list[prereq.Fact]` only when `ok`.
   - `_sequence_block` for precedence uses `prereq.satisfied`.
   - `prohibition`/`not_succession` triggers on successful **or uncertain** occurrences of
     `after`. Conservative: an uncertain cancel may have happened.
   - `value`/`freshness` facts are recorded only from successful calls.
   - `filter_tools` gets the call's prospective resource as unknown. It may only withhold a
     tool when the rule fails for **every** resource, so a resource-scoped precedence never
     hides the tool from the list. The block happens at call time with a recoverable message.
     Write that down in the module docstring.
7. Keep backwards compatibility explicit: a rule with neither `resource` nor inventory keeps
   the old session-wide behavior, plus the warning. The README's MCP section says which
   guarantee holds in each case.

**Tests:** `test_f03_*`, plus the existing `tests/test_mcp_server.py` and
`tests/test_m5_gate.py` updated where they relied on `isError` replies being successes (there
should be none). Run `examples/mcp_gate_demo.py` end to end.
**Checklist:** M7.08, M7.17.

### 7.2 F09 — Observe mode leaves inventory untouched

**How** (`server.py` L189–203): when `self.observe`, compute `withheld = names -
set(gate.filter_tools(...))` exactly as now, but **do not modify** `msg["result"]["tools"]`.
Append a decision record `{"verdict": "would_withhold", "tools": withheld, ...}` to the session
and export it like other decisions (OTLP attribute `aelio.gate.would_withhold`). Keep the
existing observe dispatch behavior (`would_block`, call forwarded). Also confirm that observe
mode never sends anything upstream twice.

**Tests:** `test_f09_*` (unit and real stdio subprocess, list-then-call, observe and enforce).
**Checklist:** M7.09, M7.17.

### 7.3 F04 — Atomic idempotency

**What is wrong.** `send_message` reuses a key only when a response already exists. A
concurrent second request ignores the `running` row and runs again. The API `idem()` helper
stores the key only after the mutation returns.

**How.**

1. **Table** (migration 4): `idempotency_ops(key TEXT PRIMARY KEY, scope TEXT NOT NULL,
   request_hash TEXT, state TEXT NOT NULL CHECK (state IN
   ('pending','done','failed','interrupted')), operation_ref TEXT, response TEXT, status
   INTEGER, owner TEXT NOT NULL, created_ns INTEGER NOT NULL, updated_ns INTEGER NOT NULL)`.
   Copy existing `idempotency` rows in as `done` with `request_hash NULL` (legacy: any
   payload replays). Keep the old table read-only for one release, then drop it in migration
   5 (not part of this plan).
2. **One helper**, `aelio/idempotency.py`:
   ```python
   claim(catalog, scope, key, request_hash, operation_ref) -> Claim  # .won | .existing(row)
   complete(catalog, key, response, status)                         # state=done
   fail(catalog, key)                                               # state=failed -> key reusable
   wait(catalog, key, timeout_s) -> row | None                      # poll 50 ms until done/failed
   ```
   - `claim` does `INSERT OR IGNORE` inside `catalog.tx()` and checks `rowcount`. If 0, it
     reads the row: a different `request_hash` (when both are non-null) raises
     `IdempotencyConflict`; otherwise it returns `existing`.
   - `request_hash = sha256(canonical JSON of scope + body + relevant headers)`.
   - `owner` is a per-process UUID. On `Services` start, `pending` rows from another owner
     become `interrupted` (crash recovery).
3. **Playground** (`services.send_message`):
   - Validate the input first. Then pre-generate `run_id` and `claim(...,
     operation_ref=run_id)` **before** `resolve_task`/`_run_task`.
   - `existing` + `done` ⇒ replay the stored response with `idempotent_replay: true`.
   - `existing` + `pending` ⇒ `wait(key, wait_s)`. If done in time, replay. Otherwise return
     `{"status": "running", "run_id": operation_ref, "idempotent_replay": true}` (HTTP 202).
   - `existing` + `interrupted` ⇒ return the interrupted run's state. **Never re-execute**: a
     refund may already have been issued.
   - `failed` ⇒ the key may be claimed again. Exceptions call `fail()`.
   - Keep `playground_messages` for the transcript, but it no longer provides idempotency.
4. **API** (`api.idem`): same flow.
   - Claim before `fn(key)`.
   - Status < 300 ⇒ `complete`.
   - 4xx ⇒ `complete` (a validation result is deterministic and replays).
   - 5xx or exception ⇒ `fail`.
   - Concurrent `pending` ⇒ wait up to 10 s, else 409 `idempotency_in_progress` with
     `Retry-After: 1`.
   - Hash mismatch ⇒ 409 `idempotency_key_reused`.
   - Audit every `idempotency_key=` call site
     (`grep -n "idempotency" aelio/api/__init__.py aelio/services.py aelio/jobs.py`). Jobs
     already use `UNIQUE(idempotency_key)`; add a concurrent test proving one job.
5. `docs/contracts.md`: document the semantics (states, 202/409 codes, payload-hash rule).

**Tests:** `test_f04_*`.
**Checklist:** M4.03 and the mutation-related M6/M7 evidence.

**Stage 4 exit:** `test_f03_*`, `test_f04_*` and `test_f09_*` pass without markers. Audit
probes: `refund_for_other_order: "block"`, `offered` contains both tools,
`duplicate_execution: false`. Commit per finding.

---

## 8. Stage 5 — Workflow runtime (F05, F06, M7.10, M7.11)

### 8.1 F05 — Timeouts, deadlines, retry budgets

**What is wrong.** `Dispatcher.dispatch` calls `spec.fn` directly, so `timeout_s` is unused.
Node `retry.max` is validated but never passed; dispatch uses `spec.max_retries`. The deadline
is checked only between nodes, `parallel` uses unbounded `join()`, and fallback gets no
remaining budget.

**How.**

1. **RunContext** (`control.py`): add `deadline: float | None` (absolute `time.monotonic()`),
   `remaining_s() -> float | None`, and `check_deadline()`, which raises `BudgetExceeded("deadline
   exceeded")`. Set it in `execute_or_fallback` from `limits.deadline_ms` on the workflow route,
   and from a setting `agent.deadline_ms` (default 30000) on the agent route. Fallback
   **inherits** the same deadline; it is never reset.
2. **Bounded execution:**
   - The Dispatcher owns a `ThreadPoolExecutor(max_workers=16, thread_name_prefix="aelio-tool")`
     and is shut down in `Services.shutdown`.
   - Each attempt is `fut = pool.submit(spec.fn, ctx.world, args)` with
     `fut.result(timeout=t)`, where `t = min(spec.timeout_s, node_timeout_s or ∞,
     ctx.remaining_s() or ∞)`. If `t ≤ 0`, skip the call: the outcome is `limit_reached`, the
     receipt is `failed` with reason `deadline`, and the tool is not called.
   - On `TimeoutError`: end the span with error `timeout`.
     - Read-only tool ⇒ treat as a transient `timeout` (retryable within budget).
     - Side-effecting tool ⇒ receipt `uncertain`, outcome `uncertain=True`, **no retry** (D8).
       Register `fut.add_done_callback(_late(...))`. When the call finishes, it updates the
       receipt's `result` JSON with `{"late": true, "late_ns": …, "final": "succeeded"|"failed"}`.
       On success it sets status `succeeded` and predicates, because the fact is now
       truly established. It also writes audit `tool.late_completion`.
   - Pool saturation: acquire a slot with a timeout of `t`; failing to acquire counts as a
     timeout.
3. **Retry budget.** Add `dispatch(..., max_retries: int | None = None)`. `None` means the
   agent path uses `spec.max_retries`. A workflow node passes `node.get("retry", {}).get("max",
   0)`. **An absent node retry means 0**, matching what the validator and the form display.
   The template already declares `retry: {max: 1}` where it wants one. Side-effecting tools
   are always 0, whatever is passed.
4. **Node timeout:** new optional node field `timeout_ms` (validator: int, 1 ≤ v ≤
   `deadline_ms`), passed to dispatch.
5. **Model nodes:** `ctx.check_deadline()` before the call. A live provider's `timeout_s` for
   this call is `min(provider.timeout_s, remaining)`; add a `timeout_s` argument to `compose`
   (fixture ignores it).
6. **Parallel:** `th.join(timeout=ctx.remaining_s())`. Branches still alive raise
   `WorkflowFallback("deadline exceeded in parallel: <branches>")`. Their receipts follow
   §8.1.2; late completions are recorded.
7. **Fallback** (`execute_or_fallback`): `carry` gains `budget: {"deadline_remaining_ms",
   "model_calls_remaining", "tool_attempts_remaining"}` and `receipts` (completed receipt ids,
   tool, resource, status). The agent adapter (`services._adapter` → `demo/agent.py`) must
   (a) skip re-running tools whose successful receipts are carried, (b) honor the remaining
   budgets, and (c) return `limit_reached`, "budget exhausted before fallback", when the
   deadline is already spent. Record the fallback's own cost in the run. That cost already
   counts toward the treatment arm (M7.10); re-verify it.

**Tests:** `test_f05_*`, plus: a fallback after a partial workflow does not repeat a completed
`get_preferences` (M7.10); an experiment report includes fallback cost.
**Checklist:** M7.01 (bounded retries/deadlines), M7.02, M7.10.

### 8.2 F06 — Clarification resume and restart recovery

**What is wrong.** Every `run_workflow` call starts at `defn["start"]`. Checkpoints store
`dumps(sorted(outputs))`, which is node **names** only. A waiting checkpoint is never
consumed.

**How.**

1. **Checkpoint state.** Write `checkpoints.state` after **every** node transition (including
   `model` and `validate`, which currently skip it) as canonical JSON:
   `{"outputs": {nid: value}, "ops": {nid: op_id}, "input_hash", "facts", "model_calls",
   "tool_attempts", "deadline_remaining_ms", "wait": {"node", "fields"} | null,
   "receipts": [...]}`. Keep `node_outputs` in sync for compatibility: the names list, as
   now.
   - Retention: outputs are tool results (catalog/preferences) and are operational data
     needed to resume. Set `expires_ns = now + setting("workflow.checkpoint_ttl_s", 86400)`.
     Clear `state` to `'{}'` when the checkpoint becomes `finished`/`fallback`/`expired`; a
     sweep in the grace loop expires stale ones.
   - Under the `redacted` retention profile, never store user prompt text in `state`; `input`
     is kept as a hash plus the structured request only. Document this in
     `docs/operations.md`.
2. **Resume.** At `run_workflow` entry, look for the newest checkpoint with `task_id ==
   ctx.task_id`, the same `workflow_id`/`version`, `status == "waiting"` and not expired.
   - Check that the new input supplies every `wait.fields` value (non-null). If not, re-write
     the same waiting state with a new `wf_run_id` linked by `resumed_from`, and return
     `waiting_input` **without executing any node**.
   - If yes, restore `outputs`, `ops`, counters and remaining budget. Set `inp` to the merged
     request (`services.resolve_task` already merges) and `cur = checkpoint.current_node`.
     Create the new `wf_run` with `resumed_from = old`, and mark the old checkpoint
     `status='resumed', resumed_by=new`.
   - The new run is a new run id (`run_seq + 1`, as the playground already does). Its trace
     carries `aelio.workflow.resumed_from`, so the graph shows the continuation.
   - The status vocabulary gains `resumed`; `checkpoints.status` has no CHECK constraint.
3. **Restart (M7.11).** Replace the blanket "interrupted" in `recover_interrupted`. For each
   `running` checkpoint with a stored `state`:
   - Resumable iff (a) no receipt for that task is `started` or `uncertain` for a
     side-effecting tool, and (b) `current_node` is not mid-side-effect.
   - Resumable ⇒ enqueue a `resume_workflow` job that runs a new run from `current_node`
     with the restored state and reason "resumed after restart". Resolve the
     `live_runs`/`live_tasks` rows accordingly.
   - Otherwise ⇒ `interrupted`, with a reason naming the uncertain receipts (today's honest
     behavior, now precise).
   - Checkpoints with an empty `state` (pre-migration) ⇒ `interrupted` as today.

**Tests:** `test_f06_*`, plus restart tests in `tests/test_durability.py`. Kill a workflow
mid-read-only step (subprocess or simulated by a `running` checkpoint and reopening
`Services`) ⇒ it resumes, completes, and does not repeat completed reads. Mid side-effect with
an `uncertain` receipt ⇒ `interrupted`, with the reason listing the receipt.
**Checklist:** M7.01, M7.11, M7.13 (persistence across restart).

**Stage 5 exit:** every `test_f0*` passes without markers. Run **Stage 7 in "repair release"
mode** now (§10).

---

## 9. Stage 6 — Completion work (mandatory, gated separately)

Run only after the repair release is accepted. Each item has its own commit, tests and
report entry.

### 9.1 M1.09 — Framework adapters on the unified path

**What:** `canonical._kind` recognizes only `gen_ai.operation.name` and Aelio attributes, so
OpenInference, OpenLLMetry, Pydantic AI and LangSmith spans become `operation`. The legacy
path (`events.convention`, `events._operation`, `_OI_KIND`) already knows these conventions.
**How:**
- Move the convention detection and operation mapping into a shared module,
  `aelio/conventions.py`, imported by both `events.py` and `canonical.py`.
- In `canonical._kind`/`_span_row`, when `gen_ai.operation.name` is absent, call
  `conventions.operation(span)` to get `chat/execute_tool/invoke_agent/...` and the tool name
  (OpenInference `tool.name`, OpenLLMetry `traceloop.entity.name`, and so on).
- Record `convention` in the row's diagnostics and on the source's `capabilities`.
- Spans whose convention is known but whose op cannot be mapped count as `unknown_kind`, with
  the convention name, shown on Connections.
**Tests:** post each of `testdata/frameworks/*.json` to the unified intake (`POST /v1/traces`),
then assert that runs exist with model and tool nodes, correct tool names, and no
`unknown_operation` reasons for mapped spans. The existing legacy `test_frameworks.py` must
stay green.

### 9.2 M3.07 — Retained-content semantic search

**What:** `features.semantic_search` is `False`. `index.py`/`embed.py` work on the legacy
store.
**How:**
- Add a job `semantic_index` that indexes only runs with `content_availability == "retained"`,
  using the text fields the retention profile kept.
- `HashingEmbedder` is the default (local, free). `OpenAIEmbedder` is used only when
  `AELIO_EMBEDDINGS=openai` **and** a budget setting is present, and the job records its
  spend.
- The index file lives in the workspace, stamped with `vector_stamp(embedder)` and an index
  version. A stamp mismatch ⇒ `IndexMismatch` ⇒ the UI offers a rebuild; it never silently
  mixes vectors.
- Add `GET /api/v1/search?q=&mode=semantic&limit=`, which returns runs with scores and the
  index stamp. It never starts indexing; with no index it answers 409 `index_missing`.
- Runs screen: a "Semantic (retained content)" toggle showing index status, "Build index"
  (explicit click, shows cost mode), and results. Set `features.semantic_search` to `True`
  when an index exists.
**Tests:** page load does not create an index or job; build then search returns the expected
run first on fixtures; stamp mismatch is reported; redacted-only workspaces report "no
retained content".

### 9.3 M5.06 — Large-graph collapsing

**What:** `graph.js` shows the first 200 nodes by layer, with "Expand all". The requirement is
collapsing with disclosed hidden counts.
**How:**
- Add a `collapse(data)` pass before layout when `nodes > LIMIT`.
  - (a) A retry chain (`retry_of`) becomes one node, "tool × N attempts".
  - (b) A dispatch batch with more than 8 members becomes one node, "batch: N tools
    (overlap)".
  - (c) A run of more than 10 consecutive identical-label nodes becomes one "label × N"
    node.
- Each collapsed node carries `hidden: [...]` and an "Expand" control, so a single group can
  be expanded.
- The notice reads "N operations hidden in K groups", with "Expand all" kept.
- The table view always lists every operation. SVG/JSON export state whether the export is
  collapsed or full.
**Tests:** Playwright test against a synthetic 1,000-op run (add a fixture generator in
`tests/browser/`): notice text, group expansion, table row count == 1,000, and SVG export
works. Assert no console errors.

### 9.4 F10 / M5.08 / M7.13 — Workflow form editor

**What:** the form edits only name and limits. The plan requires node editing for every node
type with typed reference selection; YAML is the advanced alternative.
**How:**
- Backend: `GET /api/v1/workflows/{id}/binding-options?version=&node=` returns the references
  valid at that node, computed by the validator's own logic (`workflows._check_ref` and the
  graph's upstream set): `input.<field>` with type, `nodes.<id>.output` for upstream nodes
  only, `facts.<name>` with type, and literal (typed). One source of truth: the JS must not
  re-implement the reference rules.
- Form, per node type:
  - **tool:** tool select from the registry; per-argument binding picker driven by the
    tool's input schema plus binding-options; `retry.max` (0–2, disabled for
    side-effecting tools with the reason); `timeout_ms`; `next`/`on_error` selects.
  - **model:** prompt version, inputs bindings, next.
  - **branch:** condition builder (fact select, op select filtered by fact type, value
    typed), `on_true`/`on_false`/`on_unknown`.
  - **parallel/join:** branches multi-select, join target, `requires`.
  - **validate:** evaluator, input binding, `on_pass`/`on_fail`.
  - **wait_input:** fields, resume.
  - **finish:** result binding.
  - **fallback:** nothing to set.
- Also: add node and remove node (removing clears dangling targets and shows the validation
  errors), start node select, and an eligibility builder using the same condition builder.
- Saving runs PATCH with `expected_revision` (exists). Validation errors highlight the node
  and field in the form.
**Tests:** Playwright test that adds a branch node, binds a tool argument to `nodes.x.output`
through the picker, sets `retry.max = 0`, saves, reloads (persisted), validates, and confirms
the YAML view reflects the change. API test for binding-options matching validator acceptance
on the template. Also re-run the M5.08 exploratory "every control does something" pass.

### 9.5 M5.04 — Comparison → experiment

**How:** the compare screen gets an action, "Evaluate as workflow", next to each non-baseline
execution variant in the recommendation family (the same condition as `variant.js`'s draft
button). It creates a draft from that variant (same API as `variant.js` L18–21). Then it opens
`newExperiment(ctx, {candidate: "workflow:<id>@<ver>", baseline: "agent", split: "holdout",
from_comparison: {variants, baseline, snapshot}})`. Store `from_comparison` on the experiment
record (`params`) and show it on the experiment page. If the draft fails validation, navigate
to the workflow's validation errors rather than starting an experiment.
**Tests:** a Playwright journey from compare to a completed experiment report that shows the
comparison provenance.

### 9.6 F11 — Browser crawl coverage (do this in Stage 1)

This is test infrastructure, so **fix it in Stage 1**: an evidence gap should not wait for
Stage 6.
- `crawl.py` L51: `/app/compare?family=product_recommendation&variants=<v1>,<v2>&baseline=<v1>`.
- After load, assert that the comparison table has ≥2 variant columns whose headers contain
  the variant labels, that the "Structure" row values differ between columns, and that the
  page does not contain "Choose at least two variants".
- Add a separate `compare-empty` target (`/app/compare`) that asserts the empty state.
- Generalize this into a table of required content per screen. Every crawl target gets a
  selector that must be present when populated, so "rendered without console errors" is no
  longer the only check.

---

## 10. Stage 7 — Release acceptance from a clean installation

Run at the end of Stage 5 (**repair release**) and again after Stage 6 (**full**).

1. Clean venv in `/tmp`: build the wheel (`python -m build`), install with
   `-c constraints.txt`, and run `aelio doctor`. Every command below runs from outside the
   source checkout.
2. `pytest` (full suite, incl. `tests/test_audit_regressions.py` and browser tests): 0
   failures, 0 xfail, 0 unexpected skips (`-rs` report).
3. `aelio verify --workspace <fresh>`. **Extend `verify.py`** with checks that exercise the
   repaired contracts end to end, so `verify` cannot go green while they are broken:
   - V-F01: serial-order variants are distinct in the demo data.
   - V-F02: a fabricated answer injected through OTLP is evaluated non-pass.
   - V-F03/F09: the MCP example runs observe and then enforce, with failed-verify and
     cross-order cases.
   - V-F04: concurrent same-key playground messages produce one run.
   - V-F05/F06: a clarification round-trip resumes; a zero-retry node makes one attempt.
   - V-F07/F08: a condition filter matches; a pinned snapshot is unchanged after new traffic.

   Report the count as N/N.
4. Crash and restart: kill `aelio serve` during a workflow run with a slow read-only tool
   (`--latency-scale` high), restart, and confirm the resumed completion (§8.2). Kill during a
   refund and confirm it is reported `interrupted`/`uncertain` and not repeated.
5. Migration: copy a v3 workspace produced by the baseline commit, run `aelio workspace
   migrate`, and confirm the backup exists. Refingerprint completes; old variant URLs resolve
   (superseded or split); `rev-<floor>` works and below-floor answers 410.
6. Browser: `walkthrough.py` (extend it with clarification resume, observe-mode MCP evidence,
   and a pinned-snapshot link), plus `crawl.py` at desktop/1024/768/390 × light/dark with the
   populated-content assertions. Inspect the compare screenshots by eye.
7. `scripts/perf_scale.py`: canonicalisation must not regress the plan's targets. Record the
   p50/p95 assembly time per run before and after F01. If the budget path triggers on the perf
   dataset, investigate before accepting.
8. Re-run both audit probe scripts. Expected: every `merged` is false, `refund_for_other_order`
   is block, offered has 2 tools, condition matches are 1, the snapshot returns the requested
   revision, `duplicate_execution` is false, timeout elapsed < declared + ε with
   `succeeded: false`, `attempt_count` is 1, the visible-answer evaluation is not `pass`, and
   wait_input `after_answer` is `completed`. Save the outputs under
   `out/acceptance/repair-probes-<date>.json`.
9. Update `docs/IMPLEMENTATION-REPORT.md`:
   - A new "Audit repairs" section listing each F-ID with files, tests, commands and results.
   - Reopened `Mx.yy` rows re-evidenced or left open with the exact reason.
   - Remove indirect-evidence claims. Keep fixture versus real-provider results separate:
     M6.10 stays **unverified** unless a budgeted live run is explicitly performed.
   - Update `docs/execution-checklist.md` boxes only where direct evidence exists.
   - Add a short "Resolution" note at the top of `docs/IMPLEMENTATION-AUDIT.md` that links
     the report. Do not edit the findings text.

**Completion standard:** every reproduced defect has a regression test that passes, every
mandatory item in scope is directly evidenced, and the clean-install journey (evaluation →
activation → clarification resume → fallback → restart → rollback) succeeds. Until then the
status stays **implementation incomplete**.

---

## 11. Do-not list

- Do not weaken, skip or delete a failing test to make a stage pass. Do not remove `strict` from
  an `xfail`.
- Do not rewrite stored variant ids, workflow sources, experiment records or audit entries.
  Alias them instead.
- Do not make observe mode "almost" passive. Any change to what the agent is offered is a bug.
- Do not retry side-effecting calls, and do not report a timed-out side effect as failed or
  undone.
- Do not re-execute work for an idempotency key whose first attempt may have had effects.
- Do not start paid indexing or provider calls from a page view or test. Do not use `.env`
  secrets.
- Do not reset or touch the user's existing workspaces, the demo shop database or telemetry
  spools. Use temporary workspaces.
- Do not mark checklist items complete on indirect evidence.

---

## 12. Execution checklist

Tick each box only with the evidence named in its row recorded in the implementation report.

**Step 0**
- [ ] R0.1 `.gitignore` covers generated and secret files; `git add -n` shows none
- [ ] R0.2 Branch `platform-repair` created; baseline commit made; suite still 659 passed

**Stage 1 — regression tests**
- [ ] R1.1 `tests/test_audit_regressions.py` with every test in §4.2, all `XFAIL` (strict)
- [ ] R1.2 F11: crawl uses `variants=`, asserts populated comparison, separate empty-state target (M5.04, M8.11)
- [ ] R1.3 Crawl targets carry required-content selectors

**Stage 2 — observation**
- [ ] R2.1 Migration 4 written; v3→v4 test; incompatible-version test still passes
- [ ] R2.2 F01 serial order kept in the execution fingerprint; tool fingerprint unchanged in kind (M2.04)
- [ ] R2.3 F01 individualization–refinement canonicalisation with twin reduction and budget (M2.07, M2.08)
- [ ] R2.4 F01 v3 versions; `refingerprint` job; `variant_aliases`; superseded/split resolution in API and UI
- [ ] R2.5 F07 typed condition comparison and validation (M3.04, M5.02)
- [ ] R2.6 F08 revision stamping for runs/assignments/evaluations; every analytic mutation bumps a revision
- [ ] R2.7 F08 as-of row source across all analytics methods; 400/410 validation; meta reports the resolved snapshot (M1.14, M3.16)
- [ ] R2.8 F08 cursors bound to snapshot and filter scope; copy-link includes the snapshot (M5.12)

**Stage 3 — evaluation**
- [ ] R3.1 F02 `answer_text_source`/`renderer_version` in the contract; all producers set them
- [ ] R3.2 F02 live provider renders visible text from claims; model prose kept as unverified `model_text`
- [ ] R3.3 F02 `visible_text_grounded` criterion, `check_prose`, unknown caps at `partial`; evaluator v2 with re-evaluation (M3.08, M3.09, M6.04)
- [ ] R3.4 F02 provenance badge in the run/session UI

**Stage 4 — action boundary**
- [ ] R4.1 F03 `aelio/prereq.py` shared by `PolicyGate` and the legacy `Gate`; contract test parametrized over both (M7.08)
- [ ] R4.2 F03 MCP outcome parsing (`error`, `isError`, structured/text payload, uncertain on exit)
- [ ] R4.3 F03 precedence `resource`/`predicate`/`max_age`; inventory-inferred binding; task scope; session-scope warning
- [ ] R4.4 F09 observe preserves inventory, records `would_withhold`; stdio list-then-call tests (M7.09, M7.17)
- [ ] R4.5 F04 `idempotency_ops` + helper; playground and API use atomic claims; crash → interrupted, never re-run (M4.03)

**Stage 5 — runtime**
- [ ] R5.1 F05 deadline on RunContext; bounded tool execution; side-effect timeout → uncertain + late result
- [ ] R5.2 F05 node `retry.max` and `timeout_ms` honored; an absent retry means 0
- [ ] R5.3 F05 bounded parallel join; model call timeouts; fallback inherits the deadline and receives budgets and receipts (M7.10)
- [ ] R5.4 F06 full checkpoint state after every node; TTL/retention rules documented
- [ ] R5.5 F06 resume at the saved node; unanswered clarification re-waits without rework; no repeated tools (M7.01)
- [ ] R5.6 F06 restart: resumable read-only checkpoints resume; side-effect-uncertain ones report interrupted with reasons (M7.11)
- [ ] R5.7 Repair-release Stage 7 run: all §10 steps green; report updated → **repair release accepted**

**Stage 6 — completion work**
- [ ] R6.1 M1.09 framework conventions mapped on the unified path; fixtures pass through intake
- [ ] R6.2 M3.07 retained-content semantic search: explicit, versioned, budgeted
- [ ] R6.3 M5.06 large-graph collapsing with hidden counts, per-group expand, full table
- [ ] R6.4 F10 workflow form editor for every node type with server-provided binding options (M5.08, M7.13)
- [ ] R6.5 M5.04 compare → draft → experiment with comparison provenance
- [ ] R6.6 Full Stage 7 run green; checklist and report updated → **full acceptance**

---

## 13. Ask the user only about these

- Any `.gitignore` or commit-content question in Step 0 where user files are ambiguous: list
  them and ask before committing.
- Running a **paid** live-provider experiment (M6.10) or paid embeddings (M3.07). Default: do
  not run them; mark them unverified.
- Changing any decision D1–D9.
- Something outside this plan that requires changing the product contract in
  `end-to-end-build-plan.md`.

Everything else is an engineering choice within this plan. Make it, record it in the report,
and continue.
