# Aelio data and API contracts

The contracts the implementation follows. Each schema is versioned in code and checked by tests;
the constant names are given so the doc can be checked against the source.

## Vocabulary

| Term | Meaning | Identity |
| --- | --- | --- |
| Session | One conversation/channel with a user. Holds several tasks. | `aelio.session_id`, else trace-derived |
| Task | One user objective: "recommend headphones under $150". A clarification continues the same task; an unrelated question starts a new task in the same session. | `aelio.task_id` |
| Run | One execution attempt of the agent for a task (one per user turn). A task waiting for input has several runs. | `aelio.run_id`, else `trace_id` (`identity_source = legacy_trace`) |
| Model turn | One model call. Tool calls it dispatches share its `aelio.model_turn_id` / `aelio.tool_batch_id`. | `aelio.operation_id` of the model span |
| Operation | Any node in a run: model call, tool attempt, gate decision, workflow step, routing. Retries are separate operations linked by `retry_of`. | `aelio.operation_id`, namespaced per source |

IDs are namespaced by source (`demo:`, `eval:`, `otlp:`, `imp<id>:` for file imports), so the same
`run_id` from two sources never collides, and URLs use stable IDs, never popularity ranks.

`identity_source` on every event records how identity was obtained: `explicit` (run and task
attributes present), `explicit_run_only`, or `legacy_trace` (trace id used as the run id).

## Lifecycles

- Run status (`analytics.RUN_STATUSES`): `running`, `completed`, `waiting_input`, `failed`,
  `cancelled`, `limit_reached`, `interrupted`, `unknown`.
- Task status: derived from its latest run. `waiting_input` while a clarification is open.
- Evaluation result (`analytics.EVAL_RESULTS`): `pass`, `fail`, `partial`, `unknown`, `waiting`.
- Job status: `pending`, `running`, `cancelling`, `succeeded`, `failed`, `cancelled`, `interrupted`.
  A job found `running` at start-up is marked `interrupted`; an interrupted experiment never
  qualifies a workflow for activation.
- Run mode: `agent`, `controlled_workflow`, `fallback`, `sandbox_evaluation`,
  `shadow_eligibility`.

**Completion is not success.** `run_status = completed` means the agent finished. Whether the
task was achieved is a separate, versioned evaluation (deterministic
`recommendation_correctness_v1`, human review, or none → `unknown`). Human reviews require
per-criterion reasons and supersede, never overwrite, earlier evaluations.

`recommendation_correctness_v1@3` (2026-10-03, IV01) adds the critical criterion
`constraints_match_request`: the result's `constraints_used` (category, budget, currency `USD`,
features) is rendered as a factual header, so it must equal the canonical request. A
clarification may omit the keys it is asking about but may not contradict the request. Results
evaluated under `@2` keep their recorded scope; `evidence_contracts()` treats experiments
produced under `@2` as stale, so they cannot qualify a new activation and active activations
that cite them are paused for review. Re-assembly supersedes `@2` deterministic evaluations
with `@3` rows; the old rows are kept.

## Canonical event schema (`canonical.EVENT_SCHEMA_VERSION = 9`)

One row per span/log, stored in Parquet parts and indexed in SQLite. Columns are
`canonical.COLUMNS`. Key groups:

- identity: `agent_id, deployment_id, session_id, task_id, run_id, operation_id, identity_source`
- structure: `kind, name, slot, parent_operation_id, model_turn_id, tool_call_id, tool_batch_id,
  batch_source, attempt, retry_of, consumes, links`
- time and status: `ts_start_ns, ts_end_ns, status, error_category, business_error`
- usage: `input_tokens, output_tokens, cached_tokens, usage_source` (`provider`, `fixture`,
  or as sent by the source; empty when missing, and missing is never shown as zero),
  `provider, model`
- control: `mode, workflow_id, workflow_version, workflow_node, activation_id, policy_id,
  gate_verdict, fallback_reason`
- content: `arguments, content, content_availability` (`retained`, `redacted`,
  `never_captured`), `retention_profile`, `redaction_version` (`redact/2`)
- provenance: `adapter` (`otlp-genai-aelio/1`), `source_id, batch_key, payload_hash, fixture,
  experiment_id`

Deduplication key is the event id derived from source, trace and span; the same span in a
differently named batch is the same event. A changed payload under the same id is recorded as a
conflict and surfaced in Overview → Data quality, not silently merged.

### Attributes an external agent can send

Standard OTel GenAI attributes (`gen_ai.operation.name`, `gen_ai.tool.name`,
`gen_ai.request.model`, `gen_ai.usage.*`) are enough to observe runs. These optional `aelio.*`
attributes make identity and structure exact: `aelio.session_id`, `aelio.task_id`,
`aelio.run_id`, `aelio.operation_id`, `aelio.model_turn_id`, `aelio.tool_batch_id`,
`aelio.consumes` (JSON list of operation ids whose output this one used), `aelio.retry_of`,
`aelio.run.status`, `aelio.family` (application label), `aelio.usage.source`.
See `examples/otlp_external_agent.py`.

## Execution graph (`evgraph`)

Nodes are operations. Edges carry `type`, `provenance` and `reason`:

| Type | Provenance | Meaning |
| --- | --- | --- |
| `dispatches` | declared | model turn issued this tool call (shared batch id) |
| `consumes` | declared | explicit data dependency (`aelio.consumes`) |
| `retry_of` | declared | retry of an earlier attempt |
| `contains` | declared | span containment |
| `inferred_match` / `inferred_dispatch` | inferred | matched without an explicit id; the run is marked with that reason |
| `observed_before` | observed | only time ordering is known |

Batch execution is classified from actual intervals as `single`, `serial`, `concurrent` or
`unknown`. Equal start times, missing timestamps, missing edges or equal hashes never make two
operations "independent". The workflow validator refuses parallel branches whose independence
is not declared.

Completeness reasons include `missing_end_marker`, `missing_start_time`, `missing_end_time`,
`clock_anomaly`, `exception_for_unseen_operation`, `inferred_dispatch`,
`uncertain_model_order`, `no_operations`, `usage_missing`. Incomplete runs keep their own
variant, separate from complete topologies.

Two fingerprints per run: the **execution variant** (model turns + tool batches + overlap
class; the default view) and the **tool strategy** (tool-only abstraction, kept for the legacy
view). Labels, ids, values, timestamps and model versions do not enter either fingerprint.

## Families

A family is versioned: objective, completion criteria, exclusions, examples, starting-condition
schema. Assignment priority (`families.METHOD_PRIORITY`): `app_label` (4) > `operator` (3) >
`rule` (2) > `semantic` (1) > `unclassified`. Assignment uses entry facts only, never the path
or outcome. An operator move that would override an application label is reported as skipped
in both preview and apply. Every assignment is audited.

## Workflows (`workflows.SCHEMA_VERSION = 1`)

YAML/JSON definition with `id, version, family, input_schema, output_schema, compatibility,
eligibility, limits, start, nodes`.

- Node types: `tool, model, branch, parallel, join, validate, wait_input, finish, fallback`.
- Bindings: `{ref: input.<field>}` or `{ref: nodes.<id>.output}`, type-checked against tool
  schemas.
- Eligibility facts (three-valued; an unknown fact never satisfies a guard):
  `budget_known, category_known, preferences_available, features_known, catalog_version,
  locale`. Operators: `eq, ne, gt, gte, lt, lte, in, known`.
- Limits: `deadline_ms` (active time), `max_model_calls, max_tool_attempts, max_fallbacks`,
  enforced by one shared budget with atomic reservations. Nodes may set `timeout_ms`.
- Validation rejects unknown tools/schemas, unresolved bindings, missing exits, unbounded cycles,
  undeclared parallel effects and more than 64 nodes.
- Fallback hands the original task, completed results, remaining budget and completed-action
  receipts to the agent. Fallback cost counts in the treatment's totals. A fallback reserves
  from the same budget; an exhausted deadline or fallback limit does not authorize it.
- Parallel branches are tool or model nodes. They continue only through their join. The first
  failing branch routes once to its `on_error`. A branch that has not finished by the deadline
  is closed, and its late result cannot satisfy the join or be checkpointed.
- A `nodes.X.output` reference is valid only where X has definitely succeeded on every path:
  success edges and joins make outputs available, error and branch edges do not.
- Retries: an omitted `retry` uses the registry policy, and explicit `retry.max: 0` means one
  attempt. The effective count is min(node, registry maximum), applied only to retryable error
  classes and only while budget remains. Side-effecting tools are retried only with an
  idempotency key and a status lookup.
- Timeouts (IV02, 2026-10-03): the effective timeout is min(tool or provider timeout, node
  `timeout_ms`, remaining deadline), and it also bounds waiting for the task/resource lock
  (`lock_timeout`, not dispatched). Isolation is explicit and never changed silently:
  - `thread` (default, reads and writes): a bounded worker. Work still queued at the deadline
    is cancelled and never runs (`not_started`). A running call is abandoned, not killed. A
    timed-out read is a retryable `timeout`. A timed-out write is `uncertain`, is never
    retried, and its eventual outcome is recorded on the receipt (`reconciled = "late: …"`). A
    late commit is published revoked, so it never authorises anything and the timed-out
    workflow stays timed out.
  - `cooperative` (local transactional writes; the fixture refund): runs in the caller with
    the attempt's deadline published through `tools.check_deadline()` / `remaining_s()`. The
    refund bounds its SQLite busy wait by the remaining time and checks the deadline before
    its INSERT, so `deadline` means nothing was written. Once committed, it succeeded.
  - `process` (pure reads): a killable worker, terminated on timeout.
  - `inline` (reads only): no bound. Registering a side-effecting tool `inline` is rejected
    with an actionable error before anything runs.
  `ToolSpec.public()` reports `bounded_wait`, `hard_timeout` and
  `deadline_checked_before_effect`. Shutdown is bounded: queued jobs and tool work are
  cancelled, running jobs get `timeout_s` (default 10 s) and are then recorded `interrupted`
  (a job that finishes later cannot overwrite that), and abandoned tool calls are not waited
  for. `Services.shutdown()` returns what was still running.

Workflow executions (`workflow_executions`, `aelio/executions.py`). Each workflow attempt at a
task gets an execution id (`wfx_…`), separate from the task id and run ids. It pins the
workflow id, version and content hash, the activation, and the tool-schema and catalog
versions.

- The checkpoint is the execution row: state (`running, waiting_input, completed, failed,
  cancelled, interrupted, uncertain`), revision, resume node, per-node states, retained output
  values, operation ids, input, facts, the pending clarification (fields, schema, expiry) and
  the budget used. It is written by compare-and-swap on `revision` after each durable node
  outcome and before a wait is shown.
- A continuation creates a new run under the same execution and task, and resumes at the
  saved node without re-evaluating routing. The playground message endpoint accepts
  `task_id` and `expected_revision`. Otherwise it continues the session's waiting task when
  the message is not an unrelated request. Invalid answers keep the execution waiting and
  return `field_errors`. Two different answers race on the revision, and the loser gets 409
  `revision_conflict`. Repeating the same key replays the original continuation. An answer
  only fills the waiting node's fields within the input schema; it cannot create
  policy-gate facts.
- Time: `deadline_ms` is active execution time and pauses while waiting. The clarification
  expiry (`workflow.clarification_expiry_s`, default 24 h) is separate. An expired question
  closes the execution (`cancelled`), and the next message starts a new task.
- Restart: running executions become `interrupted`, and downtime is charged to the
  interrupted segment. A clock that moves backwards never adds time. An execution that kept
  values, is still compatible, has time left and has no write at its resume point continues
  automatically in a new run (`workflow_resume` job). Completed nodes are not re-dispatched;
  an interrupted read is re-dispatched. A write with an unknown outcome makes the execution
  `uncertain`. A write that was applied after the last checkpoint makes it `interrupted`, and
  it is never repeated or guessed.
- Retention: fixture-world executions keep the allow-listed demo values. Other executions
  keep values only with `workflow.checkpoint_values`; otherwise the checkpoint stores names
  only and is not resumable. Checkpoints expire after 7 days. Pre-v7 names-only checkpoints
  migrate to `interrupted` with a legacy-format reason.

- Execution end state: a continuation that finishes in the workflow is `completed`; one that
  handed off to the agent (`reason` starting `fallback:`) is `failed` even when the fallback
  answer passed, so the task outcome and the workflow outcome stay separate. A `wait_input` node
  whose answer was accepted is `succeeded` in `node_states`.
- A `wait_input` node may set `prompt` (string); its `fields` must be input-schema properties.
  `limits.clarification_expiry_s` (60 s to 7 days) overrides the workspace expiry per workflow.

Authoring (`GET /workflow-capabilities`, descriptor `wfcap/1`): node types with their fields,
required markers (`!` in `workflows.NODE_FIELDS`) and help, workflow and limit fields, input
schemas, tools with argument schemas and retry maxima, eligibility facts and operators. The
console form editor is generated from it; unknown fields on a node or the workflow are kept,
shown read-only, and reported as validation warnings rather than dropped.

- `POST /workflows/check {yaml | definition}` parses and validates without saving and returns
  `{definition, yaml, content_hash, validation, references, saved: false}`. `references` lists,
  per node, the `input.*` and `nodes.*.output` refs available there (sibling parallel branches
  are excluded until their join). Unparseable YAML is 422 `invalid_yaml` with `fields.yaml`.
- `POST /workflows/check/impact {definition, node}` lists the nodes, edges and bindings that
  reference `node`, so a rename or delete can show what it affects. The editor never removes a
  dangling reference silently; validation reports it.
- `PATCH /workflows/{id}` takes `expected_revision` (409 on conflict) and an optional
  `Idempotency-Key` (`wf.save.{id}` scope). Editing a validated or active version creates a new
  draft version (`workflow.new_draft` audit row); a changed draft loses its validation hash.
- `GET /workflows` adds `version_info` `[{version, status, valid, variant_id}]` so Compare can
  tell executable, drafted and observed-only variants apart.

Activation (`activations` table) pins `workflow_id@version`, scope (family, agent,
`fixture_only`), percentage, a stable allocation salt, and the qualifying experiment id.
Allocation is a stable hash of the task id. Rollback atomically ends the activation; in-flight
runs keep the version they started with.

## Policies (`control`)

Rule types: `requires_predicate`, `deny_tool`, `max_calls` (enforceable) and `eventually`
(detection only, can never enforce). Modes: `observe`, `enforce`, `disabled`. A prerequisite is
satisfied only by a successful execution with the business predicate true, scoped to the same
task and resource. Verdicts: `allow`, `block`, `would_block`. Blocked calls do not execute and
are recorded with `executed = false`. Predicates are typed and allow-listed (`field` selector
of names and `[n]` indexes; ops `eq ne in gt gte lt lte exists`; `all`); a type mismatch is
false. Facts are bound to the registry version (`schema_version` prefix), honour `max_age_s`, and
can be revoked (`receipts.revoked_ns`, schema v8). `aelio/policycore.py` is the single decision
core: the platform `PolicyGate` (catalog receipts) and the MCP gate (`FactStore`) evaluate the same
rule through `evaluate_rule` and are checked against shared vectors. A call that satisfies an
in-scope rule for its tool records `allow` with that policy id and mode (reason `policy
satisfied`); calls with no applicable rule record `allow` without a policy. `GET /policies[/id]`
adds `counts` over all decisions, `missing_scope` (non-allow decisions whose task or resource was
unknown) and `surfaces`: the platform dispatcher and the MCP gate can enforce (detect for
`eventually`), observed OTLP agents are observe-only. `GET /gate-decisions` rows add
`missing_scope` and, for `requires_predicate`, `prerequisite {predicate, receipt}` with the newest
receipt for that task and resource at decision time (`receipt_id, run_id, tool, status, value,
created_ns, revoked_ns, revoked_reason`) or `receipt: null`. MCP gate decisions stay in the gate's
own store. MCP facts are also bound to the rule version (`<rule id>@<version>`). A fact recorded
under one version of a rule never satisfies a changed version, so editing a rule
re-requires its prerequisite. In observe mode the MCP gate leaves `tools/list` unchanged and
lets every call through. It records what enforcement would have withheld from the listing
(`aelio.gate.tools_would_withhold`) and the calls it would have blocked (`would_block`).
**Call caps (IV04, schema v10).** `max_calls {tool, limit}` caps dispatched attempts of the
tool per task, across runs, contexts, resources and retries. Each attempt under an enforcing
cap takes a `tool_attempt_slots` row in the same write transaction that counts existing slots
(plus pre-v10 receipt attempts), and only if every applicable enforcing cap still has room;
otherwise nothing dispatches. Each retry needs its own slot. A slot is released only when the
attempt provably never dispatched (budget refused it); dispatched failures and uncertain
attempts stay consumed. Consumption is counted by policy id, so editing a policy does not reset
a task's use. An unknown task identity cannot satisfy or bypass a per-task cap: the call is
blocked. Observe-mode caps never reserve, withhold or block; they record `would_block`. The MCP
gate has no `max_calls` rule type (its cost rule caps consecutive repeats), so cap parity does
not apply there.

**Attempt authority (IV05, schema v10).** Each workflow node attempt is granted a
`node_authority` row. Abandoning a parallel branch, falling back, sealing the execution,
finishing the run and restarting the process revoke it durably before the competing state is
published. The dispatcher checks it in the same write transaction that publishes the
receipt's predicate: a revoked attempt's result is kept (status, predicate, result hash) for
audit, but the receipt is published with `revoked_reason = "late: …"`, so it can never satisfy a
prerequisite. Authority is separate from the checkpoint revision, so a sibling's checkpoint
never invalidates legitimate parallel work, and an on-time result keeps authorising its own
task and resource only. Agent-path calls carry no authority and are their own segment.

Legacy MCP precedence rules are translated explicitly and labelled `verified_scoped`, `completed_scoped` or
`completed_in_task`. Historical preview replays recorded calls and says it is
not a counterfactual outcome or a measured false-positive rate.

## HTTP API (`/api/v1`)

Envelope: `{"data": ..., "meta": {"snapshot_id", "live", "revision", "generated_at", "total"?,
"next_cursor"?}}`. A live read has `snapshot_id: null`, `live: true` and the catalog `revision`
label (`rev-N`), which cannot reproduce the view.

Snapshots (`aelio/snapshots.py`, catalog v9). `POST /api/v1/snapshots {view, filters, pin?,
ttl_s?}` materializes, in one write transaction, the ordered member run rows (revision, family,
evaluation, usage, cost, identity), associated task outcomes and variant records for one of the
views `runs`, `variants` (needs `family`) or `compare`, and returns an opaque
`snp_<20 hex>` id. Filters are normalized per view (keys the view does not use are dropped;
`runs` defaults `sort=start`, `order=desc`). Any request carrying `snapshot` reads only the
copied rows:

- `GET /runs?snapshot=`, `GET /families/{id}/variants?snapshot=`, `POST /comparisons` with
  `filters.snapshot`, `GET /exports?snapshot=` and the drilldown `GET /runs/{id}?snapshot=`
  (frozen row, captured graph revision, plus `snapshot.current` for comparison).
- Errors: not an `snp_` id 400 `invalid_snapshot`; unknown 404 `snapshot_not_found`;
  expired or deleted 410 `snapshot_gone`; different view or filters 409
  `snapshot_scope_mismatch`; over `snapshots.max_rows` (100 000) 413 `snapshot_too_large`.
  A drilldown to a run that is not a member is 409 `run_not_in_snapshot`. A member run deleted
  after capture is 410 `run_removed` with `fields.availability: "deleted"`. Its frozen
  summary row stays in the snapshot, but its graph and content are gone.
- Cursors are bound to their scope: a snapshot cursor carries the snapshot id, filter hash and
  sequence; a live cursor carries the filter/sort hash. A cursor used with any other snapshot,
  filter or sort is 409 `cursor_scope_mismatch`.
- `meta.new_data_available` says the catalog has moved since capture; nothing refreshes a
  snapshot. Refresh means creating a new one.
- Unpinned snapshots expire after `snapshots.ttl_s` (7 days; 60 s to 90 days per request) and the
  newest `snapshots.max_unpinned` (200) are kept; collection runs at startup and on create, and
  leaves a tombstone so an old id answers 410. Pinned snapshots (`POST …/pin`, or an experiment
  created with `source.snapshot_id`) do not expire and cannot be deleted until unpinned.
- Snapshots copy no content bodies (`search_text`, `result`); drilldowns read currently retained
  content, so retention and deletion still apply.
Errors: `{"error": {"code", "message", "fields"?, "retryable", "request_id"}}` with HTTP
400/401/403/404/409/413/422/500. Invalid filters are 422.

Mutations require same origin plus the `X-Aelio-CSRF` token from `GET /config`; edits take
`expected_revision` and return 409 on conflict. Lists use cursor pagination with stable
ordering. There is no free-form SQL endpoint.

Durable operations (`operations` table, `aelio/operations.py`). Every mutation that receives an
`Idempotency-Key` is one logical operation, keyed by `(scope, key)`:

- The reservation row commits before any work (`INSERT … ON CONFLICT DO NOTHING`), so two
  threads, connections or processes with the same key produce exactly one execution.
- The winner claims it (`pending → running`, compare-and-swap, fresh fencing token). Completion
  and failure compare the token, so a worker that lost ownership cannot publish a result.
  Metadata mutations complete inside the same transaction as the mutation and its audit row.
- Same key and same request: the recorded response is replayed (`meta.idempotent_replay`), a
  recorded 4xx is replayed as the same error, and an operation still running answers 202 with
  `meta.operation_id` and `meta.poll`. Poll `GET /api/v1/operations/{id}`.
- Same key with a different request body: 409 `idempotency_conflict`.
- Startup recovery: never-claimed reservations become `interrupted/not_dispatched` and may be
  retried with the same key; running ones become `interrupted`, and their reserved entities
  (run, receipts) carry the recovered outcome. A running operation that had recorded its
  dispatch milestone becomes `uncertain` instead.
- Reopening (IV03, 2026-10-03): a finished operation runs again under the same key only with
  proof that no work escaped: `recovery = not_dispatched`, or `rolled_back` (a metadata-only
  API mutation whose 5xx failure rolled its transaction back). An error status alone never
  reopens. A playground message records `reserved.dispatched_ns` before the runtime runs and
  `reserved.outcome` when it returns; a failure after dispatch ends `uncertain`, and a retry
  with the same key publishes the recorded outcome, or the run's durable record once it is
  terminal, under a fresh claim. It never runs the agent again; with no durable outcome it
  answers `uncertain` with the reason.
- Playground messages always reserve (a key is generated when none is sent). `?wait=` (0–60 s)
  bounds how long the request waits before answering 202.
- The console client reuses one key across network failures and 5xx retries of the same
  action, and polls 202 operations to completion.

Tool receipts (`receipts`): intent before dispatch (tool, schema version, argument hash, effect
`read|write`, resource, downstream idempotency key, operation and execution ids), then
transport outcome, business outcome, result hash and attempts. Side-effecting tools are never
retried automatically. A write whose response was lost is `uncertain`. Before the next write
on the same tool and resource, Aelio reconciles it through the tool's status lookup
(`ToolSpec.reconcile`, e.g. refund by idempotency key): found means `succeeded` (applied),
absent means `failed/not_applied`, a lookup error keeps it uncertain. Without a lookup, the next
write is blocked (`uncertain_prior`) until a person resolves it. Startup settles receipts left
`started` by a crash the same way, and only against the world the run executed in.

Shipped guarantee for the fixture refund: the effect and its receipt are **not** one
transaction. The fixture world is a separate SQLite store from the catalog, and Aelio never
describes those two commits as atomic. Instead the effect store owns a durable idempotency record
(`refunds.idempotency_key` is `UNIQUE`, so a repeat of the same key cannot write twice), and the
receipt is reconciled against it through `ToolSpec.reconcile` as described above. A crash
between the two commits leaves the receipt `uncertain` until reconciliation settles it. The effect
itself happens at most once per key.

Evidence on reads: variant metrics carry `outcome_counts {tasks, pass, fail, partial, unknown}`
and `usage_coverage {runs, tokens_known, cost_known}`, so a cost or pass rate is shown with its
denominator and an unknown stays unknown. `GET /runs/{id}` adds `receipts` (no result bodies) and
`execution` (the task's latest workflow execution); `GET /tasks/{id}` adds `receipts`.

Content search (`aelio/search.py`, catalog v9). `GET /search/backends` reports `lexical` (offline
hashing, always available, labelled lexical) and `semantic` (embedding provider; `available`
with a `reason` when not configured). Indexing is explicit: `POST /search/indexes {backend,
max_texts?}` (202, idempotent, `search.index` scope) starts a job; `GET /search/indexes[/id]`
reports progress and the published generation (provider, model, dimension, docs). Search reads
only one backend's published generation: `GET /search?q=` is lexical only (semantic is 405
`explicit_search_required`, so a page load never sends text to a provider) and
`POST /search {q, backend, filters, limit}` runs either. Results carry run, family, snippet or
`snippet_availability`, and provenance (run revision, retention profile, redaction version,
model). Run deletion, content changes and stricter retention remove indexed documents.

Live updates: `GET /events` (SSE) and `GET /events/poll?cursor=`. Without a cursor the stream
starts at the current sequence. An expired cursor produces an SSE `reset` event, or
`expired: true` from the poll endpoint, and the client refetches.

Routes: `config, overview, agents, deployments, families[/{id}[/variants|/map|/tasks|
/assignments]], variants/{id}, comparisons, snapshots[/{id}[/pin|/unpin]],
search[/backends|/indexes[/{id}]], operations/{id}, runs[/{id}[/graph|/spans]], tasks/{id}
[/evaluations], sessions/{id}, datasets[/{id}], experiments[/{id}[/report|/cancel]],
workflows[/check[/impact]|/{id}[/validate|/evaluate|/activation-review|/activate|/pause|
/rollback]], workflow-capabilities,
policies[/{id}[/mode|/preview]], gate-decisions, audit, jobs[/{id}[/cancel]], demo/benchmark,
tools, playground/{sessions,messages,runs/{id}[/cancel],catalog}, connections[/test|/token],
imports, settings, maintenance/reindex, diagnostics, exports, events[/poll]`.
OpenAPI is served at `/api/v1/openapi.json`. Intake is OTLP/HTTP at `/v1/traces`, `/v1/logs`,
`/v1/metrics` (JSON or protobuf).

## Storage

`<workspace>/workspace.json` (marker: `kind` `standard` or `acceptance`), `catalog.sqlite`
(schema `catalog.CATALOG_SCHEMA_VERSION = 9`, forward migrations in `catalog.MIGRATIONS`; a
newer schema is refused with a diagnostic), `parts/` (Parquet), `spool/` and `staging/`
(crash-safe intake), `backups/`, `exports/`, `demo/` (fixture world), `scratch/` (per-case
worlds, cleared on start).

The `parts` table stores each part's file name, not an absolute path; readers resolve it under
the workspace's own `parts/` directory (`Workspace.part_path`). Rows written by older versions
with absolute paths resolve by base name the same way, so a copied, moved or restored
workspace reads its own parts and intake recovery never treats them as orphans.

Opening a workspace whose catalog has an older schema (any command, including `aelio serve`)
first takes an online backup under `backups/<stamp>/` (`migrate.backup`, recorded as
`Workspace.upgrade_backup`) and only then applies the forward migrations; a catalog already at
the current schema is opened without a backup.

`aelio workspace restore` keeps the backed-up schema version (see `docs/operations.md`); it
refuses a backup that fails an integrity check or has a newer schema than this Aelio, and
`aelio workspace migrate` refuses a newer catalog before taking any backup.

## Packaging

The wheel contains the console assets, demo fixtures and scenario manifests inside the `aelio`
package, and installs the integration examples (`mcp_gate_demo.py`, `fake_mcp_server.py`,
`mcp_refund_rules.yaml`, `otlp_external_agent.py`, `runtime_integration.py`, and
`fixtures/external_agent_trace.json`) under `<prefix>/share/aelio/examples`. The `accept`
extra (`web,test,full,shop-demo,demo` plus `ruff` and `build`) is the tested acceptance
environment, pinned by `constraints-acceptance.txt`.

## Intentional changes from the legacy behaviour

- **Model turns are part of execution identity.** The old fingerprint was tool-only, so a path
  with an extra planning call looked identical. The tool-only fingerprint is kept as the
  separate "tool strategy" view and through the legacy CLI.
- **Independence is unknown unless declared.** The old IR treated missing edges or overlapping
  timestamps as parallelism. Now that is only `observed_before` or `concurrent` evidence and
  never authorises parallel execution.
- **Success is not inferred** from "the agent replied" or "a terminal tool ran". Unevaluated
  tasks are `unknown`.
- **Stable IDs replace rank-based URLs** (`/variants/{variant_id}`, not "variant #2").
- Legacy commands `aelio ingest | analyze | index | store | generate | triage | apply |
  revert | dismiss | drift | console` and `aelio-gate` keep working; `start.sh --legacy` keeps
  the old static report flow. Their tests are retained.
