# Flow IR v2 compiler, first read-only slice

`aelio.flow_ir_compiler.compile_readonly` turns at least two aligned training
traces into a **candidate** Flow IR v2 graph. The caller supplies the exact
rule-file bytes, a tool registry, an ask, a closed primitive input schema, and
recorded tool arguments and outputs. Every source trace ID must be distinct;
every recorded run must have an explicit `resolved` outcome and successful,
schema-valid tool steps. The compiler checks exact tool order and argument
shape, then binds arguments to exactly one matching input slot or earlier
tool output. Stable arguments with no matching reference become constants.
Ambiguous values, changing unbound values, writes, inline adapters, malformed
evidence, and unstable paths stop emission.

The emitted graph includes source IDs and the rule-byte digest, marks every
tool read-only, routes tool errors to the agent exit, and is fixed in
`candidate` state. It passes the existing structural validator and static
proof. `candidate_ready` means only that those local checks passed. An
unproven rule file can leave an inspectable graph with a blocker; it never
sets `candidate_ready`. No result from this module authorizes promotion.

Trace IDs and outcomes are caller-attested: this module cannot authenticate
historical provenance or prove that the recorded result came from its trace.
For committed canonical training runs, `compile_readonly_from_runs` derives the
typed steps and explicit business outcomes from selected run and event rows.
It checks the exact selected evidence digest and catalog revision again after
compilation; a changed row or revision blocks `candidate_ready`. The digest
does not authenticate the store or prove the original trace was truthful.
It cannot infer branches, output-dependent conditions, model steps, Sage
facts, or success from volume. The next independent check is held-out replay
with a verified corpus (see [FLOW-IR-REPLAY.md](FLOW-IR-REPLAY.md)); real shadow
collection, promotion controls, and the shared runtime gate remain required.
The existing read-only executor accepts fixture contexts only. Live
side-effecting flows remain disabled.
