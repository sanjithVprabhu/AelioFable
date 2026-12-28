# Canonical read-only compiler evidence

`aelio.flow_ir_evidence.compile_readonly_from_runs` is an offline bridge from
committed schema v9 runs to the narrow Flow IR v2 read-only compiler. It accepts
an exact list of 2–200 run IDs. It does not select candidates, infer business
success, replay held-out cases, change lifecycle state, or admit live traffic.

Each selected run must be completed, structurally complete, and explicitly
identified. Its single canonical root must name the declared ask in `objective`,
carry typed `facts` matching the catalog's `entry_facts`, and have the same
retained result as the catalog row. That result must explicitly include
`business_outcome: resolved`. A completed run without this label is unknown.
Each tool event must have a distinct timestamp, successful read-only registry
declaration, retained JSON arguments and result, and schemas that validate.
Any redacted value, missing event, ambiguous identity, failed step, or write
tool blocks compilation. The source trace IDs are taken from the canonical
rows, not supplied by the caller.

The result includes an `evidence_digest` of the selected catalog rows and
latest event rows, a registry digest, the rule digest in the candidate, and a
static proof. A later row revision changes the evidence digest and requires a
new review. `candidate_ready` means only that this bounded compiler and proof
accepted the retained training evidence. `promotion_ready` remains false.

Current ingestion does not generally supply an explicit business outcome or
typed entry facts for arbitrary agent traces. Those runs abstain until a
producer records them. The store and its source are not authenticated by this
bridge; source attestation, held-out provenance, shadow evidence, runtime gate
enforcement, and promotion controls remain separate release requirements.

## Combined offline review

`aelio.flow_ir_review.review_readonly_from_runs` accepts disjoint lists of
committed training and held-out run IDs, exact rule bytes, a read-only tool
registry, an isolated fixture context factory, and a named outcome evaluator.
It compiles and proves the candidate, replays every selected held-out run, then
reloads the training rows. A missing or unknown outcome, invalid proof, replay
failure, or changed training row leaves `review_passed: false`. The report
contains both evidence digests, the candidate graph and proof, replay counts,
blockers, and the remaining live gates. Its run split and evaluator are
caller-selected; it does not authenticate source traces or fixture code.
Before fixture dispatch, the combined review also compares canonical case
content across training and held-out selections without run IDs, trace IDs or
timestamps. Repeated identical training or held-out cases, or a case copied
between the two groups under a new ID, block the review. `content_split_checked`
is true only when this check completed and found no exact copies. Different
content is not proof of independent collection or source authenticity.
`review_passed` means this local offline check passed only.
`promotion_ready` is always false. No lifecycle transition or live dispatch
occurs.

## Durable offline review artifact

`aelio.flow_ir_review.record_readonly_review` runs the same combined review and
stores a completed replay report in `flow_review_artifacts` (catalog schema 12).
The report's canonical JSON hash is its review ID. Rows are append-only; a
new replay can produce a new ID because its receipt IDs differ. A review that stops before
held-out replay has no artifact ID. The catalog keeps the historical report,
including a failed replay, rather than rewriting its original verdict.

`inspect_readonly_review` re-reads the selected committed training and held-out
runs and checks their evidence digests, the graph and static proof, exact YAML
rule bytes, public registry declarations, and named outcome evaluator version.
It executes no tools. `evidence_current: false` means an input changed or
cannot be checked; the historical `review_passed` field remains the verdict at
recording time. Both recording and inspection always return
`promotion_ready: false`. The caller must provide the same isolated fixture
registry and exact rule bytes for inspection. The artifact does not authenticate
the source system, Python adapter bodies, or evaluator implementation, and it
does not qualify as real shadow evidence. The report may contain retained
argument constants, so it stays in the local catalog and its raw report is not
exposed by the HTTP API.

The local console lists these artifacts at `/app/flow-reviews` and exposes a
bounded, read-only summary through `GET /api/v1/flow-reviews` and
`GET /api/v1/flow-reviews/{review_id}`. The summary omits retained arguments,
tool results, rule text, and replay case payloads. It checks the immutable
artifact digest on each read and labels the verdict as historical. Current
evidence is **unknown** in the console: the exact rule bytes, registry and
outcome evaluator used for a review are not available to that HTTP reader.
Call `inspect_readonly_review` with those declarations to recheck current
evidence. Neither surface changes lifecycle state or grants promotion credit.
