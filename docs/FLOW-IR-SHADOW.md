# Offline read-only comparison report

`aelio.flow_ir_shadow.compare_readonly_fixture` wraps the signed fixture
manifest and committed-run replay bridge. It compares a read-only candidate
against the recorded outcome and result of each selected held-out run, then
reports route, outcome, and exact-result counts for the declared ask. The
denominator includes every selected run. An agent or human exit is an
abstention; a blocked call, missing result, failed evaluator, or unreported
case is unknown agreement, never a match. A refused manifest has no trusted
denominator and causes no fixture dispatch.

The report carries flow, rule, registry, and committed-evidence digests plus
the named outcome evaluator version. It lists case receipt IDs and blockers.
The selected-run denominator is retained after manifest verification even if
static proof or replay stops before any case executes. Unreported cases count
as unknown. `signed_manifest_verified_pre_dispatch` describes the signature
and committed rows at preflight; a later row change still fails comparison.
`comparison_evidence_valid` requires the committed rows to remain stable after
replay. If they change, previously reported matches become unknown in this
report, including the per-case status and aggregate counts.
The HMAC key must be controlled outside the repository and fixture corpus.
The caller must provide isolated fixture adapters; the `fixture` flag does
not keep an adapter from reaching a real service.

This is **offline fixture evidence**, not observation on live requests. The
report always says `promotion_ready: false` and counts as zero of the required
200 real shadow runs. Real shadow promotion still needs at least 99% agreement,
held-out replay, runtime gate enforcement, a named approver where applicable,
and canary controls. The report does not route traffic or run side effects.
The selected corpus contains only the declared ask. It has no adjudicated
ineligible requests, so wrong-route rates and a full confusion matrix remain
unavailable (`expected_route_coverage: false`).

See [FLOW-IR-REPLAY.md](FLOW-IR-REPLAY.md) for the replay and provenance limits.
