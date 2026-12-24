# Pallivra: product and delivery plan

**Working name:** Pallivra (Pallas Athena + Iris). **Status:** name and mark are provisional until jurisdiction-specific clearance. **Source of truth:** [technical spec v2](https://docs.google.com/document/d/1m71gPqFnanL0DFda-leG0gv-vp2GmLZUkb18rMGcZkg/edit) and [build guide v2](https://docs.google.com/document/d/1jVJf4LdfPPdjQkbfVJTfwRKXkO6FuuLXAjaHwn1xFEQ/edit), both 24 December 2026. The earlier v1 documents are superseded.

## Product contract

Given an OpenTelemetry trace stream from an existing agent, Pallivra identifies recurring **asks** and the **paths** used to answer them, then nominates stable paths as compilation candidates. A versioned typed flow represents each candidate. Static verification, held-out replay, shadow comparison, and explicit promotion gates determine whether the flow may handle traffic. A router admits only requests whose intent, slots, facts, and preconditions satisfy the flow. Everything else goes to the existing agent. Both routes dispatch tools through the same live rule gate and append audit records. A safe fallback run becomes new evidence for the next analysis cycle.

The first shipped surface is local analysis and candidate estimates. There is **no claim that compilation, Sage, or live side-effecting flows are already production ready**. The v2 spec describes the target system; repository status and acceptance evidence determine what may ship.

## Repository ownership and stable contracts

| Layer | Existing source | Next contract/work |
| --- | --- | --- |
| Record | [aelioscope](https://github.com/sanjithVprabhu/aelioscope), `contracts/schema/0.2`, Python and Node SDKs | Schema 0.2 fixtures, PII redaction before export, CI, opt-in body retention, matching canonical hashing |
| Analyse | [AelioFable](https://github.com/sanjithVprabhu/AelioFable), `aelio/ingest.py`, `ir.py`, `spheres.py`, `variants.py`, `analytics.py`, `cli.py` | Schema 0.2 reader, ask/path report, conservative compilation candidates and savings estimates, public demo |
| Compile and verify | AelioFable `workflows.py`, `mining.py`, `constraints.py`, `policycore.py` | Flow IR v2, deterministic compiler and graph verifier, held-out replay harness |
| Route and run | AelioFable `runtime.py`, `executions.py`, `control.py`; [AelioConvox](https://github.com/sanjithVprabhu/AelioConvox) harness | Router, typed slot filling, safe executor, lifecycle state machine |
| Enforce | AelioFable `aelio_gate/` | Shared rule semantics across historical audit, static check, and every live tool dispatch |
| Trust | [tiny-transformer-lab](https://github.com/sanjithVprabhu/tiny-transformer-lab), `rsi_handoff/code/convlearn/` | New Sage product service; keep research code separate and reproducible |
| Store/search | [aelioinfra](https://github.com/sanjithVprabhu/aelioinfra), [Astrolobe](https://github.com/sanjithVprabhu/Astrolobe) | Single-tenant trace durability first; graph/vector sidecar later, after recovery and isolation defects close |

Four versioned contracts control integration: (1) trace schema 0.2 and golden fixtures; (2) YAML rule grammar and decision semantics; (3) Flow IR and lifecycle events; (4) Sage claim, belief, retraction, and provenance API. Changes to a contract require compatible fixtures in each consuming repo before merge. Keep old `aelio` package names until an explicit migration plan covers imports, data files, PyPI/npm availability, CLI commands, and upgrade behavior.

## Reference architecture

```mermaid
flowchart LR
  A[Existing agents] -->|OTLP 0.2 spans| R[Record and redact]
  R --> T[(Local traces / single-tenant store)]
  T --> N[Analyse asks, paths, costs, rule divergence]
  N --> C[Compile Flow IR candidate]
  C --> V[Static check + held-out replay]
  V --> S[Shadow comparison]
  S --> L[Canary and live registry]
  Q[New request] --> U[Router]
  U -->|match, slots and preconditions pass| L
  U -->|otherwise| A
  L --> X[Flow executor]
  X --> G[Tool gate]
  A --> G
  F[Sage fact service] --> U
  F --> G
  G --> O[Real tools]
  U --> J[(Append-only audit)]
  X --> J
  G --> J
  J --> T
```

For a single customer start with local files and SQLite/Postgres as appropriate. Hosted rollout begins with one tenant per deployment. Astrolobe remains a sidecar until fail-open crash recovery and tenant isolation have independent tests. Do not make request matching depend on a vector index initially: deterministic intent and structured inputs are sufficient for early pilots, while uncertainty routes to the agent.

## Flow IR v2 and promotion rules

A flow document has `schema_version`, immutable `flow_id` and `version`, ask and owner, typed input slots, preconditions, source trace IDs, rule file digest, lifecycle state, approver, and a graph of nodes. Node types: typed tool call; decision over slots, earlier outputs or Sage belief; bounded model step with input/output schema, token ceiling and validator; approval with timeout and deny default; bounded loop; and success/agent/human exit. Tool nodes declare read-only versus side effect. Side effects require a stable idempotency key, receipt and compensation/reconciliation definition. Edges are explicit. There is no arbitrary expression evaluator or unbounded back edge.

The compiler may propose candidate graph structure with an LLM, but acceptance is deterministic:

1. Select recurring asks and paths using weighted volume, explicit outcome evidence, step stability, known cost basis, and exclusion of policy violations. Publish the calculation and its unknowns.
2. Align source traces, lift changing values into typed slots, infer only short predicates that exactly fit training examples, and mark irreducible judgement as a bounded model step. Record all source IDs and transformations.
3. Reject malformed graphs, unreachable exits, unbounded loops, untyped arguments, missing compensation, and any path that violates the versioned YAML rule file. Verify **every possible path** to each side-effecting node.
4. On traces withheld from compilation, require at least 99% outcome agreement for read-only flows and **100% agreement on ordered side effects** for side-effecting flows. Treat missing outcomes as unknown, not successes.
5. Run beside the agent for at least 200 real requests and reach at least 99% agreement before promotion. Record a confusion matrix by ask, including wrong routes and abstentions.
6. Require a named approver for flows that move money or modify records. Canary at 5%, 25%, then 100%, with automatic halt on any policy hit or material divergence. A gate hit demotes the flow even if the static proof passed.
7. Recheck rule versions, tool schema versions, fact dependencies and drift continuously. A withdrawn Sage fact stops dependent in-flight runs and blocks new admission; stale flows demote to shadow.

Candidate, shadow, canary, live, retired and demoted transitions must be stored with actor, timestamp, reason, content digest, evidence snapshot and rule version. No UI button may skip a transition.

## Safe executor: release blockers

The independent [Run 2 review](https://github.com/sanjithVprabhu/AelioFable/blob/master/docs/RUN2-INDEPENDENT-REVIEW.md) reported 910 passing tests but five fresh failing behavior probes and 96 partially evidenced acceptance items. Passing the original suite does not close them. Convert the five probes into maintained regressions with failing-before and passing-after evidence.

| ID | Required repair and proof |
| --- | --- |
| IV01 | Derive every visible factual claim, including renderer headers, from validated request/evidence. Test altered budget, invented feature, wrong category and false no-match output through evaluator and import paths. |
| IV02 | Enforce real effect-adapter deadlines; reject a configured timeout that the adapter cannot honor. A timeout after dispatch has outcome `unknown`, never a blind retry. Bound locks and shutdown too. |
| IV03 | A 500 after execution cannot reopen an operation. Persist dispatch/receipt state and reconcile it; only a proven undispatched attempt may be replayed. |
| IV04 | Reserve `max_calls` atomically at policy task/tool scope before dispatch, counting in-flight reservations. Test concurrent calls across contexts and resources. |
| IV05 | Publish authorization facts only from a committed execution generation. A late abandoned branch may be audited but cannot authorize a later action. |

The side-effecting executor remains disabled until IV02–IV05 are independently verified, including restart, cancellation and concurrency tests. Use idempotency keys at the downstream effect adapter as well as in the workflow record. Compensation cannot make an irreversible effect safe; an uncertain effect requires reconciliation and human handling.

## Sage: research to product boundary

The research handoff reports that consensus + grudge + undo adopted 0% of planted lies on a real Qwen2.5-0.5B test across three seeds, against 50–55% in a learn-all arm. It also learned only about 45–52% of genuine updates. These are research results on bounded worlds, **not a production reliability guarantee**. PRABHU's growing network reduced forgetting on an eight-subject test but worsened overall quality against ordinary fine tuning; that work stays outside the initial product runtime.

Port the fact ledger and policy, not model training: `sources`, immutable `claims`, `facts`, `support`, `source_strikes`, `belief_decisions`, `retractions` and `flow_fact_dependencies` with tenant-scoped identities and a transactional revision. API: `add_claim`, `believe`, `flag_source`, `confirm`, `set_policy`, `audit`. A belief response contains value/unknown, confidence basis, supporting and opposing claim IDs, fact revision, policy version and expiry. The gate and flow decision nodes are the initial callers. A source earns trust only against a frozen trusted base or an authoritative system of record, never against facts learned from that same source chain. Treat correlated sources as one support group. Retraction traverses dependent beliefs and flow decisions; an executor checks the current fact revision before each consequential dispatch.

Tests must cover collusion, stale claims, authoritative updates, unknown facts, lying sources, withdrawal during a run, tenant boundaries, concurrent claims and restart. Because genuine update recall is limited in the research, the product must expose `unknown` and a human/agent fallback instead of silently treating old knowledge as correct forever.

## Product surfaces and honest copy

The local console should answer: What asks recur? Which paths serve each ask? How many runs and how much measured cost belong to each path? Which paths diverge from rules? Which paths *might* compile, on what evidence and with what unknowns? The flow screen adds graph, source traces, static proof, replay/shadow results, state, fallback rate and modeled savings. The rules screen shows one rule version and its historical and live effects. The facts screen shows provenance and retractions. The gate log links a decision to its trace, rule and belief revision.

Every estimate states its denominator, sampling correction, cost coverage and assumptions. “Avoidable model cost” is an upper bound until bounded model steps and runtime overhead are measured. The landing page must say **in development** and avoid presenting research benchmarks as customer savings.

## Delivery plan and gates

| Stage | Target window from v2 guide | Shippable result | Exit evidence |
| --- | --- | --- | --- |
| 0. Baseline | Immediate | Clean checkouts, contract inventory, CI state, five review regressions | Reproducible install; baseline test report with known failures |
| 1. Local wedge | Weeks 0–3 | Schema 0.2 ingest, asks/paths, conservative candidates and savings report, public demo | Golden fixture compatibility, sampled-count correctness, unknown-cost behavior, demo from fresh install, docs and CI |
| 2. Safe core | Weeks 2–6 | Flow IR v2 plus IV02–IV05 executor repairs | Deterministic graph validation, concurrency/restart/timeout tests, no unsupported side effects admitted |
| 3. Shadow | Weeks 4–12 | Compiler v0, static verifier, replay, gate watch mode, 3–5 partner pilots | Held-out thresholds and 200-run shadow gate met per flow; traceability from graph to source and rules |
| 4. Read-only live | Months 3–6 | Router, guarded read-only execution, single-tenant hosted service | Wrong-route rate under 1%, rollback/demotion drill, latency and cost measured on actual pilot runs |
| 5. Consequential live | Months 5–9 | Enforced gate, Sage service, human approval and canary for effects | All safety blockers closed, 100% replay side-effect agreement, effect reconciliation and incident drill |
| 6. Search and scale | Months 8–12 | Cross-conversation search, durable store, first large customer | Isolation, backup/restore, fail-closed recovery, retention and load tests |

The 8-week targets in v2 (50% of top-three asks routed to flows, 80% lower model cost and 5× lower median latency for flow-handled runs, zero policy violations) are **pilot goals**, not achieved figures. A missed target should be reported with corpus, denominator and explanation.

## Next 48 hours: autonomous execution sequence

1. **Architect:** freeze the four contract drafts and acceptance matrix; map every v2 requirement to source or new module. Identify mutually exclusive edits before work starts.
2. **Product/UI:** deliver the provisional brand system, responsive landing page and static product demo. Label simulated data. Verify keyboard navigation, mobile layout, loading/empty/error copy, and claim provenance.
3. **Analysis engineer:** implement the candidate report with a conservative denominator and explainable ranking; test known/unknown cost, sampling, outcomes and rule violations. Run the existing unit suite and demo CLI.
4. **Runtime engineer:** move IV02–IV05 counterexamples into tests, repair one boundary at a time and keep side effects disabled until all four pass. Preserve the existing database and workflow compatibility.
5. **Verification engineer:** independently run focused tests for each change, then integration and a fresh-install smoke run. Review UI against the copy contract and inspect the change set for secrets, accidental data migration and unsupported claims.
6. **Integrator:** reconcile shared interfaces, produce a release report with pass/fail evidence and remaining blockers, and keep any unmet promotion gate explicit. Publish or deploy only after its own release gate is met.

Handoffs are concrete artifacts: a contract or design file, a diff/branch, named test results, and a reviewer verdict. UI work consumes versioned API contracts; engineering supplies example payloads and error states; verification tests the integration rather than only each module. Parallel work uses separate files or branches, with one integrator responsible for merges. Cursor, when authenticated, should take a bounded module or independent verification task in its own worktree and return its diff and test output; it should not concurrently edit the same files as the primary coding agent.

## Decisions and limits

- **Name:** Pallivra is provisional. An exact-name web search is insufficient to certify trademark freedom, domain ownership or package availability. Search target jurisdictions and classes, similar spellings/sounds, domain records, PyPI, npm and GitHub before filing or renaming packages.
- **License:** retain the current repo licenses while deciding whether the compiler is open source. Do not gate engineering work on this business decision; keep compiler and hosted orchestration behind clear package boundaries.
- **Remote access:** the Cursor CLI needs an authenticated user session before a personal worker can be enabled. Expose only the designated project workspace and avoid credential sync. Verify worker registration and termination behavior before leaving it on during travel.
- **Research:** pending RSI and PRABHU follow-up runs do not block Stage 1. Import new results only after the source files and dates are verified.
- **Production:** two days of local engineering cannot establish the held-out replay, 200-run shadow, partner canary, security isolation or human approval evidence required for live consequential workflows. Ship a reviewed local alpha and keep the remaining gates explicit.

## Independent QA matrix for the current sprint

| Boundary | Probe | Pass condition |
| --- | --- | --- |
| Candidate volume | Same path with 20 distinct runs and nonuniform sampling weights | `observed_runs` counts retained runs; `estimated_population`, share and spend use weights; any success threshold uses the same weighted basis or explicitly marks it unknown |
| Candidate outcomes | Missing outcome, error, abandoned run, and failed span | None can be silently counted as a success; each blocker is visible in JSON |
| Candidate path stability | Same collapsed path but different repeat counts or raw step order | Candidate remains evidence-needed; raw variant samples link to original trace IDs |
| Candidate cost | One model with unknown pricing and one fully priced path | Unknown cost stays `null`; known historical model spend is labelled a gross upper bound and never reported as net savings |
| Candidate policy | No rule file, empty rule file, and a declared rule violation | None can appear promoted or verified; violating rule ID appears in output |
| Candidate unit | A conversation containing two distinct user requests | Two run-level paths are reported or the report explicitly limits itself to session paths; no one “routine” candidate is inferred by concatenating unrelated asks |
| IV02 | Slow effect adapter with short timeout, then late completion | Call returns by its supported bound with `unknown`/reconciliation semantics; unsupported inline configuration is rejected before dispatch; no blind repeat |
| IV03 | Effect succeeds and response publication fails, then same-key retry | Exactly one effect; retry replays/reconciles receipt, never invokes effect again |
| IV04 | Two concurrent same-task calls against `max_calls=1`, including different resources | One dispatch at most; in-flight reservation consumes the slot; subsequent attempts cannot bypass it |
| IV05 | Parallel branch returns an authorizing fact after sibling failure, cancellation or timeout | Late result remains auditable but cannot satisfy `has_fact` or unlock a protected tool call |
| Landing interaction | Switch routine ↔ exception with keyboard and pointer | `aria-pressed`, request, route and explanation change together; no console exception; sample state is clearly labelled |
| Landing access | 320/390/768/1440 px, keyboard tab order, reduced motion, contrast | No horizontal overflow or clipped CTA; all navigation reachable; informative small text ≥4.5:1 contrast; motion respects user preference |
| Landing claims | All repository links, research link, status text | Links resolve to the intended public source; planned capabilities and three-seed research are not represented as shipped customer results |

The independent tester records command, platform, commit/diff identity, fixture, expected and observed result for each row. A static parse or unit test alone does not prove the browser interaction or the external effect boundary.
