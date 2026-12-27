# Offline Flow IR v2 admission preview

`aelio.flow_ir_router.preview_route` evaluates one structured request against
read-only Flow IR v2 candidates. It requires an exact declared ask, one
unambiguous candidate, valid typed slots, true entry preconditions, and a
passing static proof against the exact rule bytes. An invalid candidate,
unsupported node, Sage dependency, changed rule file, unknown guard, or
ambiguous ask returns the agent route. The result is only a recommendation for
an offline fixture; it never dispatches a tool or invokes the agent.

`compare_route_fixtures` accepts caller-attested expected flow or agent labels,
including ineligible requests. Its matrix counts wrong routes, abstentions and
unknown labels with the full fixture denominator. It does not authenticate
the labels or estimate a production wrong-route rate. Every result sets
`promotion_ready: false` and reports zero real shadow runs.

Live read-only routing still needs authenticated request and outcome capture,
held-out replay, at least 200 real shadow runs with at least 99% agreement,
runtime gate enforcement and canary controls. Side-effecting flows also need
the separate ordered-effect replay, named approval and executor acceptance
gates in [PALLIVRA-BUILD-PLAN.md](PALLIVRA-BUILD-PLAN.md). Pallivra is a
provisional name pending trademark and domain clearance.
