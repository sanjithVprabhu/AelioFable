# Offline canonical shadow evidence binding

`aelio.flow_ir_shadow_evidence.CanonicalShadowEvidence` connects the signed
local shadow journal to an exact committed canonical read-only run. `observe`
loads one bounded, complete run through the existing canonical evidence reader,
derives its trace ID, ask, typed inputs and preview route, and signs a digest of
the retained run and event rows in the request event. `review` rereads the same
evidence and derives the agent outcome from its explicit `business_outcome`.
The reviewer supplies the expected route and a flow outcome label; those two
labels remain reviewer-attested. The module does not execute a shadow flow.

`report` rereads the committed evidence and checks the original digest, signed
request and review, flow/rule/registry identity, preview route and derived agent
outcome. Changed or invalid evidence counts as unknown in the observed request
denominator. Missing or unknown business outcomes are refused at observation;
an outcome that becomes unknown later invalidates the observation. Source
traces used for compilation are refused. Existing legacy journal events remain
readable, but lack the source digest and therefore cannot pass this stricter
report. All events in this bridge are tagged `fixture`.

The report's `match` compares the committed agent outcome to a **reviewer-attested
flow outcome label**. It is a local diagnostic, not an executed shadow outcome
comparison. The catalog, collector, reviewer and fixture adapter are not an
authenticated production request source. Every report sets `real_shadow_runs`
to zero and `promotion_ready` to false. Live promotion still requires held-out
replay, at least 200 independently verified real shadow runs with at least 99%
agreement, canary controls and runtime gate enforcement, plus named approval
for applicable side effects. Pallivra is a provisional name pending trademark
and domain clearance.

The integration regression ingests an OTLP root and tool span into a real
workspace, restarts the service, and checks the observation through the
committed Parquet and catalog reader. The underlying trace remains a local
test fixture; this does not authenticate its origin or outcome.
