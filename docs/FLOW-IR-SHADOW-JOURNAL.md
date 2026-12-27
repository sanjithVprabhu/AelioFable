# Signed local shadow observation journal

`aelio.flow_ir_shadow_journal.ShadowJournal` appends two separately signed
events to the existing SQLite catalog. A collector records a request ID,
source run and trace IDs, exact flow/rule/registry digests, ask, origin, and
the offline route preview. A reviewer later records an expected route and
agent/flow outcome labels, binds the exact request event digest, and names the
reviewer and evidence record. Both keys must be distinct, at least 32 bytes,
and held outside the workspace and repository. No request body or tool output
is stored in the journal.

The report includes every observed request for a flow identity in its
denominator. Missing review, unknown labels, changed digests, invalid event
signatures, and damaged rows cannot become matches. It reports a route
confusion matrix, wrong routes, abstentions, outcome agreement counts, fixture
rows, and rows **attested** as requests. A signature authenticates the local
producer key, not that a request reached production or that a business label
is correct. The API has no production tap, independent source verification,
or outcome adjudication service. It therefore always reports
`real_shadow_runs: 0` and `promotion_ready: false`. A self declared request row
does not count toward the required 200 real shadow runs.

The journal is diagnostic and does not route or dispatch tools. The next
integration needs an authenticated production request source, committed agent
outcome provenance, independent route adjudication, and a shadow executor
whose gate is bound to the same declared YAML rule semantics as the static
proof. Held-out replay, at least 200 qualifying real shadow runs with at least
99% agreement, canary controls, runtime gate enforcement, and named approval
where applicable still block live promotion. The name Pallivra is provisional
pending trademark and domain clearance.
