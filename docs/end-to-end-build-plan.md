# Aelio end to end implementation plan

This is the implementation contract for the agent taking over Aelio. Build a working local product that observes agent execution, groups comparable requests and execution variants, evaluates their outcomes, and runs an explicitly selected conditional workflow with an agent fallback. Deliver the backend, unified frontend, demo, integrations, migration, tests, packaging, and operating instructions. A graph visualization alone does not satisfy this plan.

Prepared on 2026-10-01 against commit `920fda5`. Proposed behavior below is a specification, not a claim that it already exists. Read [agent-handoff.md](agent-handoff.md) first and record completion in [execution-checklist.md](execution-checklist.md). The user requested a complete build handoff; the implementation itself has not been performed by the author of this plan.

For this requested build, this document supersedes conflicting product scope and semantic assumptions in the older `aelio-build-plan.md`, `aelio-spec.md`, and `IR-SPEC.md`. Preserve those files as historical context until the implementation agent updates their compatibility notes. This does not override applicable repository instructions or later user decisions.

## 1 Product boundary and completion promise

The completed release must let the user start one application, exercise a shop agent without an API key, see real executions arrive, group them by objective and starting conditions, compare variants, inspect the underlying evidence, evaluate a candidate workflow, activate it for eligible demo traffic, observe fallback behavior, and roll it back. It must also accept external compatible OTLP traces and demonstrate the existing MCP gate integration.

Keep the product name Aelio and existing package names. Treat “transmitter” as the user's description of the idea, not an instruction to rename the repository.

The first supported deployment is one local workspace, one application process, one metadata writer, and multiple observed agents. Listen on loopback by default. Package the app so it runs from an installed wheel, independently of the repository's demo directory. A configured real model is supported as an optional mode. No paid API call is required for installation, the deterministic demo, or acceptance tests.

This release includes observation, comparison, conditional workflow execution, and rollback. It does not include hosted multitenancy, enterprise accounts, arbitrary autonomous workflow synthesis, automatic promotion on production traffic, or a claim of universal agent compatibility. These are explicit scope boundaries, not excuses to leave the specified local product unfinished.

The core user journey is:

```text
Start application → Open Playground → Run task → Open run evidence
→ Open query family → Compare execution variants → Create workflow draft
→ Validate and evaluate → Activate for eligible demo tasks
→ Inspect controlled runs and fallbacks → Roll back
```

## 2 Existing implementation and required changes

Use these modules as starting points. Verify behavior through tests; neither a docstring nor an old checked box establishes completion.

| Existing area | Evidence in repository | Required direction |
| --- | --- | --- |
| OTLP intake and redaction | `aelio/intake.py`, `loaders.py`, `convert.py` | Keep compatible adapters and retention settings; strengthen durable import and cross-batch assembly |
| Canonical events | `aelio/events.py` | Extend with stable task/run identity, links, lifecycle, evidence provenance, and usage provenance |
| Parquet analytics | `aelio/store.py`, `query.py` | Keep Parquet and DuckDB; migrate additively and introduce consistent query snapshots |
| Graph representation | `aelio/ir.py`, `IR-SPEC.md` | Preserve legacy fingerprints; add execution identity including LLM boundaries, explicit dependencies, and uncertainty |
| Variants | `aelio/variants.py`, `crosstab.py` | Replace rank-based identity in new APIs with stable fingerprints; reconcile all new screens through one aggregation service |
| Query search and spheres | `embed.py`, `index.py`, `spheres.py` | Reuse search; add explicit versioned families, assignments, and starting-condition cohorts |
| Session evidence | `sessiondetail.py`, `messages.py`, `console.py` | Reuse evidence extraction; adopt consistent task/run/model-turn language |
| Metrics and findings | `metrics.py`, `pricing.py`, `findings.py`, `severity.py`, `insights.py` | Preserve useful calculations; audit denominators, uncertainty, outcome assumptions, and recoverable-spend claims |
| Process visualization | `processmap.py`, `processmap_js.py`, `graph.py` | Reuse layout and interaction ideas; separate actual-run graphs from aggregate transition maps |
| Policy gate | `aelio_gate/gate.py`, `proxy.py`, `server.py` | Keep MCP compatibility; distinguish attempts from successful prerequisites and support task scope and observe mode |
| Policy preview and history | `preview.py`, `policy.py`, `ledger.py` | Preserve rule evaluation engine; relabel historical estimates; consolidate new app control state |
| Shop demo | `demo/shopapp/agent.py`, `tools.py`, `db.py`, `server.py` | Keep provider/tool adapter concepts; add deterministic provider, recommendation tools, task identity, and runtime hook |
| Existing UI | `demo/shopapp/dashboard.html`, `aelio/console.py`, `dashboard.py`, `console_css.py`, `console_js.py` | Replace overlapping live application shells with one application; retain static report compatibility |
| Existing commands | `aelio/cli.py`, `start.sh`, `pyproject.toml` | Keep documented legacy commands; add installable application and demo commands |
| Test suite | `tests/`, `.github/workflows/ci.yml` | Retain useful regressions, explicitly migrate obsolete semantics, and add real browser/runtime acceptance |

Concrete code-review findings to address and verify:

1. `variants.variant_table` groups `Case.path` and labels rows by frequency rank. A saved URL cannot use `V1` as durable identity.
2. `ir.PATH_BEARING` omits model calls. This is acceptable for a legacy tool abstraction, but insufficient for the requested execution comparison.
3. `ir.build_graph` sets `end_ts=e.ts`, rather than preserving the available end time, and sets operation failure from a gate verdict rather than also preserving event failure. Correct and test both.
4. Current graph heuristics use value matching, timestamps, and intervening model calls. These do not establish all dependencies or prove safe parallelization. Existing tests that equate “no intervening LLM” with independence need an explicit semantic revision.
5. The shop agent marks an outcome resolved when it has steps or reply text. The variant table also infers resolved from a terminal activity. Neither is a verified business outcome.
6. `abstract` defaults to session-level cases, while parts of the console use runs and alias them as turns. Introduce one vocabulary in the new product and compatibility aliases at the old boundary.
7. The demo accepts multiple model tool calls but executes them in a Python `for` loop. A model batch and actual concurrent tool execution are different facts.
8. The demo dispatch records a tool in gate state before the function executes. A prerequisite must not become satisfied merely because it was attempted or returned a business error.
9. Batch file names and an append-then-manifest sequence do not guarantee span deduplication or crash-safe ingestion. Test the crash window and resubmitted spans under new file names.
10. Some current API query and UI implementations are demo conveniences. Do not expose unrestricted database queries, compose HTML from trace content, or build the new console as an iframe inside the old one.

`Aelio Findings — Documentation.md` was already untracked at handoff preparation. It is user material. Preserve it and use it as background; do not turn every listed finding into a required feature or adopt unsupported savings claims.

## 3 Architecture and implementation choices

Use Python for ingestion, analysis, API, evaluation, and runtime. Use FastAPI for the unified API and application host, DuckDB over Parquet for analytical queries, and SQLite for transactional metadata. Use HTML, CSS, and browser ES modules for the frontend, served by the same application. Reuse existing design tokens and SVG graph work. Do not add a second frontend framework or a graph database for this release.

```text
External OTLP exporters                    Demo and integrated agent
          │                                  │        ▲
          └──────────┬───────────────────────┘        │ runtime hook
                     ▼                                │
        Intake → redaction → durable spool      Workflow runner
                     │                          + shared tool gate
                     ▼                                │
          Normalization and assembly ◄───────────────┘
                     │
           Parquet events + SQLite catalog
                     │
       Run graphs → stable variants → family cohorts
                     │
             Shared analytics services
                     │
          FastAPI JSON API + SSE notifications
                     │
              Unified browser console

Evaluation worker → isolated fixture world → same runner and telemetry
```

Suggested ownership layout, adjusting only when an existing module is a better home:

```text
aelio/
  events.py, store.py, ir.py, variants.py       existing core extended
  identities.py, assembly.py, catalog.py       identities and durable metadata
  families.py, outcomes.py, analytics.py       semantic grouping and calculations
  evaluations.py, jobs.py                     evaluation and durable jobs
  workflows.py, runtime.py                    workflow schema and interpreter
  app.py                                     app factory and lifecycle
  api/                                       versioned API routers and DTOs
  services/                                  application services shared by API/CLI
  web/index.html, web/styles.css              one application shell
  web/app.js, web/api.js, web/router.js        ES module application infrastructure
  web/components/, web/screens/               reusable views and screen modules
  demo/                                      installed deterministic shop adapters
aelio_gate/                                  shared policy runtime and MCP adapter
tests/                                       unit and integration coverage
tests/browser/                               Playwright Python acceptance
testdata/recommendations/                    fixture worlds and scenario manifests
docs/                                       architecture, operations, and acceptance evidence
```

Use an application factory; avoid import-time database seeding, provider creation, server startup, and global process-wide session state. Inject provider, clock, tool registry, workspace paths, and repositories. Run blocking analytics and jobs off the async request loop. Limit background job concurrency and provider concurrency separately.

Use a `web` optional dependency extra for the installed app, a `test` extra for full acceptance dependencies, and retain existing extras. Pin a tested dependency set in a constraints/lock file and record the Python version used. Preserve the declared Python 3.10 compatibility unless it proves incompatible and an intentional supported-version migration is documented and tested.

## 4 Domain model and identity contract

### 4.1 Units and lifecycle

| Entity | Definition and identity |
| --- | --- |
| Workspace | Local data root and configuration. Contains multiple agent deployments; no hosted tenant boundary claimed |
| Agent | Stable application-supplied identifier and human name |
| Deployment | Agent version, prompt version, tool schema version, environment, provider/model configuration |
| Session | Conversation container. `session_id` remains stable across multiple tasks |
| Task | One objective, possibly spanning clarification runs. Explicit `task_id`; never merge tasks solely by prompt similarity |
| Run | One invocation processing an input or resumption. Stable `run_id`; belongs to task/session when known |
| Model turn | One model request and its generated tool requests; explicit turn ID or marked inferred association |
| Operation | One observed operation instance, including each retry attempt; stable operation ID |
| Variant | Versioned structural identity, separate from membership in any query family |
| Family | Versioned definition of objective and completion criteria, independent of observed execution route |
| Cohort | Family plus an explicit starting-condition filter and deployment filters |
| Outcome evaluation | Versioned evidence about task success, with evaluator and coverage |
| Workflow | Versioned executable definition with eligibility, typed bindings, branches, checks, and fallback |
| Activation | An immutable decision to route a scoped fraction of eligible tasks to a workflow version |

Run status: `running`, `completed`, `waiting_input`, `failed`, `cancelled`, `limit_reached`, `interrupted`, `unknown`. A terminal span does not imply a successful task. Task status: `open`, `waiting_input`, `completed`, `failed`, `cancelled`, `unknown`. A task may have several completed runs while it remains open.

Evaluation result: `pass`, `fail`, `partial`, `unknown`. Record application-reported outcome separately from evaluated outcome. Use `unknown` if no usable evaluator evidence exists; use `partial` only when an evaluator establishes partial fulfillment. A runtime error may be recovered without failing the task.

For enriched telemetry, the application supplies task/run IDs. For legacy telemetry, derive a namespaced run from a root invocation span or trace, with its identity source recorded. If identity is ambiguous, keep the record incomplete. Do not derive stable public IDs from file order, mutable chronological indices, prompt hashes, or variant rank. Do not invent cross-run task links from proximity alone. Legacy `case_id#run_index` aliases may resolve within a versioned import snapshot.

Scope all lookups by workspace and agent/source namespace so identical trace IDs from distinct imports cannot silently collide. Names, currency amounts, secrets, or customer IDs must not enter a structural fingerprint.

### 4.2 Canonical event extensions

Add columns compatibly and document a new schema version. Keep old columns readable. JSON fields use a validated canonical encoding; make frequently filtered fields typed columns.

| Field group | Required fields or behavior |
| --- | --- |
| Identity | `event_id`, `agent_id`, `deployment_id`, `session_id`, nullable `task_id`, `run_id`, `operation_id`, identity provenance |
| Trace association | Existing trace/span IDs plus `parent_span_id`, span links, model turn ID, provider tool-call ID, tool batch ID |
| Operation | Kind/name, attempt ID, retry-of operation, parent operation, start/end, status, error category |
| Lifecycle | Explicit completion reason, root operation association, terminal evidence, data completeness |
| Versions | Event schema, normalization adapter, fingerprint version, prompt/model/tool configuration |
| Dependency evidence | Declared input/result references and content/context references where available; source of each relation |
| Usage | Existing input/output/cache fields; usage source `provider`, `fixture`, `estimated`, or `unknown`; auxiliary counters must not be double-counted |
| State | Allowlisted starting facts or reference to a versioned state snapshot; source and capture time |
| Control | Execution mode, workflow/version, activation, policy version, gate decision, fallback reason |
| Retention | Retention profile and redaction policy version; evidence locations and retained/redacted/never-captured availability |

An OTLP span may yield more than one canonical lifecycle event. Make `event_id` include the semantic event slot, not just span ID. Repeated delivery of the same source span and slot is idempotent. Treat genuinely revised data as a revision; record conflicts rather than arbitrarily double-counting or overwriting a different payload.

### 4.3 Transactional metadata

SQLite holds migrations, workspace/source configuration, ingestion batches, published part catalog, identity mappings, task/run summaries, family versions and assignments, evaluations, job progress, workflow versions, activations, runtime checkpoints, and audit actions. Use foreign keys and uniqueness constraints, WAL mode, explicit transactions, and one supported writer process.

Parquet is the canonical analytical event store. SQLite is the authoritative control/configuration store. Derived graphs and summaries can be rebuilt from committed events and metadata. Cache them by data revision plus algorithm version. Do not maintain independent authoritative family/workflow definitions in both JSON sidecars and SQLite. Provide one-time idempotent import of existing spheres and ledger entries with source provenance.

Use optimistic revisions for edits. Published workflow, family-definition, and evaluator versions are immutable; edits produce new versions. An audit entry records actor, action, before/after references, time, and request ID. The local actor is a workspace operator, not a fabricated authenticated enterprise identity.

## 5 Ingestion persistence and migration

The intake acknowledges an accepted batch after a redacted spool file is durably committed and cataloged. Normalization may follow asynchronously; distinguish accepted, processing, committed, and failed states in the UI. Bound body size, queued bytes, and worker concurrency. Invalid payloads get a useful 4xx response; overload gets an explicit retryable response. Export failures must not break the observed agent in observation mode.

For each batch, use a stable content/batch key. Normalize into a staged Parquet part, fsync and atomically rename it, then transactionally publish the part and advance the data revision. Queries enumerate published parts from the catalog, not every file in a directory. Deduplicate event identities across batches. Use a single ingestion writer for this release.

Recovery must handle a crash before writing, during staging, after rename but before catalog commit, and after commit but before acknowledgement. Reconcile orphan parts by batch identity. A retry cannot publish a second copy. If normalization produces no events, preserve that batch's diagnostic counts without manufacturing a run.

Assemble runs across batches. Exception logs can arrive before or after their spans. Late events revise completeness and invalidate affected graphs, family/variant aggregates, and outcome views. Do not repeatedly create agent start/finish rows just because a trace is split across exports. An end marker with missing predecessors is incomplete, not fully known. Never infer causal order only from network arrival order.

Support existing JSON/protobuf OTLP inputs and existing framework fixtures. Keep supported metrics ingestion semantics explicit; metrics do not establish run identity. Record unknown operation kinds and dropped/truncated content. Error records should be useful without persisting raw secret-bearing payloads.

Migration requirements:

1. Provide `aelio workspace migrate --workspace PATH --dry-run` with a report and backup location.
2. Never overwrite the existing demo store or user traces automatically. Import them into a new workspace on explicit command.
3. Read old Parquet with missing columns as unknown; do not assign fictional model turns, outcomes, or dependencies.
4. Preserve original fingerprints as `legacy_*`; compute new versioned fingerprints alongside them.
5. Report ambiguous old session/run boundaries. Make the ambiguity visible in run detail and disable incompatible comparisons.
6. Import sphere definitions and action history idempotently. Imported embedding neighborhoods are suggestions until a family definition is established.
7. Verify reimport, restart, rollback from backup, and field preservation against golden legacy fixtures.

Default imported-data retention is `redacted`. Audit current argument retention: tool arguments may contain personal or secret data even when messages are absent. Add per-key redaction/allowlisting. The local demo uses synthetic content and may enable a clearly labeled messages profile. Changing settings affects future capture; it cannot reconstruct previously discarded bodies. Optional retained bodies stay under the workspace, never in application logs. Matching hashes are evidence of equality under a transform, not proof of causality or anonymization.

## 6 Graph reconstruction and variant identity

### 6.1 Evidence graph

Create one operation instance for each actual attempt. Repeated operations are distinct nodes, so a finite run's causal graph can remain acyclic while aggregate summaries display loops. Keep hierarchical containment separate from causal dependence.

Represent edge type and provenance explicitly:

| Relation | Meaning | May authorize reordering |
| --- | --- | --- |
| `contains` | Invocation or sub-agent nesting | No |
| `dispatches` | A model response or workflow node requested a tool call | No, by itself |
| `consumes` | Explicit output reference consumed by a later operation | Establishes a dependency |
| `control` | Declared workflow/control predecessor | Establishes a dependency |
| `retry_of` | Retry of an earlier attempt | Establishes ordering |
| `observed_before` | Clock-based sequence | No causal guarantee |
| `inferred_match` | Heuristic value or context association | No automatic execution authority |

Keep inferred relations visually distinct. Record reason, source IDs, transform/version, and whether a relation is declared, observed, or inferred. Do not assign invented numerical confidence to a heuristic without calibration.

Preserve actual start/end times, errors, model calls, batches, responses, and pauses. A shared model batch does not mean the tools overlapped. Overlapping spans do not prove business independence. Equal timestamps have unknown ordering unless explicit links decide it. Handle clock anomalies as data-quality issues, not negative durations.

### 6.2 Fingerprints

Compute two new public identities scoped to an agent's concrete tool vocabulary:

| Fingerprint | Includes | Excludes |
| --- | --- | --- |
| `tool_strategy_v2` | Tool/semantic operation labels, known tool dependency/control topology, retry summary, structural evidence class | Concrete values, timings, usage, provider/model version; model nodes may be projected out while preserving known relations |
| `execution_strategy_v2` | Model calls and their dispatch groups, tool nodes, explicit sequencing/fanout/join, retries, clarification/termination shape, known control/data topology | Concrete values, absolute timestamps, trace IDs, token counts, outcome quality, deployment/model version |

The execution view is the default. Each execution variant belongs to a tool-strategy group. Keep exact repetition counts in the detailed execution fingerprint initially; offer a separately labeled summary grouping that collapses repeats. Do not silently merge retries away in the default comparison.

Canonicalize graph structure using semantic node labels, edge types, and canonical structural positions. Tool-call IDs associate records before canonicalization, but do not enter the hash. Sort truly unordered siblings structurally; do not break ties using argument values. For ambiguous graph symmetries, use a deterministic canonicalization algorithm with permutation regression tests; if a size bound is exceeded, mark fingerprinting incomplete rather than use an unstable result.

Separate confirmed structure from heuristic overlays. Include a structural-evidence profile so partial traces do not merge silently with complete ones. Incomplete runs are searchable and inspectable but excluded from default optimization cohorts. Late evidence creates a new run revision and membership; old saved comparisons remain reproducible against their snapshot.

Public variant IDs contain the fingerprint version and digest. Friendly aliases such as V1 are scoped display ranks. Changing traffic volume must not change a deep link or workflow reference. Model/prompt upgrades are comparison dimensions, not automatic new structural identities.

### 6.3 Aggregate maps

The family map shows observed transitions with support counts and links to supporting runs. Label it “Aggregate transitions”. Do not present an arbitrary walk through this map as an observed executable path. Selecting a variant highlights its actual topology; selecting a run opens its own graph.

Report both transition occurrences and distinct supporting runs where relevant. Node/edge frequencies in a looping graph need not obey naive distinct-case flow conservation. Hidden-edge counts and filtering denominators must be explicit. Parallel branches show fanout/join rather than a fabricated serial chain.

## 7 Families starting conditions and outcomes

Families have a stable ID, version, name, objective, inclusion/exclusion guidance, task completion criteria, supported starting-condition fields, examples, and optional classifier/index version. Ship manually reviewed definitions for product recommendation, order status, and refund eligibility, plus an unclassified view. Only recommendation needs an executable optimized workflow in this release.

Priority for primary family assignment: explicit application label, operator-confirmed assignment, versioned deterministic rule, then semantic suggestion. Store assignment method, version, timestamp, evidence, and review state. A task has one primary family for default non-overlapping totals; optional tags are not counted as separate primary memberships. Ambiguous or multi-objective requests remain unclassified until resolved. Keep family assignment based on information available at task entry, not the path or eventual outcome.

Reuse sphere and embedding search to suggest groups and find examples. Always support metadata/manual family assignment without embeddings or retained prompts. The current hashing embedder is a deterministic search/testing tool, not proof of semantic understanding. If a real embedding adapter is configured, record its version and cost, support index rebuild, and never trigger paid indexing implicitly from a page view.

Starting facts for recommendations include `budget_known`, `category_known`, `preferences_available`, `catalog_version`, and `locale` when provided. Store an as-of-entry snapshot, provenance, and unknown values. Do not use results learned after execution to make a workflow appear eligible at entry. Three-valued eligibility logic is required: an unknown required fact cannot satisfy a guard.

Clarification may populate a new run-entry snapshot within the same task. An unrelated user request starts a new task even within the same session. The demo must demonstrate both behaviors.

Evaluation records contain task/run links, evaluator ID/version, criterion results, evidence references, result, evaluated timestamp, confidence only when meaningful, and source type: deterministic, human, model-assisted, or application-reported. Human review requires a reason and is auditable. A later review supersedes rather than erases an earlier evaluation.

Recommendation checks must verify product existence, explicit budget/category/feature constraints, availability from the fixture world, and factual support for returned claims. A correct no-match answer can pass. An appropriate clarification is a valid intermediate state, not a successfully finished recommendation. Return a structured recommendation result alongside prose in the demo so deterministic checks do not depend on fragile text parsing.

The recommendation result contract includes `status` (`recommendation`, `no_match`, `needs_clarification`), `product_ids`, `constraints_used`, `claims` (product, field, value, evidence reference), `clarification_fields`, and `answer_text`. The deterministic evaluator checks the structured fields against the isolated catalog snapshot. It also checks that displayed price/availability/feature statements come from the validated claims. Fixture prose can be rendered deterministically from those claims. For unrestricted real-model prose, report which factual claims were actually checked; do not treat validating a hidden JSON object as proof that all visible prose is correct.

## 8 Analytics and experiment semantics

Use one aggregation service for APIs, exports, and all screens. Every response identifies the data snapshot, filters, unit of analysis, available evidence, and pricing/evaluator versions. Show the distinction between task-level success and run-level resource use. Task cost includes all its runs, clarification, routing, executed workflow, and fallback; task latency shows both active execution and end-to-end elapsed time when known.

Variant rows contain run resource measurements and separately labeled **associated task outcomes**: distinct evaluated terminal tasks containing at least one member run. A task may be associated with several variants across clarification runs; these outcome counts are non-additive across rows and must never be summed into family totals. Family/overview quality is computed directly from distinct tasks. The comparison screen labels this association and offers a single-run-task filter for clearer historical comparison. Experiments compare complete tasks assigned to baseline/candidate, not just their cheapest constituent runs.

| Metric | Contract |
| --- | --- |
| Task pass rate | Passed evaluated terminal tasks / evaluated terminal tasks; partial counts as non-pass; show unknown count and evaluation coverage |
| Run completion | Lifecycle completion counts, never relabeled business success |
| Tokens | Provider-reported input + output; cached tokens are a subset when the provider defines them that way, not an extra addend |
| Cost | Sum known billable components using a versioned price table; report known subtotal and pricing coverage for partial data |
| LLM/tool calls | Actual attempted operations; separately count blocked requests that never executed |
| Latency | Root run elapsed time or marked derived range; never sum overlapping spans as wall time |
| Percentiles | State sample count; below 20 measurements show max rather than label a maximum p95 |
| Rates at low support | Below 30 eligible observations show counts and “limited evidence”, not persuasive ranking or best badges |
| Variant share | Members / all eligible runs in the same filtered cohort; pagination does not change denominator |
| Savings | Historical estimates, fixture results, and measured controlled results are separate fields with different labels |
| Sampling | Preserve known inclusion probabilities; report weighted estimates separately from observed counts; unknown sampling cannot support population claims |

Never silently exclude failures from cost averages or exclude expensive fallback runs from treatment totals. Do not mix fixture tokens with real-provider cost. If a comparison lacks priced or evaluated coverage, show the missing basis and avoid a winner claim. Decompose latency using interval unions or overlapping lanes, not a pie chart whose slices double-count concurrency.

Historical variants show association. Present “candidate for evaluation” rather than “best route” when task difficulty or starting conditions differ. A Pareto view may show quality, cost, and latency tradeoffs for comparable cohorts; it does not establish causality.

Evaluation jobs execute baseline and candidate against the same held-out scenario IDs and isolated copies of the tool world. Freeze dataset, model/configuration, workflow, evaluator, and pricing versions. Randomize paired execution order for optional real-provider experiments and record repetitions. Keep development and holdout splits separate by scenario template, not only by wording. Do not tune on the holdout.

Each job has pending/running/cancelling/cancelled/succeeded/failed/interrupted states, progress, bounded concurrency, budget, timestamps, and a useful error. Restart preserves records; safely resumable jobs may resume, and others become interrupted. Partial jobs show partial evidence and cannot satisfy promotion criteria. Never rerun a charged model request merely because the result page refreshed.

For the deterministic acceptance experiment, require zero critical correctness failures, all mandatory scenario criteria passing for the supported cohort, correct fallback for ineligible scenarios, and fewer model turns for at least one eligible strategy. Fixture token/time improvements prove mechanics only. For optional real-provider experiments, predeclare the allowed quality regression, metric, sample plan, and uncertainty method; report paired bootstrap intervals by scenario or another documented appropriate method. Do not claim statistical equivalence from a nonsignificant difference or from a fixed tiny sample.

Rule preview replays decisions against recorded history. It may show calls that would have been blocked and overlap with evaluated successful tasks. Call that overlap a potential disruption signal, not a measured false-positive rate. It cannot establish the counterfactual response, quality, or realized savings after blocking.

## 9 Conditional workflow execution and policy control

### 9.1 Runtime boundary

A tool gate controls dispatch. A workflow runner controls orchestration. Implement both behind shared adapters, and route every workflow tool call through the same gate as ordinary agent calls.

Provide an integration method equivalent to:

```python
result = runtime.execute_or_fallback(
    task_context=context,
    input_data=request,
    agent_fallback=agent_adapter,
)
```

Eligibility and routing happen at task/run entry before avoidable agent planning calls. Routing decisions record the evaluated facts, workflow version, selected mode, and reason. Do not route by embedding proximity alone. A new deployment/schema version can invalidate eligibility or require reevaluation.

The fallback adapter receives original request, task identity, retained successful tool results, current facts, remaining budget, and completed operation receipts. It must not restart blindly or redo completed side effects. A bounded fallback can itself fail; record that outcome honestly. Active tasks stay pinned to the selected workflow version when configuration changes.

### 9.2 Workflow definition

Support a deliberately small validated DSL: `tool`, `model`, `branch`, `parallel`, `join`, `validate`, `wait_input`, `finish`, and `fallback`. Typed references bind input or preceding outputs. Conditions are declarative operators over known facts. Reject arbitrary Python/JavaScript expressions, unknown tool names, unresolved references, invalid schemas, unbounded cycles, conflicting writers, and missing exits. Retries are bounded node policy, not unrestricted back edges.

A draft contains ID/version, family/version, tool/deployment compatibility, eligibility, input schema, output schema, nodes/edges, retry/deadline/token limits, evaluator requirements, and fallback policy. A static validator reports exact node/field errors. Preview uses the same parsed representation and dispatch code as execution.

Example intended recommendation workflow:

```text
Read known request constraints
  ├─ required facts missing → wait for clarification or agent fallback
  └─ facts sufficient
       → [fetch saved preferences || search catalog using supplied constraints]
       → join
       → deterministic filter/rank using both results
       → model formats grounded recommendation
       → validate against catalog and explicit requirements
            ├─ valid → finish
            └─ invalid/error/changed conditions → bounded agent fallback
```

This parallel step is eligible only when the search uses supplied constraints and does not depend on fetched preferences. If a different search needs those preferences, use the sequential branch. Tool dependency and side-effect declarations must establish which behavior is valid.

“Create workflow from variant” prepopulates a draft graph and source links. It does not infer missing bindings, required facts, success criteria, or safe concurrency as established truths. List unresolved requirements and prevent validation/activation until resolved. Ship a fully configured recommendation template so the end-to-end flow is usable without authoring a language from scratch.

Freeze and test an actual serializable v1 schema during M0. The following is the reference form; replace symbolic version references with real hashes in the shipped fixture. Use typed `ref` objects rather than evaluating string interpolation:

```yaml
schema_version: 1
id: recommend_from_catalog
version: 1
family: {id: product_recommendation, version: 1}
input_schema: recommendation_request_v1
output_schema: recommendation_result_v1
compatibility:
  tool_schema_version: demo_catalog_v1
eligibility:
  all:
    - {fact: budget_known, op: eq, value: true}
    - {fact: category_known, op: eq, value: true}
    - {fact: preferences_available, op: eq, value: true}
limits:
  deadline_ms: 15000
  max_model_calls: 4
  max_tool_attempts: 8
  max_fallbacks: 1
start: gather
nodes:
  gather:
    type: parallel
    branches: [catalog, preferences]
    join: gathered
  catalog:
    type: tool
    tool: search_catalog
    arguments:
      category: {ref: input.category}
      max_price: {ref: input.budget}
    on_error: fallback
  preferences:
    type: tool
    tool: get_preferences
    arguments:
      customer_id: {ref: input.customer_id}
    on_error: fallback
  gathered:
    type: join
    requires: [catalog, preferences]
    next: rank
  rank:
    type: tool
    tool: rank_candidates
    arguments:
      request: {ref: input}
      products: {ref: nodes.catalog.output}
      preferences: {ref: nodes.preferences.output}
    next: compose
    on_error: fallback
  compose:
    type: model
    prompt_version: grounded_recommendation_v1
    output_schema: recommendation_result_v1
    inputs:
      request: {ref: input}
      products: {ref: nodes.rank.output}
      preferences: {ref: nodes.preferences.output}
    next: check
    on_error: fallback
  check:
    type: validate
    evaluator: recommendation_correctness_v1
    input: {ref: nodes.compose.output}
    on_pass: finish
    on_fail: fallback
  finish:
    type: finish
    result: {ref: nodes.compose.output}
  fallback:
    type: fallback
    adapter: default_agent
    transfer_completed_results: true
```

The draft also references validated input/output JSON Schemas, declared facts, and prompt/evaluator registry versions; the application must refuse unresolved references. A branch tool's successful return satisfies its containing join; a branch error transitions once to the defined handler and prevents a later sibling completion from also advancing the join. The deadlines/call limits above are example demo defaults and cover the workflow plus fallback; the fixture must prove they are sufficient. Tool timeouts and retry policies are declared separately, with at most one retry for a declared transient read error by default. No model retry occurs implicitly after an ambiguous provider response.

`branch` uses the same declarative condition objects and has true/false/unknown targets. `wait_input` persists required fields and a resume node, ends the current run as waiting, and continues in a new run of the same task when the application supplies valid input. `model` nodes use the configured provider interface and return schema-validated output; provider errors are distinct from validation failures. `rank_candidates` is a registered pure/read-only operation implementing deterministic filtering/ranking before composition; it is not arbitrary code embedded in YAML.

### 9.3 Tool contract and durability

Tool registry entries declare input/output schemas, read-only or side-effecting behavior, timeout, retryable errors, optional idempotency support, resource scope, and relevant read/write facts. Unknown tools default to no automatic reordering and no automatic retry after uncertain execution.

Maintain tool lifecycle as requested → allowed/blocked → started → succeeded/failed/uncertain. A required verification becomes a fact only after a successful response with the required business predicate. Scope facts by task and target resource, not only the conversation. A verification for order A must not authorize order B. Use timestamps and validity checks for freshness. Lock/check/dispatch boundaries must prevent simultaneous actions from consuming stale authorization.

Persist workflow/node checkpoints and invocation receipts. Read-only nodes can resume under a documented freshness policy. Side-effecting calls require an idempotency key enforced by the tool, or an explicit reconciliation path; otherwise an uncertain crash enters interrupted/manual-resolution state instead of auto-retry. Demonstrate idempotency with a local SQLite write fixture. Do not claim exactly-once behavior against arbitrary external tools.

### 9.4 Modes and activation

| Mode | Behavior |
| --- | --- |
| Observe | Normal agent executes; record policy decisions and workflow eligibility without altering behavior |
| Sandbox evaluation | Execute candidate in isolated fixture world; never duplicate real business side effects |
| Shadow eligibility | Evaluate what would route on incoming traffic; no second tool execution |
| Enforce policy | Gate restricts actual tool dispatch for an explicitly scoped activation |
| Controlled workflow | Eligible tasks execute the selected workflow, with bounded fallback |

Activation requires a validated immutable version, compatible tools, a completed evaluation report meeting the selected policy, and explicit operator action in the console or CLI. This is a required product interaction, not a request that the implementation agent repeatedly ask permission to build the feature. Demo fixture evidence authorizes only demo activation; external activations need evidence applicable to the external configuration.

Support deterministic traffic allocation using task identity and activation salt, from 0 to 100 percent. Record assignment once per task. Rollback atomically sets new-task routing to the previous activation or normal agent; preserve in-flight version pins and audit history. Show eligible, routed, completed, fallback, failed, interrupted, and rolled-back counts with denominators. Do not silently auto-promote a candidate.

## 10 Unified frontend specification

### 10.1 Shell and design system

Serve one application at `/app`, with routes handled by a small ES module router and server fallback. Root `/` redirects to `/app`. Primary navigation: Overview, Families, Runs, Experiments, Workflows, Policies, Playground. Secondary navigation: Connections, Settings. Variant comparison and run/task detail are contextual routes. Keep legacy HTML reports exportable, but remove the iframe dependency from the live product.

Use the existing cream/black visual language from `console_css.py`: light ground `#F4F2EF`, white surfaces, dark ink; dark ground `#0A0A0A`, near-black surfaces, cream/white text. Use readable green/amber/red status tokens with text labels. Code/evidence surfaces may remain dark in both themes. System fonts work offline; do not require a remote font CDN. Retain the existing mark if practical.

Desktop layout: approximately 216px navigation rail, 56–64px top bar, 24px main padding, generous graph area, compact readable tables. Use 14px body/table text and 12px metadata minimum, tabular numbers, consistent spacing, and restrained borders. At 1024px collapse navigation; at 768px use a navigation drawer and stacked panels. At 390px graphs remain horizontally navigable with a usable table alternative; controls must not overlap.

Top bar contains agent/deployment selection, time range, fixture/live-data badge, connection status, and theme switch. Page-specific family/condition/status filters appear below the title. Filters, sorting, pagination, active tabs, and comparison selections round-trip through URL parameters. IDs in URLs remain stable on refresh and new ingestion.

All screens have real loading, empty, error, stale, incomplete, and ready states. Do not flash zeros while loading. On SSE disconnect, retain last results and show last update with reconnect status. A background update shows a “New data available” action rather than resetting a graph, scroll position, or selection. Dashboard counts use a consistent snapshot. Explain missing values in place.

Use semantic buttons, links, tables, form labels, visible keyboard focus, focus traps only for dialogs, Escape to close, accessible error summaries, reduced-motion handling, and screen-reader text for status and charts. No hover-only essential information. Treat all trace/user/tool content as untrusted text. Render with text nodes or a safe structured renderer; no direct `innerHTML` interpolation of payloads. No decorative graphs or dead controls.

Reusable components: filter bar, metric with evidence basis, paginated table, status badge, evidence availability label, graph canvas plus table, timeline, operation drawer, comparison panel, form error summary, job progress, activation review, and audit list. Fetch/cancellation/error handling lives in shared API code, not independently in every screen.

### 10.2 Screen contracts

| Screen and route | Layout and data displayed | Working interactions and required states |
| --- | --- | --- |
| Overview `/app/overview` | Scope/filter bar; task/run/evaluation coverage context; quality, latency, token/cost summaries with basis; family table; recent runs; data-quality issues; active control status | Drill into every aggregate; load demo/open Connections when empty; separate fixture from live data; never show guaranteed wasted-spend savings |
| Families `/app/families` | Search; family rows with objective, task count, variant count, unclassified share, evaluation coverage, last activity; suggestions section | Create/edit/version definition; review suggested membership; bulk assign selected tasks with preview; inspect unclassified tasks; metadata search works with content off |
| Family detail `/app/families/{id}` | Objective/completion criteria; starting-condition filters; execution/tool-view switch; variant table; aggregate map; examples and unknown assignments | Sort/filter variants; choose 2–4 for comparison; open member runs; edit family in a separate form; all totals use selected cohort; changing definition does not silently rewrite old snapshots |
| Variant detail `/app/variants/{id}` | Stable identity, strategy group, topology, model/tool counts, sample/coverage information, latency/tokens/outcomes, deployment breakdown, member runs | Expand repeated nodes; inspect representative and outlier runs; copy stable link; add to comparison; create workflow draft; disclose aggregate vs representative data |
| Compare `/app/compare?variants=...` | Shared cohort banner; 2–4 aligned graphs or accessible tables; metric columns; structural differences; support/evaluation coverage; sample links | Select baseline; highlight added model turn/tool/retry/dependency changes; show matched-condition filter; start experiment; warn visibly when cohorts/evidence are incomparable; no unsupported winner badge |
| Runs `/app/runs` | Search and filters; rows for time, task/run ID, family, status, evaluated outcome, model turns, tokens/cost, latency, mode, completeness | Cursor pagination, server-side sort, open run/task/session, export filtered redacted evidence; search remains useful without prompt capture |
| Run detail `/app/runs/{id}` | Header with task/session/deployment and completion reason; graph/timeline tabs; starting facts; outcome evidence; operation drawer; gate/workflow/fallback annotations | Selecting node synchronizes timeline and drawer; display safe retained input/output or exact unavailable reason; show tool-call IDs and edge provenance in evidence tab; switch run revision; copy link |
| Task detail `/app/tasks/{id}` | Objective/family, task-entry facts, ordered runs/clarifications, task outcome criteria, total cost and active/elapsed time, control history | Follow clarification chain; inspect each run; add human evaluation with criterion reasons; show unknown cross-run association explicitly |
| Session detail `/app/sessions/{id}` | Conversation with separate task groups, messages when retained, run links, aggregate usage | Navigate between tasks without conflating success or prerequisites; unavailable messages have a reason, not blank bubbles |
| Experiments `/app/experiments` and `/{id}` | Job list and creation wizard: dataset split, baseline/candidate, conditions, evaluator, provider mode, budget; result table and paired scenario differences | Create/start/cancel experiment; progress persists through reload; inspect failed cases; download report; show fixture vs real-provider evidence; failed/partial jobs cannot qualify activation |
| Workflows `/app/workflows` and `/{id}` | Versions, source variant/template, editable forms/YAML with errors, graph, eligibility, bindings, budgets, validation results, evaluation history, activation status | Create from template/variant; save draft; validate; run sandbox evaluation; review activation scope/percentage; activate, pause, rollback; every action survives restart and updates audit |
| Policies `/app/policies` | Rule list with scope/mode, readable condition, compatibility, observe counts, historical preview, decision log | Create/edit version; validate; preview on selected snapshot; enable observe; enforce eligible rules; disable/rollback; whole-task eventuality rules are detection-only |
| Playground `/app/playground` | Chat panel plus live execution summary; provider mode, task state, execution mode, workflow badge; synthetic scenario starters; new task/session controls | Send/clarify/cancel; see real tool/model events; open run/task; explicit demo fault toggles for retry/missing data/schema mismatch; show fallback reason; no-key mode fully works |
| Connections `/app/connections` | OTLP endpoint/config example, source inventory, last accepted/committed times, schema/retention capabilities, missing-field checklist, import jobs | Copy connection config; import OTLP files with limits; create/run sample trace test; inspect errors; show authentication token only through explicit reveal/rotation; no fabricated “connected” state |
| Settings `/app/settings` | Workspace location/version/storage, retention profile, price table/version, family/index settings, execution defaults/budgets, theme, maintenance jobs | Validate/save settings with revisions; reindex/migrate through jobs; export diagnostics without secrets; demo reset isolated from imported/live data and requires explicit destructive confirmation |

Family variant table default columns: variant label and short structural preview, runs/share, evaluated tasks/coverage, pass count/rate when supported, median model turns, tool attempts, median tokens, median and p95 latency when supported, known cost/coverage, fallback rate for controlled traffic, and completeness. Allow column toggles; keep counts and quality visible when horizontally scrolling.

Run operation drawer fields: name/kind, operation ID, status/attempt, start/end/duration, input/output token usage and source, provider/model, safe arguments/result availability, dispatch batch, predecessor relations with provenance, error details after redaction, tool/gate decision, workflow node, and original span link. Show business-error tool responses even if the transport returned HTTP 200.

Use these page compositions so the visual hierarchy is predictable:

```text
Family detail
  Breadcrumb and objective                         Edit definition
  Criteria summary and condition/deployment filters
  Task/run counts and evaluation/completeness coverage
  [Execution strategies | Tool strategies]     [Table | Map]
  Variant table with selection checkboxes       Compare selected
  Selected variant preview / representative and outlier run links

Run detail
  Run status and ID        Task → Session        Mode/version
  Outcome evidence         Usage/latency         Completeness
  [Graph | Timeline | Evidence]
  Main graph or timeline                  Selected operation drawer
  Starting facts / termination reason / evaluation and control history

Workflow detail
  Workflow and version      Draft/validated/active badge
  [Definition | Validation | Evaluations | Activation | History]
  Node/form editor or YAML                Read-only graph preview
  Field errors and unresolved references
  Save draft → Validate → Evaluate → Review activation
```

The workflow form editor must support the shipped node types and typed input/output reference selection. A YAML editor is an advanced alternative, not the only way to configure the demo template. The activation review shows exact version, compatible scope, entry conditions, traffic percentage, evidence report, fallback behavior and rollback action before the user submits. Server-side eligibility checks remain authoritative even if a client bypasses this screen.

### 10.3 Graph interaction contract

Default to left-to-right operation flow. Model nodes and tool nodes have distinct shapes/labels; color is supplementary. Explicit dependencies use solid lines, inferred associations use dashed lines, containment appears as grouping, and errors/blocks have labeled badges. Show model batch grouping separately from observed temporal overlap.

Provide pan, bounded zoom, fit, reset, fullscreen, keyboard movement, accessible node list/table, search within graph, and a details drawer. Clicking an edge lists its evidence and supporting runs where applicable. Comparison highlights structural differences without relying on position alone. Graph drawing must not alter IDs or recalculate metrics in the browser.

For more than 200 operations, start with a collapsed/virtualized view, display total/hidden counts, and allow focused expansion. Never silently drop nodes. Use aggregate coverage controls only on aggregate maps, not to hide part of an actual run without disclosure. Export SVG or a data/table view with the same labels and evidence metadata.

## 11 API and service contract

Expose new functionality under `/api/v1`. Keep existing endpoints as documented adapters while legacy clients remain supported. Publish an OpenAPI schema and use explicit DTO validation. Route handlers delegate to shared services; business calculations do not live in templates or JavaScript.

Successful list envelope:

```json
{
  "data": [],
  "meta": {
    "snapshot_id": "revision-reference",
    "generated_at": "UTC timestamp",
    "unit": "run",
    "total": 120,
    "next_cursor": null,
    "filters": {},
    "warnings": []
  }
}
```

Use metric objects with `value`, `unit`, `status` (`known`, `partial`, `unknown`, `fixture`), `reason`, `measured_n`, `eligible_n`, and optional method/version. Zero is a valid known value; unknown is null with a reason. Object endpoints return the same metadata wrapper. Mutation responses return object revision and audit ID; jobs return HTTP 202 and job ID.

Error envelope: `{"error":{"code":"...","message":"...","fields":{},"retryable":false,"request_id":"..."}}`. Use 400/422 for invalid input, 404 for absent objects, 409 for revision/compatibility conflicts, and 429/503 for explicit capacity limits. Do not return HTTP 200 for a failed mutation.

| Endpoints | Purpose and essential request fields |
| --- | --- |
| `GET /healthz`, `/readyz`; `GET /api/v1/config` | Process/readiness, workspace revision, provider and feature availability; no secrets |
| `GET /api/v1/overview`, `/agents`, `/deployments` | Filtered summary and scope selection |
| `GET /api/v1/families`; `POST /families`; `GET/PATCH /families/{id}` | Versioned family definitions, expected revision on edits |
| `GET /families/{id}/variants`; `POST /families/{id}/assignments` | Cohort metrics; task IDs, assignment reason and expected family version |
| `GET /api/v1/variants/{id}`; `POST /api/v1/comparisons` | Stable detail; 2–4 IDs, baseline, filters and snapshot for comparison |
| `GET /api/v1/runs`; `GET /runs/{id}`; `GET /runs/{id}/graph` | Search, timeline, evidence and graph revision |
| `GET /api/v1/tasks/{id}`, `/sessions/{id}` | Lifecycle and cross-run relationships |
| `POST /api/v1/tasks/{id}/evaluations` | Versioned criterion results/reasons, evaluator identity, evidence refs |
| `GET/POST /api/v1/datasets`; `GET /datasets/{id}` | Fixture/imported evaluation cases and frozen split manifest |
| `GET/POST /api/v1/experiments`; `GET /experiments/{id}` | Candidate/baseline, dataset version, evaluator, thresholds, provider mode, budget |
| `POST /api/v1/experiments/{id}/cancel` | Request cancellation; don't pretend an already dispatched call was undone |
| `GET/POST /api/v1/workflows`; `GET/PATCH /workflows/{id}` | Draft/version lifecycle and source variant/template |
| `POST /workflows/{id}/validate`, `/evaluate` | Real parser/static checks and sandbox execution job |
| `POST /workflows/{id}/activate`, `/pause`, `/rollback` | Immutable version, scope, percentage, applicable experiment ID, expected revision |
| `GET/POST /api/v1/policies`; `POST /policies/{id}/preview`, `/mode` | Rule schema, snapshot, observe/enforce/disabled mode and scope |
| `GET /api/v1/audit`, `/gate-decisions`, `/jobs`; `GET /jobs/{id}` | Paginated durable history and progress |
| `POST /api/v1/playground/sessions`; `POST /playground/messages` | Session/task ID, text, deterministic or configured live mode; message idempotency key |
| `POST /api/v1/playground/runs/{id}/cancel` | Cooperative cancellation with durable status |
| `GET /api/v1/connections`; `POST /connections/test`; `POST /imports` | Source diagnostics, fixture trace test, bounded OTLP upload/import |
| `GET/PATCH /api/v1/settings`; `POST /maintenance/reindex` | Versioned settings and maintenance job |
| `GET /api/v1/exports?...`; `GET /api/v1/events` | Redacted bounded export and SSE invalidation/progress stream |

All paths abbreviated after a comma retain `/api/v1`. Standard read filters: agent/deployment, time range, family/version, condition predicate, execution mode, completeness, evaluation result, search, stable sort, cursor, page size and snapshot. Validate filter fields against an allowlist and parameterize SQL. Page size defaults to 50, maximum 200. Comparison snapshots are immutable for the lifetime of an experiment/report.

SSE carries event ID, event type, revision, affected entity IDs, and job progress, not complete raw prompts or the entire dataset. Support reconnect with a cursor; on expired cursor tell the client to refetch a snapshot. Throttle invalidations and clean up closed subscriptions. Use polling fallback when SSE is unavailable.

All side-effecting POSTs accept an idempotency key; retries return the same logical operation. Mutations validate same-origin requests and a local session/CSRF token. Loopback alone does not prevent an unrelated website from making requests to localhost. CORS stays same-origin by default. Keep provider credentials only in server environment/config secret references. Do not expose a free-form SQL endpoint in the primary product; legacy SQL support, if retained, must be local opt-in with external file/network/extension access disabled and query/result bounds.

## 12 Demo and integration deliverables

Move reusable demo behavior into installed package assets or adapters; preserve old `demo/shopapp` entry points as thin wrappers. Seed a separate demo SQLite database with a catalog, saved customer preferences, and existing order-support fixtures. Never reset an imported workspace to load the demo.

Add read-only recommendation tools such as `search_catalog`, `get_preferences`, and `get_product_details`, plus the pure `rank_candidates` operation, with explicit schemas and fixture-backed results. Keep existing order/refund tools for policy coverage. A deterministic model adapter must drive the actual same orchestration, tool dispatch, telemetry, persistence, and UI paths; it must not return a precomputed dashboard JSON file. Label simulated model usage as fixture data everywhere.

The fixture matrix must include these scenario IDs or equivalent explicit records:

| Scenario | What it proves |
| --- | --- |
| R01 explicit requirements | Sequential three-model-turn route and batched two-model-turn route are distinguishable |
| R02 independent tools | Same dispatch batch can execute sequentially or concurrently; timing and topology are represented correctly |
| R03 dependent search | Search needs preferences first; no parallelization suggestion or eligible parallel workflow |
| R04 clarification | Same task spans two runs; first run waits, second completes |
| R05 no match | Honest no-match response passes task criteria |
| R06 unnecessary retry | Repeated successful search costs more; exact attempts preserved |
| R07 transient failure | Retry and recovery are visible without labeling all recovered tasks failures |
| R08 cheap wrong answer | Low-token invalid recommendation fails and is never preferred on cost alone |
| R09 missing usage/content | Unknown metrics and redacted evidence display correctly |
| R10 split and duplicate telemetry | Out-of-order, duplicate and late events reconcile into one correct run |
| R11 unrelated follow-up | New task in same session; no leaked family/prerequisite state |
| R12 workflow fallback | Missing fact, stale data, schema mismatch or failed validation falls back with evidence |
| R13 restart | In-flight read-only workflow resumes or reports interruption honestly; history remains available |
| R14 side-effect uncertainty | Idempotent local write is not repeated; unsupported uncertain write never auto-retries |
| R15 control rollback | Future tasks return to baseline while in-flight version pins remain stable |

Ship development and holdout manifests containing different scenario templates and values. Include at least 60 terminal-task cases in the benchmark plus explicit partial/incomplete cases, with at least 30 comparable observations in any demo cohort displaying rates. These counts support a useful demonstrator, not a claim of real-world generalization. Goldens identify expected variants and outcomes; maintainers should be able to regenerate artifacts without updating expectations blindly.

Provide an external-agent example that emits compatible OTLP traces with enriched IDs/outcomes through the instrumentation helper, plus a plain OTLP import example showing the limits of basic telemetry. Demonstrate MCP observe/enforce with `tests/fake_mcp_server.py` or a packaged equivalent, scoped IDs, successful-prerequisite checks, and decisions joining the run graph. Unknown session identity must not silently authorize cross-task actions.

## 13 Commands packaging and operations

Implement and document the following target commands. They are requirements for the future build, not commands claimed to exist today.

```bash
python -m pip install -e '.[web,test]'
aelio serve --workspace ./out/workspace --demo --host 127.0.0.1 --port 8787
aelio demo seed --workspace ./out/workspace
aelio demo benchmark --workspace ./out/workspace --split holdout
aelio workspace migrate --workspace ./out/workspace --dry-run
aelio doctor --workspace ./out/workspace
aelio verify --workspace ./out/acceptance --report ./out/acceptance/report.json
```

`serve --demo` initializes only missing demo data, starts API/ingest/workers, and prints console and OTLP URLs plus retention/mode. Restart does not duplicate seed runs. Live provider mode requires explicit configuration and a configured spend/call limit; default is deterministic and zero paid calls. No provider SDK is imported merely to view old traces.

`verify` creates or uses a marked isolated acceptance workspace, runs the deterministic user journey and checks expected outputs, and exits nonzero on failure. It must not erase a nonempty unmarked workspace. It generates a machine-readable result and a short human report with evidence paths. `doctor` reports dependency, writable-path, socket, schema, provider-configuration, and worker health without revealing secrets.

Graceful shutdown stops accepting new jobs, flushes telemetry, records interruption/resumption state, closes DB connections and SSE, and releases ports. Expose queue depth, ingest lag, failed batches, active jobs, and telemetry export failures in diagnostics. Logs contain request/run IDs and sanitized messages; they do not duplicate retained content or credentials.

Ship wheel package data for HTML/JS/CSS, migrations, and deterministic fixture assets. Test the built wheel in a clean environment outside the repository. Existing static report CLI and `aelio-gate` remain usable. Update `start.sh` deliberately so its documented default starts the new no-key experience or clearly directs to it; preserve legacy behavior under a documented flag/command.

Document installation, first run, no-key demo, optional live model configuration, external OTLP connection, enrichment hooks, policy integration, workflow integration, retention, backup/restore, migration, troubleshooting, and known limitations. Distinguish copying a trace from executing a workflow and distinguish synthetic benchmark evidence from a real-model validation.

## 14 Implementation sequence

Execute in order. Each milestone must end in a usable increment and evidence recorded in the checklist. Do not build all screens against placeholder responses before the core contracts work.

| Milestone | Implementation scope | Gate to proceed |
| --- | --- | --- |
| M0 baseline and contracts | Audit current tests, establish isolated workspace, reconcile glossary/IR/outcome contract, add fixture manifests | Baseline failures classified; proposed schemas and changed legacy semantics documented |
| M1 durable observation | IDs, canonical schema migration, catalog, crash-safe ingest, assembly, lifecycle, retention | Split/duplicate/late/restart tests pass; old stores import without silent loss |
| M2 execution graphs | Evidence graph, two versioned fingerprints, stable variant service, legacy aliases | Known model-turn variants differ; value permutations don't; complete and incomplete runs remain distinguishable |
| M3 family and outcomes | Family definitions/assignment/cohorts, task links, evaluator records, truthful metrics | Correct no-match/clarification/wrong-answer handling; filters and denominators reconcile |
| M4 application slice | Unified app/API/shell, Overview, Runs, run/task/session detail, Playground, Connections, deterministic agent | User sends a task and follows actual persisted events through the UI after restart |
| M5 exploration | Families, family/variant detail, comparison, graph/table interactions, search and exports | User can explain two variants and their evidence without developer assistance |
| M6 evaluations | Durable jobs, paired isolated evaluation, experiments UI/reporting, quality gates | Wrong cheap path rejected; configured candidate report is reproducible and linked to cases |
| M7 execution and policies | DSL, runner, gate lifecycle, eligibility, checkpoints, fallback, workflow/policy UI, activation and rollback | Controlled demo path executes end to end; no repeated write; rollback changes new routing |
| M8 release readiness | Settings, migrations, diagnostics, packaging, all browser flows, performance and docs | Clean install and full acceptance checklist pass with linked evidence |

Within each milestone, implement one backend behavior, its meaningful tests, the API, and the corresponding UI interaction before expanding. Reuse existing algorithms when correct. If a design choice needs changing, update this contract, tests, and checklist together with the reason; do not silently drop required behavior to fit the old code.

## 15 Verification and final delivery

Test behavior rather than implementation shape. Preserve useful current regressions and intentionally revise tests that encode now-obsolete semantics, such as LLM-neutral execution identity or guaranteed independence without declared dependencies. Keep legacy tests for legacy interfaces. Do not disable assertions just to obtain green output.

Required layers: pure graph/metric/lifecycle tests; real Parquet/SQLite migration and recovery tests; HTTP/API contract tests; actual deterministic runtime through OTLP; fake MCP round trip; installed-wheel smoke test; real browser journeys with Playwright Python; keyboard/theme/responsive visual checks; bounded load/performance measurement. Browser DOM checks alone do not establish visual quality: save and inspect screenshots of the primary routes, graphs, drawers, and error states at desktop and narrow widths.

Acceptance workload target: 10,000 runs and approximately 200,000 canonical events on a documented local machine. After warmup, paginated list/overview queries should have p95 under 1 second and a 200-operation graph should become interactive within 2 seconds. A newly completed demo run should appear within 3 seconds after telemetry flush under normal local load. Measure intake overhead and queue behavior; do not block observed agent completion on analytics. These are engineering targets to measure, not existing performance claims. If missed, optimize or record an explicit release blocker rather than quietly omitting the measurement.

Final evidence goes under `out/acceptance/` (large generated artifacts need not be committed); stable summaries and reproduction commands go in `docs/IMPLEMENTATION-REPORT.md`. Include environment/commit, executed commands, pass/fail/skip counts, migration results, representative run/variant/experiment/workflow IDs, screenshots, performance measurements, and known limits. Never include keys, raw private prompts, or local environment secrets.

Completion requires every mandatory row in [execution-checklist.md](execution-checklist.md) to have evidence. A checked box without a demonstrated behavior is not done. Missing credentials can leave optional paid-model validation unverified, but cannot justify skipping the deterministic product, the provider adapter's mocked contract tests, or external OTLP/MCP fixtures. If a required environment capability is unavailable, report that check as blocked and do not claim the release fully accepted.

The final implementation handoff must give the user exact install/start commands, a short manual testing script, the acceptance report link, any remaining limitations, and the distinction between tested fixture behavior and verified real-provider behavior. Deliver a working system the user can operate; do not finish with another plan.
