# Offline canonical shadow evidence binding

`aelio.flow_ir_shadow_evidence.CanonicalShadowEvidence` connects the signed
local shadow journal to an exact committed canonical read-only run. `observe`
loads one bounded, complete run through the existing canonical evidence reader,
derives its trace ID, ask, typed inputs and preview route, and signs a digest of
the retained run and event rows in the request event. `review` rereads the same
evidence and derives the agent outcome from its explicit `business_outcome`.
The reviewer supplies the expected route and a flow outcome label; those two
labels remain reviewer-attested in `review`. `review_executed` instead runs an
admitted read-only candidate once through the fixture-only executor, dispatcher
and gate, and derives its flow outcome with a named evaluator. Its signed review
records the evaluator version, fixture run and task IDs, result digest and
receipt IDs. A known flow outcome requires a nonempty, distinct receipt list;
the report rereads the complete fixture task's receipts and checks the run,
read effect, succeeded status, revocation and final result hash. Receipt drift
turns a former match into unknown. Executed fixture review supplies the exact
declared YAML bytes to the read-only executor; it rechecks supported rules
before each attempted tool call. A rule refusal yields an unknown outcome and
does not dispatch the refused call. Mismatched known
outcomes count as mismatches. Failed dispatch, fallback, missing output and
unknown or failing evaluators count as unknown. A changed source run, graph,
rule file or registry refuses the review, leaving the observed request unknown.
It never invokes the agent fallback.

`report` rereads the committed evidence and checks the original digest, signed
request and review, flow/rule/registry identity, preview route and derived agent
outcome. Changed or invalid evidence counts as unknown in the observed request
denominator. Missing or unknown business outcomes are refused at observation;
an outcome that becomes unknown later invalidates the observation. Source
traces used for compilation are refused. Existing legacy journal events remain
readable, but lack the source digest and therefore cannot pass this stricter
report. All events in this bridge are tagged `fixture`.

The report distinguishes `reviewer_attested` from `executed_fixture` flow
outcomes and exposes the signed evaluator version, result digest and receipt
IDs. The fixture adapter and evaluator bodies remain caller-controlled; their
names and versions are assertions, not authenticated code identities. The
catalog, collector and reviewer are also local evidence, not an authenticated
production request source. The runtime gate in a fixture context is not proof
that production loaded the same YAML version or equivalent catalog policies.
Every report sets
`real_shadow_runs` to zero and `promotion_ready` to false. Live promotion still
requires held-out replay, at least 200 independently verified real shadow runs
with at least 99% agreement, canary controls and runtime gate enforcement, plus
named approval for applicable side effects. Pallivra is a provisional name
pending trademark and domain clearance.

The integration regression ingests an OTLP root and tool span into a real
workspace, restarts the service, and checks the observation through the
committed Parquet and catalog reader. The underlying trace remains a local
test fixture; this does not authenticate its origin or outcome.
