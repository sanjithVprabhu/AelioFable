# Flow IR v2 held-out replay, read-only slice

`aelio.flow_ir_replay.replay_readonly` runs a candidate's read-only graph against
fixture cases through the existing `Dispatcher` and `PolicyGate`. It first
requires a successful static proof against the exact supplied YAML rule bytes.
Every case identifies a distinct trace excluded from `source_trace_ids`, a
distinct request, the input slots, a recorded JSON result, and the exact flow
and rule digests. The case also names the ask and tool-registry digest. The
caller supplies a named, versioned outcome evaluator. Invalid declared
provenance stops all dispatch. The fixture provider must independently verify
that each recorded result and outcome came from its claimed held-out trace;
this API cannot authenticate a caller-supplied trace ID.
For local committed canonical runs, use
`aelio.flow_ir_evidence.replay_readonly_from_runs` instead. It loads an exact
list of 1–200 held-out run IDs, checks each run against its root event and
typed read-only tool events, and derives the inputs, last tool result, trace
ID and explicit `business_outcome` from those rows. It refuses any trace used
to compile the candidate. Its `evidence_digest` covers the selected catalog
and event rows and is checked again after fixture replay. Unknown or missing
business outcomes stop dispatch. A changed digest makes the result fail.
The store itself and the fixture adapter are still outside this provenance
check; the adapter must not connect to live services.
For a fixture corpus reviewed by a separate authority,
`aelio.flow_ir_manifest.seal_fixture_manifest` records the selected committed
run IDs and exact flow, rule, registry, evidence, and outcome-evaluator
digests. `replay_readonly_from_manifest` checks an HMAC from an external
32-byte-or-longer key and rereads the committed rows before dispatch. A changed
field, swapped key, changed evaluator version, training/held-out overlap, or
changed canonical row refuses replay. The key must be controlled outside the
agent and stored outside the corpus and repository. This is tamper detection
for fixture evidence, not proof that the issuer or store is honest. It does
not sign Python tool or evaluator bodies, isolate a fixture adapter, or permit
promotion. The signing and replay APIs are intended for offline tooling only.
The caller must supply isolated fixture adapters and a fixture world: the
`ctx.fixture` flag alone does not prevent a tool function from reaching a real
service.
The registry digest covers public tool declarations and schema versions, not
Python function bodies. The named outcome version is also caller-attested;
adapter and evaluator implementations need external version control. The
held-out count is reported without claiming a statistically sufficient sample.

The report uses **all held-out cases** as the outcome denominator. A known
result mismatch counts against exact JSON agreement. A recorded outcome label
is compared with the evaluator's label for the replayed result. A missing
recorded result or outcome label,
gate block, tool error, schema error, fallback, or malformed result is unknown
evidence and blocks a passing report. Read-only outcome agreement must be at
least 99%; exact result agreement must also be at least 99%. The report includes
both denominators and counts, case statuses, receipt IDs, static proof and
blockers. Receipts remain revoked by the preview
executor, so they cannot authorize a later action.

The fixture executor requires the exact declared YAML bytes for every call.
It proves the supported rule subset against those bytes before dispatch,
then checks each attempted tool-name prefix with the same rule evaluator as
static proof. A changed digest, malformed file, unsupported rule, or violating
runtime path falls back before the next tool call. Replay and executed shadow
review pass those bytes through. This guard supplements the catalog
`PolicyGate`; its refusal appears in the fallback reason and does not create a
`gate_decisions` row for the refused call. It does not show that a production
gate loaded the YAML or that the two rule grammars have equivalent semantics.

The executor validates and proves a private JSON snapshot of the candidate and
typed inputs, then executes that snapshot. It compares caller-owned candidate,
input and public registry declarations, plus the fixture gate/context identity,
before each node and after tool dispatch.
Drift returns the agent fallback before a later call or success is reported;
already dispatched reads retain their revoked receipts. This prevents a fixture
adapter from changing a later binding, edge or decision after proof. Public
registry identity still excludes adapter function bodies, so fixture adapter
isolation and external code review remain necessary.

This is an offline fixture check for a deliberately small graph subset: typed
read-only tools, decisions over input and earlier outputs, and exits. It does
not run side effects, Sage decisions, model steps, approvals, loops, or an agent
fallback. The existing catalog gate still runs on the preview catalog's policies.
`passed` means only that this offline slice met its stated checks. Every report
sets `promotion_ready` to false. Side-effect replay still needs 100% agreement
on ordered effects; live promotion also requires a named approver where
applicable, 200 qualifying real shadow runs with at least 99% agreement, canary
controls and runtime gate enforcement.

See `tests/test_flow_ir_replay.py` for a fixture catalog, registry and context
factory example. `tests/test_flow_ir_store_replay.py` exercises committed
held-out evidence and invalidation.
