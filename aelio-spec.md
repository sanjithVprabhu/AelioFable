# Aelio — Product Specification

**Version 1.0 · 1 September 2026**

This is the single canonical document. If something isn't in here, it isn't being built. If a future idea doesn't fit one of the milestones below, it goes in a backlog file and is not touched.

---

## 1. What Aelio is

Aelio reads the execution traces an AI agent already produces, shows the operator the distinct behavioural paths the agent actually takes, tells them what each path costs, and lets them turn any unwanted path into a rule that is enforced at runtime.

**One loop, four moves:** observe → group → decide → enforce.

- **Observe.** Ingest OpenTelemetry traces from any agent framework. No SDK, no code change.
- **Group.** Convert nested spans into a flat event log and collapse thousands of runs into a few dozen behavioural variants.
- **Decide.** Show the operator the variants, ranked by frequency and by attributed token spend, with real sessions to inspect.
- **Enforce.** Marking a variant as unwanted writes a versioned constraint. A runtime gate applies it at tool dispatch.

Mining is free and open source. Enforcement is the paid product.

---

## 2. Why this, and what the evidence is

An agent decides its next action one step at a time. No plan exists in advance, so the sequence of steps is improvised and then discarded. Every downstream problem follows from that: spend can't be predicted, a skipped step leaves no evidence it was expected, crashes have nothing to resume into, and observability becomes reconstruction from footprints.

Process mining is the mature, boring answer: recover the process from the evidence it left behind.

**Supporting evidence:**

- SAP Signavio / Umeå, *Agent Behavior Mining* (arXiv 2606.20669, June 2026). Built a four-agent order-to-cash system, produced 371 traces with induced failures, ran discovery, conformance, performance and variant analysis, and evaluated with 18 practitioners. **78% ranked process variants the most valuable insight**, above agent performance (50%) and compliance (44%). 83% reported moderate-to-extreme transparency improvement. Repo: `github.com/A-rebmann/ABM`.
- The same paper names the gap directly: AgentOps platforms surface individual traces rather than structured event data, so discovery, conformance and variant analysis can't be run on them.
- The paper lists closed-loop enforcement as **unfinished future work**. That is the paid half of this product, and nobody has shipped it.
- Own lead research (313 leads, Aug 2026): cost was the top pain category at 135 hits, including an explicit request noting there is no mechanism anywhere that stops runaway consumption.

**Known caveat:** the practitioner study measured perceived usefulness under lab conditions, not proven governance outcomes. It de-risks the idea; it does not prove it.

---

## 3. Scope

**In scope: bounded process agents.** Customer support, claims, KYC and onboarding, order-to-cash, booking and scheduling, back-office automation. These have a real underlying process a human could draw, so variants are meaningful.

**Out of scope: coding agents and open-ended research agents.** There is no stable process to mine; output would be spaghetti. State this in positioning before a prospect discovers it.

---

## 4. Competitive position

| Who | What they have | Why the lane stays open |
|---|---|---|
| Celonis (Agent Mining, Microsoft Agent 365 preview) | Full process intelligence platform | Mines agents inside their own orchestration; enterprise sales motion |
| SAP Signavio (agent mining, GA) | Same capability, native | Only reaches SAP customers |
| ServiceNow | Natively mines AI agent execution logs | Only reaches ServiceNow customers |
| Salesforce / Apromore | Acquired miner, folded into Agentforce | Platform-attached |
| Langfuse, LangSmith, Phoenix, Laminar | Trace storage, per-trace cost, some clustering | No event-log semantics, so no variants, no conformance, no enforcement |

**The position:** developer-side, OpenTelemetry-native, framework-agnostic, and the only one that closes the loop from mined deviation to runtime block. Additive to the observability vendors, not competitive with them — bring your own traces.

---

## 5. Architecture

### 5.1 Ingestion
Three inputs, all optional: a directory of OTLP files, a live OTLP endpoint, or a read connector to an existing Langfuse or Phoenix store. Nothing is required inside the customer's agent.

### 5.2 Span-to-event-log converter
The least glamorous and most defensible component. Turns nested, framework-specific span trees into flat ordered event logs using **XES** with **OpenTelemetry GenAI semantic conventions**, following the ABM event model: `prompt`, `agent_start`, `call_llm`, `execute_tool`, `transfer_to_agent`, `agent_finish`.

Do not invent an event model. Standard XES keeps the output usable by any off-the-shelf mining tool.

Two decisions live here:

- **Case identity.** One case = one session. Known limitation: a mid-session topic change pollutes the case. Accept in v1 and document it.
- **Activity abstraction.** Tool name, optionally plus one low-cardinality argument where the argument marks a real branch (`refund(type=full)` vs `refund(type=partial)`). This choice determines whether everything downstream works. It is what M1 tests.

**Privacy:** tool names, arguments and results only. No prompt or message text is ingested. Simpler, cheaper, and a far easier procurement conversation.

### 5.3 Mining
Use **PM4Py**. Do not implement miners.

- Directly-follows graph with edge counts
- Variant table: distinct paths, counts, sorted
- Conformance replay against a reference model: skips, insertions, reorderings

### 5.4 Cost analytics
The headline of the free tier, not a column in it. Per-trace cost is already solved by the observability vendors. **Per-variant cost is not, because they have no variant abstraction.**

Target sentence: *variant 12 is 3% of your traffic and 22% of your bill.*

Per variant: case count, traffic share, **median** tokens per case (not mean — the tail otherwise swamps every row), p95, cost per case, total attributed spend.
Breakdowns: per agent and subagent, per tool, and input / output / cached tokens.

**Data quality is a first-class feature.** Token accounting is broken at the source: dropped usage fields, double-counted embedding spans, unmapped providers billing at zero. Therefore:

- Tokens are the primary unit. Dollars are derived.
- The price map is versioned, visible and customer-editable.
- Missing cached-token fields show `unknown`, never `0`.
- A data-quality panel reports what fraction of spans had complete usage data.

Being the tool that reports lossy telemetry beats being the tool that quietly guesses.

### 5.5 Findings
Ship a ranked list of findings with numbers attached and a real session to click into — not a dashboard.

1. **Expensive tail variants.** Rare shapes carrying disproportionate spend.
2. **Loop tax.** Repeated activity within a case, counted and priced.
3. **Context growth.** Tokens per step climbing within a case — history resent uncompacted. Invisible per-trace, obvious in aggregate.
4. **Cache destruction.** Low cached-token ratio where the prefix should have been stable.
5. **Model mismatch.** Expensive model on a trivial step.
6. **Wasted spend.** Cases that burned tokens and ended in failure, escalation or abandonment.

### 5.6 Constraints
Marking a variant, edge or finding as unwanted writes a rule into human-readable YAML, versioned in the customer's own repo and reviewable in a pull request. Never a hidden database mutation.

Four rule types:

- **Precedence** — `issue_refund` requires `verify_eligibility` earlier in the case
- **Prohibition** — `escalate_to_human` must never follow `close_ticket`
- **Value** — `refund.amount` must not exceed `order.total`
- **Freshness** — `inventory.count` must have been read within 60s before `reserve_stock`

Plus cost constraints: per-case token ceiling, per-variant ceiling, cap on repeats of a single tool.

The same file can be **hand-written on day one, before any traces exist.** That is the cold-start answer and also the strongest demo: they declare what they believe happens, Aelio mines what actually happens, and the divergence report is the sales conversation.

Constraints are also **mined**, not only hand-marked. DECLARE-style counting over the log: precedence, response, not-succession, plus value invariants discovered by counting (`refund_amount <= order_total` held across 12,000 cases — nobody wrote that rule down).

### 5.7 The runtime gate
Sits at the moment the harness is about to execute a tool call. Holds per-session state: activity sequence so far, and a fact ledger of values with timestamps.

**Before the model call** — remove forbidden tools from the schema list. If verification hasn't happened, `issue_refund` isn't offered. The gentler and better intervention: the model never sees the option.

**After the model requests a call** — check arguments against value, freshness and cost rules. Allow, warn, or block. A block returns a structured error the model can read and recover from, never a crash.

Integration, in order of preference: MCP proxy between harness and tool server → framework middleware (LangGraph, OpenAI Agents SDK) → wrapped client.

Every gate decision is written back into the trace, so enforcement generates its own audit record.

### 5.8 Technology decisions

| Layer | Choice | Reason |
|---|---|---|
| Mining pipeline | Python + PM4Py | The algorithms exist; do not rewrite them |
| Local analysis store | DuckDB | Zero ops, fast enough for millions of events |
| Hosted store | ClickHouse | Standard, boring, proven at trace volume |
| Runtime gate | Rust | Sits in the dispatch hot path; latency matters |
| Event format | XES + OTel GenAI semconv | Interoperability, and someone else did the mapping |

**Do not build a storage engine.** Not `opw`, not Astrolobe. Revisit only when a paying customer's volume genuinely breaks ClickHouse — then it's a moat instead of an eight-month detour with zero users.

---

## 6. Non-goals

Stated explicitly so they can be refused quickly:

- No evals, LLM-as-judge, or prompt optimisation — eight vendors do this
- No trace storage engine
- No BPMN editor or business-analyst authoring UI — Celonis's ground
- No prompt or message text ingestion
- No sentiment, tone or conversation-quality scoring
- No agent runtime, sandbox, or model gateway
- **No DSL.** Sol is retired and stays retired: agents handle tool discovery via tool-use and tool RAG, and LLMs write ordinary code well. The constraint YAML is a config file a human writes, not a language a model authors. If it starts growing expression syntax, that is Sol creeping back — cut it.

---

## 7. Milestones

Each milestone has a gate. **A failed gate stops work and forces a decision, not a workaround.**

### M0 — Test rig (2 days)
*Saturday and Sunday. ~250 lines.*

Synthetic trace generator with known ground truth. Support process as a small state machine, seven tools, intended order, two legitimate branches. Emit **OTel-shaped spans**, not a convenient internal format. Include token counts per event.

Planted at known rates: skipped step 2%, retry loop 5%, reorder 3%, catastrophic refund-without-verify 0.1%. Plus one variant at 4x median cost and a retry loop with a known price.

Then: activity abstraction, variant table with count, share, median tokens, attributed spend.

> **Gate M0.** Did the 0.1% catastrophic path appear as its own variant? Did retries collapse cleanly instead of exploding into noise? Did the expensive variant sort to the top when ranked by attributed spend?
>
> **Fail →** the abstraction is wrong. Fix it before anything else exists.

**Do not read the ABM repo before M0 is done.** Looking first means unconsciously fitting the abstraction to their log, which destroys the only honest test available.

### M1 — External validation (1 week)
Run the M0 pipeline unchanged against the ABM repo's 371-case log.

> **Gate M1.** Does the variant table surface the deviations the paper reports, without having been told where they are?
>
> **Fail →** the abstraction works only on self-generated data. Diagnose before building the converter.

### M2 — The converter (1 week)
Production span-to-XES converter against the OTel GenAI semantic conventions. Handle at least LangGraph, OpenAI Agents SDK, and one more. Data-quality reporting built in from the start.

> **Gate M2.** Point it at traces from a framework it was not written against. Does it produce a usable event log?

### M3 — Constraint mining (2 weeks)
DECLARE-style constraint counting plus value invariants. YAML emission. Hand-written spec support for cold start. Divergence report: declared vs actual.

> **Gate M3.** Do the top 20 mined constraints read as obviously correct business rules to someone who knows the process? If most are noise, the mining is not usable and the hand-written spec carries the product alone.

### M4 — Ship the free tool (1 week)
Point it at a folder of traces. Get a process map, a variant table, a cost finding list, and a divergence report. Open source, no integration, touches nobody's production path. This is the distribution mechanism.

> **Gate M4.** Ten real users. Does anyone say "wait, what is variant 31?" — the surprise reaction is the product. Absence of it is the strongest negative signal available.

### M5 — The gate (4–6 weeks)
MCP proxy first. Tool filtering pre-call, argument checking post-call, cost ceilings, structured block responses, decisions written back to the trace.

> **Gate M5.** Will a design partner put it in a non-production path? Then a production path?

**M5 does not begin until M4 has real users.** Enforcement is only earned after they have seen their own map and believed it.

---

## 8. Risks

| Risk | Severity | Mitigation |
|---|---|---|
| The variant table isn't surprising — customers say "that's what I expected" | Fatal | Gate M4 is exactly this test, reached in ~6 weeks |
| Activity abstraction produces noise on real, messy logs | High | Gates M0 and M1, on ground-truth data first |
| Token data is too lossy for credible cost figures | High | Tokens primary, dollars derived, quality panel, `unknown` never `0` |
| Enterprise vendors extend down-market | Medium | Their motion is platform-attached; move fast on the OTel-native lane |
| Observability vendors add variant analysis | Medium | Real, and unblockable. The defence is the enforcement loop, not the dashboard |
| Cold start — no traces on day one | Medium | Hand-written spec plus divergence report |
| Scope creep back into runtime, storage or DSL | High | Section 6 is the refusal list; re-read before starting anything new |

---

## 9. The single rule

One thing at a time, finished, tested, gated. Nothing in M2 starts before M1's gate is answered. Nothing in Section 6 gets built regardless of how good the idea sounds in the moment.

**Next action: M0, this weekend.**
