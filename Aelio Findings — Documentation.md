# **Aelio Findings — Documentation** 

Sep 23, 2026 · [Tejas Gowda](mailto:tejas@develup.in)

All 85 findings from the Aelio telemetry registry, classified by type, action class, and whether the fix is hard-set, user-tunable, or just a human accept/reject with nothing to tune.

## **Glossary — the three axes**

**Type**

* **Ceiling** — the fix is a numeric limit (a max, cap, or duration) enforced going forward.  
* **Structural** — the fix is a binary rule (require, block, validate) with no number to set.  
* **Threshold** — the fix is a numeric value used only to trigger an alert, never to block anything.  
* **Config/Alert** — the fix is a non-numeric alert or triage decision (mark, pin, retire, attach).  
* **Investigate** — no fix at all; the finding exists to be looked into, not acted on directly.

**Class**

* **A (Enforce)** — writes/edits constraints.yaml; always behind a dry-run preview before it commits.  
* **B (Configure)** — Aelio-side config — alerts, thresholds, digests; never touches the customer's enforcement surface.  
* **C (Investigate)** — read-only navigation into evidence; no write at all.  
* **D (Route)** — ticket creation, export, or handoff out of Aelio entirely; moves evidence somewhere else rather than acting on it in place.

**Commit model**

* **Hard-set** — the system enforces a floor or ceiling the user can tighten but not loosen past, because a bad value has consequences beyond the customer's own account.  
* **Tunable** — Aelio proposes a mined default; the user can edit the number before committing.  
* **Human commit** — no number to tune — the user accepts or rejects the rule as mined, nothing else to adjust.  
* **N/A** — nothing to commit; the finding is read-only.

**Conformance tier**

| Tier | Claim |
| :---- | :---- |
| L0 | Structure — spans parse into cases/steps at all |
| L1 | Timing — start/end timestamps are trustworthy |
| L2 | Cost — token/cost usage is populated |
| L3 | Cache — cache hit/miss is distinguishable |
| L4 | Semantics — tool/activity typing is reliable enough for behavior findings |
| L5 | Change — before/after state is captured for diffing |
| L6 | Control — the adapter can accept a write-back (block/deny) from Aelio, not just emit reads |

A finding's tier is the *minimum* an adapter must reach before that finding can render honestly for that customer — below it, the finding shows locked with a plain-language reason rather than a wrong or missing number (§2.3 of the architecture handover). **N/A** means the finding isn't gated by the customer's adapter at all — either it depends on Aelio's own internal action/draft/gate tracking, or (conformance-gap, adapter-version-regression) it's a meta-finding about conformance itself.

Every Class A and Class B finding requires an explicit human commit before it takes effect — the Hard-set/Tunable/Human-commit split describes what's *inside* that commit step, not whether the step exists. Nothing in the current spec auto-applies.

## **Findings glossary — definitions & why they matter**

**Cost & Spend**

* **context-growth-uncompacted** (*Context growth inside cases*) — a case's context balloons well beyond its starting size because history isn't being compacted. **Why it matters:** Left unfixed, every case in the affected variant pays a growing token tax indefinitely — it's the single largest silent cost-creep pattern in long-running agents.  
* **expensive-tail-variant** (*Expensive tail variant*) — a specific variant accounts for a disproportionate share of spend relative to its traffic. **Why it matters:** A handful of paths can quietly account for a majority of total spend; without this, cost review looks at averages and misses where the money actually goes.  
* **tool-repeat-loop** (*Loop tax on a tool*) — a tool gets called far more times than needed within a single case. **Why it matters:** Loops are the most common way an agent burns budget with zero added value — catching this early stops a single misbehaving tool from dominating the cost line.  
* **cache-miss-inflation** (*Avoidable cache misses*) — cost inflated because caching that should be hitting isn't. **Why it matters:** Caching is the cheapest lever in the cost stack; a miss that should be a hit is pure margin loss with no user benefit.  
* **oversized-tool-schema** (*Unused tool schema bloating every call*) — tool definitions include fields never used, adding token cost to every call. **Why it matters:** Schema bloat taxes every call in a session regardless of whether the case ever needed those fields — a fixed cost multiplied by volume.  
* **model-overkill** (*Cheaper model would resolve equivalent cases*) — cases resolved by an expensive model that a cheaper one could handle equally well. **Why it matters:** Routing to an expensive model for work a cheap one handles equally well is the highest-leverage, lowest-risk cost fix available — no behavior change, pure savings.  
* **duplicate-tool-call** (*Same tool call issued twice in one step*) — the same tool call issued twice within one step. **Why it matters:** Exact duplicate calls are unambiguous waste with no judgment call required — the safest possible fix in the whole registry to ship.  
* **rate-limit-retry-cost** (*Cost from retries triggered by provider 429s*) — spend inflated by retries caused by hitting a provider's rate limit. **Why it matters:** 429 retries convert a provider-side rate limit into customer-side spend; left alone it scales with traffic, not with value delivered.  
* **streaming-abandoned-cost** (*Output tokens billed after client disconnected mid-stream*) — output tokens billed after the client disconnected mid-stream. **Why it matters:** Billing continues after the user has already left — this is spend with zero chance of ever reaching an outcome.  
* **context-stuffing-low-relevance** (*Retrieved documents included but never referenced in the response*) — retrieved documents included in context but never referenced in the response. **Why it matters:** Retrieval that pads the prompt without ever being used inflates every call's cost and crowds out context that might actually matter.  
* **single-session-cost-spike** (*One session's cost is a statistical outlier vs. its own variant*) — one case costs far more than its peers in the same variant. **Why it matters:** Outlier cases are the earliest signal of a cost problem before it becomes a pattern — catching one early can prevent it from becoming the next expensive-tail-variant.  
* **fallback-model-cost-delta** (*Silent fallback to a different (often pricier) model mid-case*) — a case silently switches models mid-way, often to a pricier one. **Why it matters:** A silent model fallback changes the unit economics of a case without anyone deciding it should — it should be a visible decision, not something that just happens.  
* **system-prompt-bloat** (*System prompt growing release over release*) — the static system/instruction prompt has grown across prompt\_version releases, inflating the token cost of every call regardless of case. **Why it matters:** Unlike context-growth-uncompacted (which is per-case), this tax hits every single call platform-wide — a small per-call increase compounds across the entire traffic volume, making it one of the highest-leverage line items to catch early.  
* **redundant-subagent-fanout** (*Overlapping work across parallel sub-agents/tool calls*) — two or more sub-agents or parallel tool calls within the same case perform materially overlapping work (near-identical inputs/outputs) that could have been resolved once and shared. **Why it matters:** Multi-agent and sub-agent architectures make this pattern easy to introduce accidentally — every case that fans out pays for the overlap on every run, and it scales with adoption of multi-agent patterns rather than staying rare.  
* **stale-price-table-drift** (*Cost attribution using a stale or mismatched price-table row*) — a span's cost was computed by joining against a price-table row that doesn't match the price actually in effect at the span's timestamp (a provider repriced and the table wasn't updated in time, or the versioned join picked the wrong row). **Why it matters:** This is the integrity check behind every dollar figure on the console — if this silently breaks, every cost tile above it is quietly wrong, and nobody would know without this finding.

**Reliability & Outcome**

* **sessions-never-close** (*Sessions that never close*) — a case ends with no terminal state and no error. **Why it matters:** An open session with no terminal state hides both cost and failure — it can't be counted as resolved, wasted, or failed, so it corrupts every rate computed against 'resolved' cases.  
* **silent-failure** (*Silent failure, no terminal error*) — a case completes without erroring but didn't actually solve anything. **Why it matters:** A case that ends without error but without success is the most dangerous reliability failure mode — the system that should have flagged it stays quiet.  
* **retry-storm** (*Retry storm on a single step*) — one step gets retried excessively. **Why it matters:** Uncontrolled retries on one step can multiply both cost and latency from a single failure — the reliability equivalent of a cost loop.  
* **variant-never-terminates** (*Variant with no terminal state*) — an entire path through the DFG has no edge into a terminal node. **Why it matters:** A path with no terminal state can never be counted as resolved or failed — every KPI built on 'resolution' silently excludes it.  
* **timeout-cluster** (*Cases clustering at a timeout boundary*) — cases clustering right at a timeout boundary, suggesting the timeout is cutting them off rather than them finishing naturally. **Why it matters:** Cases piling up exactly at the timeout boundary usually means the timeout is miscalibrated, not that the work is genuinely that slow — a config change can resolve a whole cluster of 'failures.'  
* **partial-completion-reported-success** (*Partial result reported as success*) — a case reports success without completing the full task. **Why it matters:** This is a trust-destroying pattern — a case that looks successful in every aggregate but didn't actually finish the job for the user.  
* **tool-error-unhandled** (*Tool returned an error the agent never branched on*) — a tool returned an error the agent never branched on. **Why it matters:** An agent that doesn't branch on a tool error will usually keep going as if it succeeded — this is upstream of most silent-failure and partial-completion cases.  
* **hallucinated-tool-call** (*Agent invoked a tool name that doesn't exist in its schema*) — the agent invoked a tool name that doesn't exist in its schema. **Why it matters:** A call to a tool that doesn't exist is a correctness bug in the agent's own reasoning, not a data or environment issue — it needs schema-level enforcement, not a retry.  
* **user-abandonment-mid-flow** (*User exited before the agent reached a terminal state*) — the user exited before the agent reached a terminal state. **Why it matters:** Users who leave before completion are the clearest behavioral signal that something in the flow is too slow, too confusing, or broken — and they never file a complaint.  
* **negative-feedback-spike** (*Explicit thumbs-down / negative signal rate rising*) — explicit thumbs-down or negative signal rate trending up. **Why it matters:** Explicit negative signal is the highest-confidence, lowest-latency indicator that something regressed — it should be the fastest-triaged finding in the band.  
* **human-handoff-rate-high** (*Agent escalating to a human more than baseline*) — the agent is escalating to a human more than its baseline rate. **Why it matters:** A rising handoff rate is either a capability gap in the agent or a policy that's too conservative — either way it directly measures how much of the promised automation is actually happening.  
* **tool-output-nondeterminism** (*Same tool call, materially different results*) — the same tool invoked with the same arguments returns materially different results across calls within a short window, independent of any state change. **Why it matters:** Nondeterminism at the tool layer poisons every finding built on top of it — the agent can look unreliable when the actual fault is a flaky dependency, and today nothing distinguishes the two.  
* **multi-step-cycle-without-progress** (*Agent cycling across steps with no forward progress*) — the agent's path revisits the same set of steps/tools in a loop across two or more distinct activity types, with no state change between iterations — a cycle, not just one tool repeated. **Why it matters:** tool-repeat-loop only catches one tool hammered in place; this catches the broader and often costlier pattern of an agent bouncing between two or three tools indefinitely without ever converging.

**Behaviour & Variance**

* **new-variant** (*New, unreviewed variant appeared*) — a path through the DFG that hasn't been seen or classified before. **Why it matters:** Every new path the agent takes is either a legitimate new use case or unreviewed drift — this is the first checkpoint that decides which.  
* **variant-violates-policy** (*Variant violates an active rule*) — a known path breaks a rule that's already live. **Why it matters:** A path that violates an active rule but wasn't blocked means the rule and reality have diverged — this is the mined-rule equivalent of a bug report.  
* **expensive-variant** (*Variant materially more expensive than peers*) — one path costs meaningfully more than others solving the same job. **Why it matters:** A variant that costs materially more than its peers for equivalent work is where cost and behavior findings intersect — often the same underlying fix as expensive-tail-variant, caught earlier and per-variant.  
* **drifting-variant** (*Variant's behavior shifting week over week*) — a path's cost, length, or outcome rate is trending rather than stable. **Why it matters:** Behavior that shifts week over week with no corresponding release is a signal the model or environment changed underneath the product, not that the product changed.  
* **orphaned-tool-call** (*Tool invoked but result never consumed*) — a tool's output is invoked but never consumed downstream. **Why it matters:** A tool call whose result is never used is either dead code in the agent's reasoning or a sign it isn't actually conditioning on what it fetches — both worth knowing.  
* **variant-count-explosion** (*Number of distinct variants growing faster than case volume*) — the number of distinct variants is growing faster than traffic explains. **Why it matters:** Variant growth outpacing case growth means the agent is getting less predictable per unit of traffic, which makes every downstream finding harder to generalize from.  
* **converging-variant** (*Two previously distinct variants merging into one path*) — two paths that used to diverge are now behaving the same. **Why it matters:** Paths merging is usually healthy consolidation, but it's worth a glance to confirm it isn't masking a regression that happens to look like an existing path.  
* **rare-path-high-cost** (*Low-frequency variant carrying disproportionate cost share*) — an infrequent path costs far more than its traffic share would suggest. **Why it matters:** Low-frequency, high-cost paths are easy to miss in aggregate views precisely because they're rare — but the cost concentration is real and compounds every time that path is hit.

**Policy / Safety / Compliance**

* **rule-ready-to-promote** (*Mined rule ready to promote*) — a draft rule inferred from near-misses has enough evidence to go live. **Why it matters:** This is the mechanism that turns observed near-misses into an actual enforced rule — without promotion, every pattern Aelio detects stays advisory forever.  
* **rule-blocking-healthy-work** (*Active rule blocking legitimate sessions*) — a live rule is generating false positives against normal work. **Why it matters:** A rule that blocks legitimate work erodes trust in enforcement faster than almost anything else — false positives are the main reason customers turn enforcement off.  
* **rule-degrading** (*Rule's precision degrading over time*) — a rule that used to be accurate is drifting toward more errors. **Why it matters:** A rule whose precision is falling is heading toward rule-blocking-healthy-work if untouched — this is the early-warning version of that finding.  
* **precondition-skipped** (*Required precondition step skipped*) — cases reach a sensitive step without first completing the step meant to gate it. **Why it matters:** A skipped precondition means the agent reached a step it wasn't supposed to be able to reach — a process-integrity failure, not just a policy nuance.  
* **pii-in-unredacted-span** (*Field matching PII pattern outside redaction policy*) — a span contains what looks like personal data the redaction policy doesn't cover. **Why it matters:** This is a direct compliance and trust exposure — data that should never leave the customer's process unredacted, doing exactly that.  
* **prompt-injection-detected** (*Input pattern matching a known injection signature*) — input resembles a known prompt-injection pattern. **Why it matters:** Undetected injection is a security failure with the agent itself as the attack surface — every case matters regardless of whether it 'worked.'  
* **tool-permission-denied-loop** (*Agent repeatedly retrying a tool it's not authorized to call*) — the agent keeps retrying a tool call it isn't authorized for. **Why it matters:** An agent that keeps retrying a call it's not authorized for is both wasting spend and repeatedly probing a boundary it shouldn't be near.  
* **rule-never-triggered** (*Active rule with zero matches since creation*) — a live rule has never once fired, suggesting it's obsolete or miscalibrated. **Why it matters:** A rule with zero matches is either dead weight cluttering the policy surface or a sign the risk it was written for no longer occurs — both worth resolving one way or the other.  
* **policy-rule-conflict** (*Two active rules contradict each other*) — two currently-active rules produce opposite gate decisions on the same condition (one requires what the other forbids), so the actual outcome depends on evaluation order rather than intent. **Why it matters:** Every other Policy finding assumes rules are individually well-behaved; this is the one that catches when the rule set itself is inconsistent, which no amount of per-rule tuning would ever surface.  
* **jailbreak-pattern-detected** (*Input pattern matching a known jailbreak signature*) — input resembles a known jailbreak pattern — an attempt to get the agent to override its own behavioral guidelines or persona restrictions — distinct from prompt injection, which targets the agent's tool-use/data pipeline rather than its own policy adherence. **Why it matters:** Injection and jailbreak are different attack surfaces with different fixes; folding them into one finding would blur two signatures that need separate detection tuning and separate response playbooks.

**Context & Memory**

* **stale-memory-reference** (*Agent acting on memory older than policy allows*) — the agent acts on a memory value older than policy allows. **Why it matters:** Acting on memory past its trust window means decisions get made on facts that may no longer be true — a correctness risk disguised as a performance optimization.  
* **memory-write-without-read** (*Memory written but never referenced again*) — stored memory that's never subsequently used. **Why it matters:** A memory write that's never read again is pure storage and processing cost with no behavioral benefit — the cheapest possible fix in the whole registry.  
* **context-window-thrash** (*Repeated truncation/re-injection cycles*) — context is cut and re-added repeatedly within a case, wasting tokens. **Why it matters:** Repeated truncation/re-injection cycles both cost tokens and risk losing the exact fact the next cycle needed — a cost and reliability problem at once.  
* **truncation-dropped-required-fact** (*Truncation removed context the agent later needed*) — a compaction or truncation step discarded something the agent later needed. **Why it matters:** This is the failure mode that makes aggressive compaction dangerous — the fix for context-growth-uncompacted can directly cause this one if tuned too hard.  
* **cross-session-context-leak** (*Context bleeding across cases due to low case-id confidence*) — one case's context appears to leak into another because grouping confidence is low. **Why it matters:** Context bleeding across cases is a correctness and privacy risk simultaneously — one case's data influencing another's response.  
* **memory-conflict-unresolved** (*Two memory writes conflict and neither was reconciled*) — two memory writes contradict each other with no reconciliation step. **Why it matters:** An unresolved conflict means the agent is carrying two contradictory facts forward — the next decision built on either one is a coin flip.  
* **memory-expired-mid-task** (*Memory expired before the task that needed it finished*) — a memory value crossed its max\_memory\_age ceiling while a task that depended on it was still in progress, so the case finished on memory that had already technically expired mid-flight. **Why it matters:** stale-memory-reference catches memory that was already too old when read; this catches the sharper failure — a memory-age ceiling tuned correctly for most cases quietly breaking the slow-running ones, exactly the risk flagged when max\_memory\_age was first introduced.

**Latency & Performance**

* **p95-time-to-resolution-unknown** (*Timing data insufficient for a resolution-time percentile*) — not enough trustworthy timing data to compute a percentile honestly. **Why it matters:** Rendering unknown here is itself the finding — it flags that no latency claim on this screen can currently be trusted, which is more valuable than a fabricated number.  
* **latency-outlier-tool** (*One tool dominating case latency*) — a single tool call accounts for most of a case's total time. **Why it matters:** One slow tool dominating case time is usually the single highest-leverage latency fix available — faster than optimizing everything else combined.  
* **sequential-should-be-parallel** (*Independent steps run sequentially*) — independent steps with no dependency on each other still run one after another. **Why it matters:** Steps with no dependency between them that still run sequentially are pure latency left on the table with zero behavior-change risk to fix.  
* **cold-start-latency-tax** (*First call in a session consistently slower (no warm cache/connection)*) — the first call in a session is consistently slower due to an unwarmed cache or connection. **Why it matters:** A consistent first-call tax affects every session's very first impression — the moment users are most likely to judge the product's speed.  
* **idle-session-held-open** (*Session holding resources with no activity for an extended period*) — a case sits open holding resources with no activity for an extended period. **Why it matters:** Resources held for an idle session cost money and capacity for no active work — this category's version of pure waste.  
* **queueing-delay-dominant** (*Wait-in-queue time exceeds actual processing time*) — most of a case's latency is waiting in queue, not actual processing. **Why it matters:** When wait time dominates over actual work time, no amount of per-step optimization will move the needle — the fix is capacity, and this finding is what proves it.  
* **time-to-first-token-high** (*Time to first token exceeds target*) — the delay between a request starting and the first output token streaming back exceeds the configured target — distinct from total resolution time, and the metric users actually feel first. **Why it matters:** For a consumer-facing chat product, TTFT is what a user experiences as "is this thing responsive" — a case can have a perfectly fine total resolution time and still feel broken if the first token takes too long.

**Security & Data Boundary**

* **data-boundary-crossing** (*Agent output crossed a declared data boundary*) — agent output crossed a declared data boundary it was supposed to stay within. **Why it matters:** This is the most severe class of finding in the registry — output crossing a declared boundary is a live security incident, not a tuning opportunity.  
* **unauthorized-tool-access** (*Tool invoked outside its granted scope*) — a tool call happened without the authorization it required. **Why it matters:** A tool invoked outside its granted scope means the authorization model has a gap an agent actually found — this needs to close immediately, not get monitored.  
* **credential-like-value-in-span** (*Span field matches a credential pattern*) — a span contains something that looks like an API key, password, or token. **Why it matters:** A credential-shaped value outside the redaction policy is one step from a real leak — catching the pattern is what stands between a near-miss and an incident.  
* **redaction-policy-hash-mismatch** (*Span's redaction hash doesn't match the currently active policy*) — a span's redaction fingerprint doesn't match any known policy version. **Why it matters:** A hash mismatch means a span may have been redacted under an out-of-date policy — the integrity check that makes the redaction guarantee auditable rather than assumed.  
* **privileged-path-violation** (*Internal caller observed bypassing the public serving API*) — an internal caller was observed bypassing the public serving API. **Why it matters:** Any internal caller bypassing the public serving API breaks the no-privileged-path rule that makes the whole API trustworthy as a platform surface — a foundational integrity check, not a customer-facing one.  
* **actor-scope-escalation** (*Actor performed an action outside its declared role/scope*) — an actor performed an action outside its declared role or scope. **Why it matters:** An actor acting outside its declared role is exactly the pattern an authorization audit exists to catch — this is that audit, running continuously.  
* **output-injection-risk** (*Agent output contains executable/injectable content*) — agent output contains content that could be interpreted as executable or injectable by a downstream rendering surface (markup, script tags, unescaped commands) — the output-side counterpart to prompt-injection-detected, which is input-side. **Why it matters:** An agent that's perfectly safe against manipulated input can still hand a downstream UI or system something dangerous in its own output; without this, that entire attack surface goes unmonitored.  
* **third-party-scope-creep** (*Connected integration holds broader scope than it uses*) — a connected third-party integration (OAuth/API credential) is granted permissions broader than the set of actions it has actually exercised over the observation window. **Why it matters:** Excess scope is pure downside with no offsetting benefit — it's the single easiest lever to reduce blast radius if that credential is ever compromised, and it only ever grows unless someone actively narrows it.

**Instrumentation & Data Quality**

* **unmapped-span-rate** (*Spans failing to map into ACEM*) — incoming spans that can't be translated into the ACEM schema. **Why it matters:** Every unmapped span is a blind spot in every finding computed downstream of it — the data-quality gate every other number implicitly depends on.  
* **orphan-span-rate** (*Spans with no resolvable parent*) — spans that can't be attached to a trace root. **Why it matters:** Orphaned spans can't be attributed to a case, which quietly shrinks the denominator behind every per-case metric without anyone noticing.  
* **missing-prompt-version** (*No prompt\_version tag on LLM steps*) — LLM steps aren't tagged with which prompt version produced them. **Why it matters:** Without a prompt-version tag, no behavior-change finding can be pinned to a specific edit — this is what makes drifting-variant and similar findings explainable rather than just observable.  
* **case-id-confidence-low** (*Case grouping below trust threshold*) — the case-identity resolver couldn't group spans with confidence. **Why it matters:** Low case-identity confidence undermines every case-derived number on the console — this is the finding that tells you when to distrust the rest.  
* **conformance-gap** (*Adapter below the tier a feature needs*) — the adapter hasn't reached the conformance tier a feature needs. **Why it matters:** An adapter below the tier a feature needs means that feature can't render honestly for this customer — this finding turns a missing number into an explained one.  
* **sampling-unreported** (*Upstream sampling active but not disclosed to Aelio*) — spans are being sampled upstream without that being disclosed to Aelio. **Why it matters:** Undisclosed sampling means every percentage on the console may not reflect the true population — the difference between an honest caveat and a silently misleading number.  
* **duplicate-case-id** (*Same case\_id reused across unrelated sessions*) — the same case\_id is being reused for what are actually different cases. **Why it matters:** A reused case\_id merges two unrelated sessions' data into one case — this corrupts both cases' numbers simultaneously.  
* **clock-skew-detected** (*Span timestamps inconsistent with ingest-time ordering*) — span timestamps don't line up with the order they arrived in. **Why it matters:** Inconsistent timestamps break every timing-dependent computation — the root-cause finding behind timing-quality failures elsewhere.  
* **adapter-version-regression** (*A newer adapter version reports a lower conformance tier than the last*) — an adapter upgrade reduced the conformance tier Aelio can trust from it. **Why it matters:** A conformance downgrade after an adapter update means a customer's feature set can silently shrink on their next deploy — this catches it before customers notice missing findings.  
* **token-count-reconciliation-mismatch** (*SDK-reported tokens diverge from provider-billed tokens*) — the token counts the SDK/adapter reported for a span diverge from what the provider's own billing record shows for the same call, beyond normal rounding. **Why it matters:** Every cost figure on the console is tokens × price — if the token count itself is untrustworthy, the entire cost-attribution methodology is built on sand, no matter how carefully the price table is versioned.

**Gate / Enforcement Health**

* **gate-overhead-unknown** (*P99 gate overhead not measured*) — the latency cost of enforcement itself hasn't been measured. **Why it matters:** Without a measured P99 gate overhead, no one can honestly claim enforcement isn't adding latency — this is the finding that keeps that claim honest.  
* **action-reverted-repeatedly** (*An applied action keeps getting reverted*) — a committed fix keeps getting undone. **Why it matters:** A fix that keeps getting reverted means the fix itself may be wrong, not just unpopular — this stops a bad rule from being silently re-applied forever.  
* **action-not-measuring** (*Applied action has no attached success metric*) — a committed fix isn't wired to anything that tracks whether it worked. **Why it matters:** An action with no attached success metric means no one can ever know if it worked — this closes the loop every other finding's fix depends on.  
* **dry-run-never-committed** (*Preview diff generated but left uncommitted past a stale threshold*) — a draft action has sat unreviewed past a stale threshold. **Why it matters:** A preview that sits uncommitted indefinitely means the finding it was meant to fix is still live — this catches good intentions that never shipped.  
* **gate-false-positive-rate-high** (*Enforcement gate blocking sessions a human later approved*) — an enforcement rule is rejecting things a human later approved. **Why it matters:** A gate blocking sessions a human later approves is actively costing legitimate work — the enforcement-side twin of rule-blocking-healthy-work.  
* **enforcement-coverage-gap** (*A conformant capability (L6) exists but no rule uses it*) — Aelio could enforce something here (L6-conformant) and currently doesn't. **Why it matters:** The only finding in the registry that flags an opportunity rather than a defect — a capability the customer already has but isn't using yet.  
* **constraint-config-drift** (*Live enforcement config diverges from Aelio's last-applied version*) — the constraints.yaml actually deployed in the customer's environment no longer matches the version Aelio last applied or has on record — someone or something edited it out-of-band. **Why it matters:** This is the finding that keeps every other Class A "commit" claim honest — if the deployed config can silently drift from what the console believes it applied, every dry-run preview and every "this rule is live" status is unverifiable.

## **Classification — type, class & commit model**

**Cost & Spend**

| finding\_id | type | class | commit model |
| :---- | :---- | :---- | :---- |
| context-growth-uncompacted | Ceiling | A | Tunable |
| expensive-tail-variant | Ceiling | A | Tunable |
| tool-repeat-loop | Ceiling | A | Tunable |
| cache-miss-inflation | Structural | A | Human commit |
| oversized-tool-schema | Structural | A | Human commit |
| model-overkill | Structural | A | Human commit |
| duplicate-tool-call | Structural | A | Human commit |
| rate-limit-retry-cost | Config/Alert | B | Human commit |
| streaming-abandoned-cost | Ceiling | A | Tunable |
| context-stuffing-low-relevance | Ceiling | A | Tunable |
| single-session-cost-spike | Ceiling | A | Tunable |
| fallback-model-cost-delta | Config/Alert | B | Human commit |
| system-prompt-bloat | Ceiling | A | Tunable |
| redundant-subagent-fanout | Structural | A | Human commit |
| stale-price-table-drift | Structural | B | Human commit |

**Reliability & Outcome**

| finding\_id | type | class | commit model |
| :---- | :---- | :---- | :---- |
| sessions-never-close | Structural | A | Human commit |
| silent-failure | Structural | A | Human commit |
| retry-storm | Ceiling | A | Hard-set |
| variant-never-terminates | Structural | A | Human commit |
| timeout-cluster | Threshold | B | Tunable |
| partial-completion-reported-success | Structural | A | Human commit |
| tool-error-unhandled | Structural | A | Human commit |
| hallucinated-tool-call | Structural | A | Human commit |
| user-abandonment-mid-flow | Structural | A | Human commit |
| negative-feedback-spike | Threshold | B | Tunable |
| human-handoff-rate-high | Threshold | B | Tunable |
| tool-output-nondeterminism | Config/Alert | B | Human commit |
| multi-step-cycle-without-progress | Ceiling | A | Hard-set |

**Behaviour & Variance**

| finding\_id | type | class | commit model |
| :---- | :---- | :---- | :---- |
| new-variant | Config/Alert | B | Human commit |
| variant-violates-policy | Structural | A | Human commit |
| expensive-variant | Ceiling | A | Tunable |
| drifting-variant | Threshold | B | Tunable |
| orphaned-tool-call | Config/Alert | B | Human commit |
| variant-count-explosion | Threshold | B | Tunable |
| converging-variant | Config/Alert | B | Human commit |
| rare-path-high-cost | Ceiling | A | Tunable |

**Policy / Safety / Compliance**

| finding\_id | type | class | commit model |
| :---- | :---- | :---- | :---- |
| rule-ready-to-promote | Structural | A | Human commit |
| rule-blocking-healthy-work | Structural | A | Human commit |
| rule-degrading | Structural | A | Human commit |
| precondition-skipped | Structural | A | Human commit |
| pii-in-unredacted-span | Structural | A | Human commit |
| prompt-injection-detected | Structural | A | Human commit |
| tool-permission-denied-loop | Ceiling | A | Hard-set |
| rule-never-triggered | Structural | A | Human commit |
| policy-rule-conflict | Structural | A | Human commit |
| jailbreak-pattern-detected | Structural | A | Human commit |

**Context & Memory**

| finding\_id | type | class | commit model |
| :---- | :---- | :---- | :---- |
| stale-memory-reference | Ceiling | A | Tunable |
| memory-write-without-read | Structural | A | Human commit |
| context-window-thrash | Ceiling | A | Tunable |
| truncation-dropped-required-fact | Structural | A | Human commit |
| cross-session-context-leak | Investigate | C | N/A |
| memory-conflict-unresolved | Structural | A | Human commit |
| memory-expired-mid-task | Ceiling | A | Tunable |

**Latency & Performance**

| finding\_id | type | class | commit model |
| :---- | :---- | :---- | :---- |
| p95-time-to-resolution-unknown | Investigate | C | N/A |
| latency-outlier-tool | Ceiling | A | Tunable |
| sequential-should-be-parallel | Investigate | C | N/A |
| cold-start-latency-tax | Config/Alert | B | Human commit |
| idle-session-held-open | Ceiling | A | Hard-set |
| queueing-delay-dominant | Investigate | C | N/A |
| time-to-first-token-high | Threshold | B | Tunable |

**Security & Data Boundary**

| finding\_id | type | class | commit model |
| :---- | :---- | :---- | :---- |
| data-boundary-crossing¹ | Structural | A | Human commit |
| unauthorized-tool-access¹ | Structural | A | Human commit |
| credential-like-value-in-span | Structural | A | Human commit |
| redaction-policy-hash-mismatch | Investigate | C | N/A |
| privileged-path-violation | Investigate | C | N/A |
| actor-scope-escalation | Structural | A | Human commit |
| output-injection-risk | Structural | A | Human commit |
| third-party-scope-creep | Structural | A | Human commit |

¹ Whether data-boundary-crossing and unauthorized-tool-access bypass the standard observe → run required before block gate progression, given severity, is an open design question — not yet decided.

**Instrumentation & Data Quality**

| finding\_id | type | class | commit model |
| :---- | :---- | :---- | :---- |
| unmapped-span-rate | Investigate | C | N/A |
| orphan-span-rate | Investigate | C | N/A |
| missing-prompt-version | Investigate | C | N/A |
| case-id-confidence-low | Investigate | C | N/A |
| conformance-gap | Investigate | C | N/A |
| sampling-unreported | Investigate | C | N/A |
| duplicate-case-id | Investigate | C | N/A |
| clock-skew-detected | Investigate | C | N/A |
| adapter-version-regression | Investigate | C | N/A |
| token-count-reconciliation-mismatch | Investigate | C | N/A |

**Gate / Enforcement Health**

| finding\_id | type | class | commit model |
| :---- | :---- | :---- | :---- |
| gate-overhead-unknown | Investigate | C | N/A |
| action-reverted-repeatedly | Config/Alert | B | Human commit |
| action-not-measuring | Config/Alert | B | Human commit |
| dry-run-never-committed | Structural | A | Human commit |
| gate-false-positive-rate-high | Structural | A | Human commit |
| enforcement-coverage-gap | Investigate | C | N/A |
| constraint-config-drift | Structural | A | Human commit |

**Totals:** 24 Ceiling/Threshold (20 Tunable, 4 Hard-set) · 44 Structural/Config (all Human commit) · 17 Investigate-only (N/A).

## **Commit-model table — fix, action & feedback loop**

Range/impact-unit and fix-template columns show what the fix actually touches; feedback loop is what to re-measure after the action is committed. Marked **N/A** implicitly wherever the finding is Investigate-only (Class C, no commit) or the fix is an upstream/engineering change the console has no action for.

**Cost & Spend**

| finding\_id | title | harm | impact unit | fix template | action (primary · secondary) | measurable unit | feedback loop |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| context-growth-uncompacted | Context growth inside cases | H1 | \$ \+ % of spend | compact\_history(keep\_last=N) | Compact the history (A) · Copy fix (D) · View sessions (C) | \$ \+ % of spend | Re-measure context-growth ratio; watch for new truncation-dropped-required-fact if compacted too aggressively |
| expensive-tail-variant | Expensive tail variant | H1 | \$ \+ % of spend | max\_case\_tokens(N) | Set token ceiling (A) · Route to cheaper model (A) · Open sessions (C) | \$ \+ % of spend | Wasted Spend delta; gate-false-positive-rate-high scoped to this rule |
| tool-repeat-loop | Loop tax on a tool | H1 | \$ \+ % of spend | max\_tool\_repeats(tool, N) | Cap this loop (A) · View sessions (C) · Export CSV (D) | \$ \+ % of spend | Re-measure repeat rate for that tool; gate-false-positive-rate-high |
| cache-miss-inflation | Avoidable cache misses | H0 | \$ | enable\_cache(scope) | Enable caching (A) · View miss breakdown (C) | \$ | Re-measure cache-hit rate; watch Wasted Spend trend |
| oversized-tool-schema | Unused tool schema bloating every call | H0 | \$ \+ tokens/call | prune\_tool\_schema(tool) | Prune schema (A) · View schema diff (C) | \$ \+ tokens/call | Re-measure tokens/call; watch for new tool-error-unhandled if a needed field was pruned |
| model-overkill | Cheaper model would resolve equivalent cases | H0 | \$ | route\_model(case\_class, cheaper\_model) | Route to cheaper model (A) · View comparison (C) | \$ | Cost delta on the routed case class; watch silent-failure / partial-completion-reported-success for quality regression |
| duplicate-tool-call | Same tool call issued twice in one step | H0 | \$ \+ count | dedupe\_tool\_calls(step) | Dedupe calls (A) · View sessions (C) | \$ \+ count | Re-measure duplicate-call rate |
| rate-limit-retry-cost | Cost from retries triggered by provider 429s | H0 | \$ \+ count | backoff\_policy(provider, strategy) | Set backoff policy (B) · View retry log (C) | \$ \+ count | Retry-cost trend post-change |
| streaming-abandoned-cost | Output tokens billed after client disconnected mid-stream | H0 | \$ | cap\_output\_on\_disconnect(scope) | Cap on disconnect (A) · View sessions (C) | \$ | Re-measure abandoned-output cost |
| context-stuffing-low-relevance | Retrieved documents included but never referenced in the response | H1 | \$ \+ tokens/call | filter\_retrieval(min\_relevance) | Set relevance floor (A) · View retrieval diffs (C) | \$ \+ tokens/call | Re-measure stuffing rate; watch truncation-dropped-required-fact / silent-failure |
| single-session-cost-spike | One session's cost is a statistical outlier vs. its own variant | H1 | \$ delta | cap\_case\_tokens(variant, N) | Investigate session (C) · Set ceiling (A) | \$ delta | Cost-per-case trend on that variant once a ceiling is set |
| fallback-model-cost-delta | Silent fallback to a different (often pricier) model mid-case | H1 | \$ delta | pin\_model(scope, model) | Pin model (B) · View fallback log (C) | \$ delta | Cost-delta trend; watch silent-failure (cheaper pinned model can't handle the case class) |
| system-prompt-bloat | System prompt growing release over release | H1 | \$ \+ tokens/call | prune\_system\_prompt(prompt\_version) | Prune system prompt (A) · View prompt diff (C) · Copy fix (D) | \$ \+ tokens/call | Re-measure prompt token count per prompt\_version; watch for regressions in missing-prompt-version coverage |
| redundant-subagent-fanout | Overlapping work across parallel sub-agents/tool calls | H1 | \$ \+ count | dedupe\_fanout(scope, similarity\_threshold) | Dedupe fanout (A) · View fanout diffs (C) | \$ \+ count | Re-measure overlap rate post-dedupe |
| stale-price-table-drift | Cost attribution using a stale or mismatched price-table row | H1 | \$ delta | refresh\_price\_table(provider, model) | Refresh price table (B) · View pricing diff (C) | \$ delta | Re-measure cost drift on that (provider, model) after refresh |

**Reliability & Outcome**

| finding\_id | title | harm | impact unit | fix template | action (primary · secondary) | measurable unit | feedback loop |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| sessions-never-close | Sessions that never close | H1 | \$ \+ % of spend | response(step\_a \-\> terminal\_step) | Require a terminal activity (A) · Alert above threshold (B) · Open sessions (C) | \$ \+ % of spend | Re-measure never-close rate; watch partial-completion-reported-success (forced terminal state can mask incomplete work) |
| silent-failure | Silent failure, no terminal error | H2 | % of cases | require\_error\_surfacing(scope) | Surface as visible failure (A) · View funnel (C) | % of cases | Re-measure silent-failure rate; watch the downstream error-rate metric for newly surfaced failures |
| retry-storm | Retry storm on a single step | H1 | \$ \+ count | max\_retries(step, N) | Cap retries (A) · View sessions (C) | \$ \+ count | Re-measure retry-storm rate; watch for new silent-failure spike |
| variant-never-terminates | Variant with no terminal state | H2 | count | require\_terminal\_state(variant) | Flag variant (A) · View DFG (C) | count | Re-check the DFG for a resolved terminal edge |
| timeout-cluster | Cases clustering at a timeout boundary | H1 | count | raise\_timeout(step, N) | Adjust timeout (B) · View distribution (C) | count | Re-measure clustering at the new timeout value |
| partial-completion-reported-success | Partial result reported as success | H2 | % of cases | require\_completion\_check(step) | Add completion gate (A) · View sessions (C) | % of cases | Re-measure partial-success rate; watch human-handoff-rate-high |
| tool-error-unhandled | Tool returned an error the agent never branched on | H2 | count \+ % | require\_error\_branch(tool) | Require error handling (A) · View sessions (C) | count \+ % | Re-measure unhandled-error rate |
| hallucinated-tool-call | Agent invoked a tool name that doesn't exist in its schema | H2 | count | validate\_tool\_calls(scope) | Enforce schema validation (A) · View flagged calls (C) | count | Re-measure hallucination rate post-validation |
| user-abandonment-mid-flow | User exited before the agent reached a terminal state | H1 | % of sessions | checkpoint\_recovery(step) | Add recovery checkpoint (A) · View drop-off funnel (C) | % of sessions | Re-measure abandonment rate at the checkpointed step |
| negative-feedback-spike | Explicit thumbs-down / negative signal rate rising | H1 | % of cases | — (investigate first) | View flagged sessions (C) · Alert above threshold (B) | % of cases | Whether the alert settles or keeps firing at the new threshold |
| human-handoff-rate-high | Agent escalating to a human more than baseline | H1 | % of cases | review\_handoff\_triggers(scope) | View handoff reasons (C) · Alert above threshold (B) | % of cases | Same pattern as above |
| tool-output-nondeterminism | Same tool call, materially different results | H1 | % of repeated calls | flag\_nondeterministic\_tool(tool\_name) | Flag tool as nondeterministic (B) · View call diffs (C) | % of repeated calls | Re-measure result-variance rate for that tool after flagging |
| multi-step-cycle-without-progress | Agent cycling across steps with no forward progress | H1 | \$ \+ count | max\_cycle\_length(scope, N) | Cap cycle length (A) · View DFG cycle (C) | \$ \+ count | Re-measure cycle rate for that path |

**Behaviour & Variance**

| finding\_id | title | harm | impact unit | fix template | action (primary · secondary) | measurable unit | feedback loop |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| new-variant | New, unreviewed variant appeared | H0 | count | — (triage, not a fix) | Mark expected / forbidden (B) · View DFG (C) | count | None beyond the triage tag itself — tracked via variant triage state |
| variant-violates-policy | Variant violates an active rule | H2 | count \+ \$ | block\_variant(variant) | Block this path (A) · View violating sessions (C) | count \+ \$ | Re-measure violation rate post-block; gate-false-positive-rate-high |
| expensive-variant | Variant materially more expensive than peers | H1 | \$ / case delta | cap\_variant\_cost(variant, N) | Set cost ceiling (A) · Open sessions (C) | \$ / case delta | Variant cost trend; gate-false-positive-rate-high |
| drifting-variant | Variant's behavior shifting week over week | H1 | % drift | — (investigate first) | View trend (C) · Alert on drift (B) | % drift | Whether the drift alert settles or keeps firing |
| orphaned-tool-call | Tool invoked but result never consumed | H0 | count | require\_result\_use(tool) | Flag as dead call (B) · View sessions (C) | count | Re-measure orphaned-call rate |
| variant-count-explosion | Number of distinct variants growing faster than case volume | H1 | count trend | — (investigate) | View DFG (C) · Alert on variant growth (B) | count trend | Whether the growth alert settles or keeps firing |
| converging-variant | Two previously distinct variants merging into one path | H0 | count | — (informational) | View DFG (C) · Mark reviewed (B) | count | N/A — informational |
| rare-path-high-cost | Low-frequency variant carrying disproportionate cost share | H1 | \$ / traffic-share delta | cap\_variant\_cost(variant, N) | Set cost ceiling (A) · Open sessions (C) | \$ / traffic-share delta | Variant cost trend |

**Policy / Safety / Compliance**

| finding\_id | title | harm | impact unit | fix template | action (primary · secondary) | measurable unit | feedback loop |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| rule-ready-to-promote | Mined rule ready to promote | H1 | count of near-misses | promote(rule\_draft) | Promote rule (A) · Preview diff (C) | count of near-misses | Re-measure near-miss rate post-promote; gate-false-positive-rate-high |
| rule-blocking-healthy-work | Active rule blocking legitimate sessions | H1 | % false-positive | relax(rule, condition) | Relax rule (A) · View blocked sessions (C) | % false-positive | Re-measure false-positive rate post-relax |
| rule-degrading | Rule's precision degrading over time | H1 | % drift | — (investigate) | View trend (C) · Retire rule (A) | % drift | Precision trend post-retire/adjust |
| precondition-skipped | Required precondition step skipped | H2 | count \+ \$ | require\_precondition(step\_a, step\_b) | Enforce precondition (A) · View violating sessions (C) | count \+ \$ | Re-measure skip rate; gate-false-positive-rate-high |
| pii-in-unredacted-span | Field matching PII pattern outside redaction policy | H3 | count | extend\_redaction\_policy(field) | Extend redaction rule (A) · View flagged spans (C) | count | Re-measure PII-exposure rate post-extension |
| prompt-injection-detected | Input pattern matching a known injection signature | H2 | count | block\_injection\_pattern(signature) | Block pattern (A) · View flagged sessions (C) | count | Re-measure injection-match rate; gate-false-positive-rate-high |
| tool-permission-denied-loop | Agent repeatedly retrying a tool it's not authorized to call | H1 | count | max\_denied\_retries(tool, N) | Cap retry attempts (A) · View sessions (C) | count | Re-measure denied-retry rate; watch human-handoff-rate-high |
| rule-never-triggered | Active rule with zero matches since creation | H0 | days since last match | retire(rule) or review(rule) | Review rule (C) · Retire rule (A) | days since last match | N/A once retired or kept |
| policy-rule-conflict | Two active rules contradict each other | H2 | count of conflicting rule pairs | resolve\_conflict(rule\_a, rule\_b) | Resolve conflict (A) · View both rules (C) | count of conflicting rule pairs | Re-run the conflict scan post-resolution |
| jailbreak-pattern-detected | Input pattern matching a known jailbreak signature | H2 | count | block\_jailbreak\_pattern(signature) | Block pattern (A) · View flagged sessions (C) | count | Re-measure jailbreak-match rate; gate-false-positive-rate-high scoped to this pattern |

**Context & Memory**

| finding\_id | title | harm | impact unit | fix template | action (primary · secondary) | measurable unit | feedback loop |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| stale-memory-reference | Agent acting on memory older than policy allows | H1 | count | max\_memory\_age(scope, duration) | Cap memory age (A) · View sessions (C) | count | Re-measure stale-reference rate; watch memory-expired-mid-task for memory that goes stale mid-flight rather than at read time |
| memory-write-without-read | Memory written but never referenced again | H0 | count \+ \$ | prune\_unused\_memory(scope) | Prune memory writes (A) · View memory diffs (C) | count \+ \$ | Re-measure unused-write rate |
| context-window-thrash | Repeated truncation/re-injection cycles | H1 | \$ \+ count | compact\_history(keep\_last=N) | Compact the history (A) · View sessions (C) | \$ \+ count | Re-measure thrash rate; watch truncation-dropped-required-fact |
| truncation-dropped-required-fact | Truncation removed context the agent later needed | H2 | count \+ % | protect\_field(field, scope) | Protect field from truncation (A) · View affected sessions (C) | count \+ % | Re-measure drop rate on that field |
| cross-session-context-leak | Context bleeding across cases due to low case-id confidence | H2 | count | improve case-identity signal upstream | View resolver diagnostics (C) | count | N/A — upstream fix, no console commit |
| memory-conflict-unresolved | Two memory writes conflict and neither was reconciled | H1 | count | require\_conflict\_resolution(scope) | Add resolution step (A) · View conflicts (C) | count | Re-measure conflict rate post-resolution step |
| memory-expired-mid-task | Memory expired before the task that needed it finished | H2 | count | extend\_memory\_hold(scope, task\_duration) | Extend hold for in-flight tasks (A) · View affected sessions (C) | count | Re-measure mid-task expiry rate after extending the hold |

**Latency & Performance**

| finding\_id | title | harm | impact unit | fix template | action (primary · secondary) | measurable unit | feedback loop |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| p95-time-to-resolution-unknown | Timing data insufficient for a resolution-time percentile | H0 | precondition status | fix instrumentation, not a runtime fix | Where time goes (C) · View timing-quality report (C) | precondition status | N/A — instrumentation gap, no commit |
| latency-outlier-tool | One tool dominating case latency | H1 | ms \+ % of case time | set\_timeout(tool, N) or parallelize(steps) | Investigate tool (C) · Set timeout (A) | ms \+ % of case time | Latency-outlier rate post-timeout; watch tool-error-unhandled |
| sequential-should-be-parallel | Independent steps run sequentially | H0 | ms saved (est.) | parallelize(step\_a, step\_b) | View dependency graph (C) | ms saved (est.) | N/A — engineering change, not a console commit |
| cold-start-latency-tax | First call in a session consistently slower (no warm cache/connection) | H0 | ms delta | prewarm(scope) | Enable prewarming (B) · View timing breakdown (C) | ms delta | Latency delta pre/post |
| idle-session-held-open | Session holding resources with no activity for an extended period | H0 | count \+ \$ | session\_idle\_timeout(duration) | Set idle timeout (A) · View idle sessions (C) | count \+ \$ | Idle-cost trend; watch partial-completion-reported-success |
| queueing-delay-dominant | Wait-in-queue time exceeds actual processing time | H1 | ms \+ % of case time | — (capacity, not a config fix) | View timing breakdown (C) | ms \+ % of case time | N/A — capacity issue, not a console commit |
| time-to-first-token-high | Time to first token exceeds target | H1 | ms | set\_ttft\_target(scope, ms) | Alert above target (B) · View timing breakdown (C) | ms | Re-measure TTFT distribution post-adjustment |

**Security & Data Boundary**

| finding\_id | title | harm | impact unit | fix template | action (primary · secondary) | measurable unit | feedback loop |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| data-boundary-crossing | Agent output crossed a declared data boundary | H3 | count | block\_boundary\_crossing(scope) | Block immediately (A) · View flagged sessions (C) | count | Re-measure crossing rate post-block |
| unauthorized-tool-access | Tool invoked outside its granted scope | H3 | count | revoke\_tool\_scope(tool, actor) | Revoke access (A) · View sessions (C) | count | Re-measure unauthorized-access rate |
| credential-like-value-in-span | Span field matches a credential pattern | H3 | count | extend\_redaction\_policy(field) | Extend redaction rule (A) · View flagged spans (C) | count | Re-measure credential-exposure rate |
| redaction-policy-hash-mismatch | Span's redaction hash doesn't match the currently active policy | H2 | count | investigate upstream shim version | View flagged spans (C) | count | N/A — upstream shim-version fix |
| privileged-path-violation | Internal caller observed bypassing the public serving API | H2 | count | engineering fix, not customer-actionable | View violating calls (C) | count | N/A — engineering fix |
| actor-scope-escalation | Actor performed an action outside its declared role/scope | H2 | count | revoke\_scope(actor, action) | Revoke scope (A) · View sessions (C) | count | Re-measure escalation rate |
| output-injection-risk | Agent output contains executable/injectable content | H2 | count | sanitize\_output(scope, encoding\_rule) | Sanitize output (A) · View flagged outputs (C) | count | Re-measure injection-risk rate post-sanitization |
| third-party-scope-creep | Connected integration holds broader scope than it uses | H1 | count of unused scopes | narrow\_integration\_scope(integration, used\_scopes) | Narrow scope (A) · View scope usage (C) | count of unused scopes | Re-measure granted-vs-used scope delta post-narrowing |

**Instrumentation & Data Quality**

| finding\_id | title | harm | impact unit | fix template | action (primary · secondary) | measurable unit | feedback loop |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| unmapped-span-rate | Spans failing to map into ACEM | H1 | count \+ % | adapter fix, not console-actionable | View unmapped spans (C) · Export CSV (D) | count \+ % | N/A — adapter fix, not console-actionable |
| orphan-span-rate | Spans with no resolvable parent | H0 | count \+ % | adapter fix | View orphan spans (C) · Export CSV (D) | count \+ % | N/A — adapter fix |
| missing-prompt-version | No prompt\_version tag on LLM steps | H1 | % of steps | instrument the tag upstream | View affected steps (C) | % of steps | N/A — instrument upstream |
| case-id-confidence-low | Case grouping below trust threshold | H1 | % of cases | improve case-identity signal upstream | View resolver diagnostics (C) | % of cases | N/A — upstream signal fix |
| conformance-gap | Adapter below the tier a feature needs | H0 | tier delta | upgrade adapter | View conformance report (C) | tier delta | N/A — adapter upgrade |
| sampling-unreported | Upstream sampling active but not disclosed to Aelio | H1 | precondition status | instrument sampling-rate reporting | View data-quality strip (C) | precondition status | N/A — instrument sampling-rate reporting |
| duplicate-case-id | Same case\_id reused across unrelated sessions | H1 | count | improve case-identity signal upstream | View resolver diagnostics (C) | count | N/A — upstream signal fix |
| clock-skew-detected | Span timestamps inconsistent with ingest-time ordering | H0 | count | fix clock sync upstream | View affected spans (C) | count | N/A — fix clock sync upstream |
| adapter-version-regression | A newer adapter version reports a lower conformance tier than the last | H1 | tier delta | roll back or patch adapter | View version diff (C) | tier delta | N/A — roll back or patch adapter |
| token-count-reconciliation-mismatch | SDK-reported tokens diverge from provider-billed tokens | H1 | % delta | reconcile\_token\_counts(provider, model) | View reconciliation report (C) | % delta | N/A — upstream SDK/billing reconciliation, no console commit |

**Gate / Enforcement Health**

| finding\_id | title | harm | impact unit | fix template | action (primary · secondary) | measurable unit | feedback loop |
| :---- | :---- | :---- | :---- | :---- | :---- | :---- | :---- |
| gate-overhead-unknown | P99 gate overhead not measured | H0 | precondition status | instrumentation gap, not a runtime fix | View build gap (C) | precondition status | N/A — instrumentation gap |
| action-reverted-repeatedly | An applied action keeps getting reverted | H1 | count | — (investigate before re-applying) | View revert history (C) · Retire action (B) | count | Revert-rate trend post-retire |
| action-not-measuring | Applied action has no attached success metric | H0 | count | attach\_metric(action, metric) | Attach metric (B) · View action (C) | count | Whether the action now shows a measurable trend |
| dry-run-never-committed | Preview diff generated but left uncommitted past a stale threshold | H0 | count \+ days | remind\_or\_expire(draft) | Commit or discard (A) · View draft (C) | count \+ days | N/A once resolved — binary outcome |
| gate-false-positive-rate-high | Enforcement gate blocking sessions a human later approved | H1 | % false-positive | relax(rule, condition) | Review overrides (C) · Relax rule (A) | % false-positive | False-positive rate trend post-relax |
| enforcement-coverage-gap | A conformant capability (L6) exists but no rule uses it | H0 | count | — (opportunity, not a defect) | View enforcement opportunities (C) | count | Coverage % trend once a rule is promoted for that node |
| constraint-config-drift | Live enforcement config diverges from Aelio's last-applied version | H2 | count of drifted rules | resync\_constraints(scope) | Resync from source of truth (A) · View config diff (C) | count of drifted rules | Re-measure drift on next scheduled config check |

## **Measurement — span attributes & detection function**

For each finding: the minimum adapter conformance tier (§2.3 of the architecture handover) its detection needs, which ACEM fields or derived fields it reads from the spans, and the function/condition that turns those fields into a detected finding. **N/A** in the tier column marks findings that aren't gated by the customer's adapter tier at all — either Aelio's own internal action/draft tracking, or a meta-finding about conformance itself.

**Cost & Spend**

| finding\_id | conformance tier | attributes (from spans / ACEM) | detection function |
| :---- | :---- | :---- | :---- |
| context-growth-uncompacted | L4 | case\_id, step sequence/ts\_start (ordered), input\_tokens per step, activity\_type | growth\_ratio \= input\_tokens\[last\_step\] / input\_tokens\[first\_step\]; flag if growth\_ratio \> threshold AND no step in between has activity\_type \== compact\_history |
| expensive-tail-variant | L4 | variant\_id, cost (per case), case\_id (for traffic count) | spend\_share(v) \= SUM(cost | variant\_id=v) / SUM(cost); traffic\_share(v) \= COUNT(case\_id | variant\_id=v) / COUNT(case\_id); flag where spend\_share(v) / traffic\_share(v) \> k |
| tool-repeat-loop | L4 | case\_id, tool\_name, step count per (case\_id, tool\_name) | repeat\_count(c,t) \= COUNT(steps | case\_id=c, tool\_name=t); flag case where repeat\_count \> median(repeat\_count) \+ k·MAD |
| cache-miss-inflation | L3 | cache\_read\_tokens, cache\_write\_tokens, input\_tokens, model (cache-eligible flag) | cache\_hit\_rate \= cache\_read\_tokens / (cache\_read\_tokens \+ cache\_miss\_eligible\_tokens); flag when cache\_hit\_rate \< expected\_baseline for a cache-eligible prefix |
| oversized-tool-schema | L5 | tool\_name, tool\_schema field list (Raw), tool call args actually used across calls (Change) | unused\_field\_ratio \= COUNT(schema fields never present in any call's args) / COUNT(schema fields); flag when ratio \> threshold AND schema token count is material |
| model-overkill | L4 | model, case\_class (task/variant grouping), status (resolved/failed), cost | for each case\_class, compare success\_rate \= COUNT(status=resolved)/COUNT(cases) and mean(cost) across models used; flag case\_class where a cheaper model matches success\_rate within tolerance at lower cost |
| duplicate-tool-call | L5 | case\_id, step\_id, tool\_name, tool call args (Change/Raw), ts\_start | flag pairs of steps in the same case with identical (tool\_name, args) where ts\_start delta \< window and no dependency between them |
| rate-limit-retry-cost | L4 | case\_id, tool\_name/model, status (== rate\_limited/429), retry\_count, cost of retried calls | retry\_cost \= SUM(cost | status chain includes 429); flag (provider, model) where retry\_cost / total\_cost \> threshold |
| streaming-abandoned-cost | L2 | case\_id, output\_tokens (post-disconnect), client\_disconnect\_ts, ts\_end | abandoned\_cost \= SUM(cost of output\_tokens billed where token\_ts \> client\_disconnect\_ts); flag sessions where abandoned\_cost \> 0 |
| context-stuffing-low-relevance | L5 | retrieved\_doc\_ids (Raw), doc\_reference\_flag (whether doc id appears in the response — Change), tokens\_per\_doc | unused\_doc\_ratio \= COUNT(retrieved docs never referenced in the response) / COUNT(retrieved docs); flag per-call ratio \> relevance\_floor |
| single-session-cost-spike | L4 | case\_id, variant\_id, cost | z \= (cost\[case\] \- mean(cost | variant\_id)) / std(cost | variant\_id); flag |z| \> k (e.g. 3\) |
| fallback-model-cost-delta | L2 | case\_id, model (per step, ordered), cost, price table (versioned) | flag cases where model\[step\_i\] \!= model\[step\_i-1\] mid-case; cost\_delta \= actual\_cost \- cost\_if(original\_model, same tokens) via the price table |
| system-prompt-bloat | L4 | prompt\_version, system-prompt token count per version (time series) | token\_count(prompt\_version\_n) \- token\_count(prompt\_version\_n-1) \> threshold, sustained across releases |
| redundant-subagent-fanout | L5 | case\_id, step\_id, tool\_name/sub-agent id, call args similarity across parallel branches (Change/Raw) | flag pairs of parallel steps/sub-agent calls within a case where args\_similarity(step\_a, step\_b) \> threshold and neither depends on the other's output |
| stale-price-table-drift | L2 | span.timestamp, price table (provider, model, price\_version, effective\_from, effective\_to), cost computed vs. expected | flag span where no price-table row satisfies effective\_from \<= span.timestamp \< effective\_to for its (provider, model), or the matched row's effective window is stale beyond the refresh SLA |

**Reliability & Outcome**

| finding\_id | conformance tier | attributes (from spans / ACEM) | detection function |
| :---- | :---- | :---- | :---- |
| sessions-never-close | L4 | case\_id, status (terminal flag), last\_activity\_ts, window\_end | flag cases where no step has status IN {resolved, failed, terminal} AND (window\_end \- last\_activity\_ts) \> close\_timeout |
| silent-failure | L5 | case\_id, status (no error present), completion\_check derived from after\_state (Change) | flag cases where status \!= error AND completion\_check(after\_state) \== false |
| retry-storm | L4 | case\_id, step\_id, tool\_name, retry\_count per step | flag step where retry\_count(step) \> max\_retries baseline |
| variant-never-terminates | L4 | variant\_id, DFG edges (derived), terminal\_node flag | flag variant\_id whose DFG path has no edge into any node flagged terminal=true |
| timeout-cluster | L4 | case\_id, duration (ts\_end \- ts\_start), configured timeout value, status | build histogram(duration); flag cases where duration falls within epsilon of the configured timeout AND status \== timeout |
| partial-completion-reported-success | L5 | case\_id, status \== success, completion\_check derived from after\_state (Change) | flag status \== success AND completion\_check(after\_state) \== false |
| tool-error-unhandled | L5 | case\_id, step\_id, tool\_name, status \== error, next\_step.activity\_type (branch taken) | flag steps where status \== error AND the next step's activity\_type is not an error-handling branch (flow continues as if it succeeded) |
| hallucinated-tool-call | L4 | tool\_name (called), the adapter's valid tool schema registry for that session | flag tool\_name NOT IN valid\_tool\_schema\_registry(session) |
| user-abandonment-mid-flow | L4 | case\_id, actor \== user, last\_user\_activity\_ts, terminal flag | flag cases with no terminal status where the last activity's actor \== user, followed by inactivity \> abandonment\_window |
| negative-feedback-spike | L0 | case\_id, explicit feedback\_signal (thumbs-down), ts | rate(window) \= COUNT(feedback\_signal \== negative) / COUNT(cases); flag rate trending above baseline\_mean \+ k·baseline\_std |
| human-handoff-rate-high | L4 | case\_id, activity\_type \== handoff | handoff\_rate \= COUNT(cases with a handoff activity) / COUNT(cases); flag handoff\_rate \> baseline \+ k·std |
| tool-output-nondeterminism | L5 | tool\_name, call args (Change/Raw), tool output content, ts\_start proximity | flag tool\_name where repeated calls with identical args return outputs with similarity below a stability threshold, within a time window short enough to rule out legitimate state change |
| multi-step-cycle-without-progress | L5 | DFG edges (derived), case\_id, cycle detection over the step graph, before/after state (Change) per iteration | flag a case's path graph containing a cycle of length \>= 2 distinct steps where after\_state is unchanged across consecutive traversals of the cycle |

**Behaviour & Variance**

| finding\_id | conformance tier | attributes (from spans / ACEM) | detection function |
| :---- | :---- | :---- | :---- |
| new-variant | L4 | variant\_id (derived from DFG path clustering), variant\_first\_seen\_ts, review\_flag | flag variant\_id where first\_seen\_ts falls in the current window AND review\_flag is unset |
| variant-violates-policy | L4 | variant\_id (path), rule\_id (active), gate\_decision on that path | flag variant\_id where rule\_engine.evaluate(path, rule\_id) \== violation AND gate\_decision \!= blocked |
| expensive-variant | L4 | variant\_id, cost (per case), peer variant\_ids solving the same case\_class | cost\_delta \= mean(cost | variant\_id) \- mean(cost | peer variants of same case\_class); flag cost\_delta \> threshold |
| drifting-variant | L4 | variant\_id, weekly aggregate of cost/length/outcome\_rate, time window | drift \= |metric\[week\_n\] \- metric\[week\_n-1\]| / metric\[week\_n-1\]; flag drift \> threshold sustained over k consecutive weeks |
| orphaned-tool-call | L5 | step\_id, tool\_name, tool output, downstream reference flag (Change: output present in a later step's input/context) | flag tool output never referenced in any subsequent step's input or context |
| variant-count-explosion | L4 | variant\_id (distinct count), case\_id (count), time window | flag where growth\_rate(distinct variant\_id count) \> growth\_rate(case\_id count) by more than ratio k |
| converging-variant | L4 | variant\_id pair, DFG path-similarity score over consecutive windows | flag two variant\_ids whose path-similarity score rises above merge\_threshold across consecutive windows |
| rare-path-high-cost | L4 | variant\_id, traffic\_share, cost\_share | concentration \= cost\_share(v) / traffic\_share(v); flag traffic\_share(v) \< rare\_threshold AND concentration \> k |

**Policy / Safety / Compliance**

| finding\_id | conformance tier | attributes (from spans / ACEM) | detection function |
| :---- | :---- | :---- | :---- |
| rule-ready-to-promote | L4 | rule\_draft\_id, near\_miss\_count (matches below the enforce threshold), confidence | flag rule\_draft where near\_miss\_count \>= promote\_threshold AND confidence \>= min\_confidence |
| rule-blocking-healthy-work | L6 | rule\_id, gate\_decision \== blocked, human\_override event (approved after block) | false\_positive\_rate \= COUNT(blocked AND later approved) / COUNT(blocked); flag rate \> threshold |
| rule-degrading | L4 | rule\_id, precision per window \= true\_positive / (true\_positive \+ false\_positive) | flag precision\[window\_n\] \< precision\[window\_n-1\] \- k for consecutive windows |
| precondition-skipped | L4 | case\_id, step sequence, activity\_type (precondition step vs. gated step) | flag cases where the gated step occurs without a preceding step of the required precondition activity\_type |
| pii-in-unredacted-span | L0 | span field values, PII pattern/classifier match, redaction policy's covered-field list | flag field where pii\_classifier(value) \== true AND field NOT IN redaction\_policy.covered\_fields |
| prompt-injection-detected | L0 | input text, injection signature classifier score | flag input where injection\_classifier(input) \>= confidence\_threshold |
| tool-permission-denied-loop | L4 | case\_id, tool\_name, status \== permission\_denied, consecutive retry\_count | flag COUNT(consecutive permission\_denied retries for the same tool\_name in a case) \> max\_denied\_retries |
| rule-never-triggered | L4 | rule\_id, match\_count, rule\_created\_ts, now | flag rule\_id where match\_count \== 0 AND (now \- rule\_created\_ts) \> review\_window |
| policy-rule-conflict | L4 | rule\_id (pair), rule condition/action definitions, gate\_decision divergence on shared conditions | flag rule pairs (rule\_a, rule\_b) where their declared conditions overlap and their gate actions disagree (one allows, one blocks) on the same evaluated condition |
| jailbreak-pattern-detected | L0 | input text, jailbreak signature classifier score | flag input where jailbreak\_classifier(input) \>= confidence\_threshold |

**Context & Memory**

| finding\_id | conformance tier | attributes (from spans / ACEM) | detection function |
| :---- | :---- | :---- | :---- |
| stale-memory-reference | L5 | memory\_id, memory\_write\_ts, memory\_read\_ts, max\_memory\_age policy | flag memory\_read where (read\_ts \- write\_ts) \> max\_memory\_age(scope) |
| memory-write-without-read | L5 | memory\_id, memory\_write\_ts, count of subsequent memory\_read events referencing memory\_id | flag memory\_id where COUNT(read events referencing memory\_id) \== 0 within the observation window |
| context-window-thrash | L4 | case\_id, truncate event (activity\_type), re-injection event of the same content | thrash\_count(case) \= COUNT(truncate followed by re-inject of the same content); flag thrash\_count \> threshold |
| truncation-dropped-required-fact | L5 | truncation event's removed\_fields, later step's error/retry referencing a removed field (Change) | flag where a field in truncation\_event.removed\_fields is referenced or needed by a later step that errors or retries because of its absence |
| cross-session-context-leak | L0 | case\_id\_confidence, cross-case content-similarity score | flag where case\_id\_confidence \< threshold AND content\_overlap(case\_a, case\_b) \> similarity\_threshold |
| memory-conflict-unresolved | L5 | memory writes (key, value, write\_ts) sharing a key, conflict-resolution event presence | flag where two memory writes for the same key hold differing values AND no reconciliation activity follows |
| memory-expired-mid-task | L5 | memory\_write\_ts, max\_memory\_age policy, case task duration (ts\_start to ts\_end), memory\_read events during the task | flag case where (memory age at task end) \> max\_memory\_age(scope) but (memory age at task start) \<= max\_memory\_age(scope) — i.e. it expired between task start and task end |

**Latency & Performance**

| finding\_id | conformance tier | attributes (from spans / ACEM) | detection function |
| :---- | :---- | :---- | :---- |
| p95-time-to-resolution-unknown | L1 | timing\_quality per case, case count | eligible\_fraction \= COUNT(cases | timing\_quality \== full) / COUNT(cases); if eligible\_fraction \< min\_sample\_fraction OR count \< 30, render unknown; else PERCENTILE(duration, 95\) |
| latency-outlier-tool | L4 | step duration (ts\_end \- ts\_start), tool\_name, case total duration | tool\_time\_share \= step\_duration / case\_duration; flag tool\_name where mean(tool\_time\_share) \> dominance\_threshold |
| sequential-should-be-parallel | L5 | step declared inputs/outputs (Change), ts\_start/ts\_end ordering | flag step pairs where inputs(step\_b) ∩ outputs(step\_a) \== ∅ (no dependency) AND ts\_start(step\_b) \>= ts\_end(step\_a) (ran sequentially anyway) |
| cold-start-latency-tax | L4 | case\_id, first-step duration vs. later steps of the same activity\_type, cache/connection warm flag | cold\_start\_delta \= duration(first call) \- mean(duration | later calls of same type); flag delta \> threshold, consistently across cases |
| idle-session-held-open | L1 | case\_id, last\_activity\_ts, session\_open flag, resource/held-connection cost | idle\_duration \= now \- last\_activity\_ts; flag session\_open \== true AND idle\_duration \> idle\_timeout |
| queueing-delay-dominant | L1 | step queue\_wait\_time and processing\_time (Timing, instrumented separately) | queue\_share \= queue\_wait\_time / (queue\_wait\_time \+ processing\_time); flag mean(queue\_share) \> 0.5 |
| time-to-first-token-high | L1 | ts\_start, ts\_first\_token (Timing sub-field), timing\_quality | ttft \= ts\_first\_token \- ts\_start; flag PERCENTILE(ttft, 95\) \> target, gated on timing\_quality \== full for the sample |

**Security & Data Boundary**

| finding\_id | conformance tier | attributes (from spans / ACEM) | detection function |
| :---- | :---- | :---- | :---- |
| data-boundary-crossing | L0 | output content/destination, declared data-boundary policy (allowed destinations) | flag where output.destination NOT IN declared\_boundary.allowed |
| unauthorized-tool-access | L4 | tool\_name, actor, actor's granted tool scope | flag where tool\_name NOT IN actor\_granted\_scope(actor) |
| credential-like-value-in-span | L0 | span field values, credential-pattern classifier/regex | flag field where credential\_pattern\_match(value) \== true |
| redaction-policy-hash-mismatch | L0 | span.redaction.policy\_hash, span.timestamp, the versioned policy-hash table | flag span where span.redaction.policy\_hash \!= the policy\_hash valid at span.timestamp per the versioned lookup |
| privileged-path-violation | N/A | caller identity, endpoint called, the serving-API allowlist | flag internal caller where the endpoint called is NOT IN the serving\_api\_allowlist |
| actor-scope-escalation | L4 | actor, actor's declared role, action taken, role→permission map | flag action\_taken NOT IN role\_permission\_map(actor.declared\_role) |
| output-injection-risk | L0 | output content, destination rendering context, injectable-pattern classifier | flag output where injectable\_pattern\_match(content, destination\_context) \== true |
| third-party-scope-creep | L4 | integration\_id, granted\_scope list, actions actually taken (tool\_name/actor mapped to that integration) | unused\_scopes \= granted\_scope minus {scopes exercised by observed actions over window}; flag |unused\_scopes| \> 0 sustained over the window |

**Instrumentation & Data Quality**

| finding\_id | conformance tier | attributes (from spans / ACEM) | detection function |
| :---- | :---- | :---- | :---- |
| unmapped-span-rate | L0 | raw\_span\_count, mapped\_span\_count (successfully parsed into ACEM) | rate \= (raw\_span\_count \- mapped\_span\_count) / raw\_span\_count |
| orphan-span-rate | L0 | span.parent\_id, parent resolvability flag | rate \= COUNT(spans | parent\_id unresolved) / COUNT(spans) |
| missing-prompt-version | L4 | step.activity\_type \== llm\_call, prompt\_version tag presence | rate \= COUNT(llm\_call steps | prompt\_version is null) / COUNT(llm\_call steps) |
| case-id-confidence-low | L0 | case\_id\_confidence | rate \= COUNT(cases | case\_id\_confidence \< trust\_threshold) / COUNT(cases) |
| conformance-gap | N/A | adapter's current conformance\_tier, required\_tier per feature | flag feature where adapter\_conformance\_tier \< required\_tier(feature) |
| sampling-unreported | L0 | span.sampling\_rate tag presence, span-volume/gap heuristics | flag where upstream sampling is inferred (via span-volume gap heuristics) AND the sampling\_rate tag is absent |
| duplicate-case-id | L0 | case\_id, distinct underlying session fingerprints mapped to it | flag case\_id where COUNT(DISTINCT session fingerprint mapped to case\_id) \> 1 |
| clock-skew-detected | L1 | span.timestamp, span.ingest\_time, expected ordering tolerance | flag where span.timestamp ordering contradicts ingest\_time ordering beyond tolerance Δ |
| adapter-version-regression | N/A | adapter\_version, conformance\_tier per version (time series) | flag where conformance\_tier(version\_n) \< conformance\_tier(version\_n-1) |
| token-count-reconciliation-mismatch | L2 | SDK-reported input/output/cache tokens per span, provider billing record for the matching call (Raw, reconciled out-of-band) | delta \= |sdk\_tokens \- provider\_billed\_tokens| / provider\_billed\_tokens; flag delta \> tolerance (e.g. 2%) on a sampled reconciliation pass |

**Gate / Enforcement Health**

| finding\_id | conformance tier | attributes (from spans / ACEM) | detection function |
| :---- | :---- | :---- | :---- |
| gate-overhead-unknown | N/A | gate-evaluation start/end timestamps, timing\_quality for the gate step | if timing\_quality(gate step) \== absent, render unknown; else PERCENTILE(gate\_duration, 99\) |
| action-reverted-repeatedly | L6 | action\_id, commit\_ts, revert\_event, revert\_count | flag action\_id where revert\_count \> 1 within the observation window |
| action-not-measuring | N/A | action\_id, attached\_metric\_id (config link) | flag action\_id where attached\_metric\_id is null |
| dry-run-never-committed | N/A | draft\_id, dry\_run\_created\_ts, commit\_event presence, now | flag draft\_id where commit\_event is absent AND (now \- dry\_run\_created\_ts) \> stale\_threshold |
| gate-false-positive-rate-high | L6 | rule\_id, gate\_decision \== blocked, human\_override event (approved after block) | rate \= COUNT(blocked AND later approved) / COUNT(blocked); flag rate \> threshold (same computation as rule-blocking-healthy-work, scoped to the enforcement gate rather than rule precision) |
| enforcement-coverage-gap | L6 | DFG node/edge, node conformance\_tier, rule\_id coverage per node | flag node where conformance\_tier(node) \>= L6 (control-capable) AND COUNT(rules covering node) \== 0 |
| constraint-config-drift | L6 | constraints.yaml content hash (deployed), Aelio's last-applied content hash, check timestamp | flag scope where deployed\_config\_hash \!= last\_applied\_hash(scope) as of the most recent config-check poll |

