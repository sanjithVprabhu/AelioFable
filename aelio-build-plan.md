# Aelio — Build Plan

**Version 1.0 · 2 September 2026 · companion to `aelio-spec.md`**

This is the execution document. The spec says what Aelio is; this says what gets built, in what order, and what proves it. Two principles govern everything below:

1. **The M0 synthetic generator is the spine of the test strategy.** It is the only data where ground truth is known, so every later component is tested against planted facts, never eyeballed output. Every bug found later is first reproduced as a generator scenario, so the ground-truth suite only grows.
2. **A failed gate stops work and forces a decision, not a workaround.** Nothing in a milestone starts before the previous gate is answered.

---

## Step 0 — Scaffold (half a day · Sep 4)

Monorepo:

```
aelio/                  # Python: converter, mining, cost, findings, constraints, report, CLI
aelio-gate/             # Python: MCP proxy + rule engines (M5)
aelio-intake/           # Rust: OTLP/HTTP → Arrow → Parquet, extracted from opw-model (M2)
constraints-schema/     # YAML schema + example specs
testdata/               # M0 synthetic traces, ABM log, framework golden fixtures
```

Tooling: `uv` + `pyproject.toml`, `pytest`, `ruff`, GitHub Actions (lint + tests on push).

**Done when:** `uv run pytest` is green in CI on a trivial test.

---

## M0 — Synthetic rig + variant table (Sep 5–6 · ~250 lines)

### Build
1. Support process as a state machine: seven tools (`lookup_order`, `verify_eligibility`, `check_inventory`, `resolve_issue`, `issue_refund`, `send_reply`, `close_ticket`), intended order, two legitimate branches.
2. Emitter producing **OTel-shaped spans** (JSON files, GenAI semconv attribute names, token counts on every LLM span). Seeded RNG. Not a convenient internal format.
3. Planted deviations at known rates: skipped step 2%, retry loop 5%, reorder 3%, refund-without-verify 0.1%; plus one variant at 4× median cost and a retry loop with a known total price.
4. Flattener: span tree → ordered event log (`case_id, activity, ts, tokens`).
5. Activity abstraction function (tool name + optional low-cardinality argument).
6. Variant table: distinct paths with count, share, median tokens, attributed spend.

### Tests
- **Unit:** same seed → byte-identical traces; required span attrs present; per-case token sums correct; timestamps monotonic per case; every case bracketed by `agent_start … agent_finish`.
- **Gate tests** (run on 10,000 cases, fixed seed — the milestone *is* these assertions):
  - the 0.1% catastrophic path appears as **its own variant**, count within the binomial confidence interval;
  - retry-loop cases collapse into ≤ 2 variants, not one variant per repeat count;
  - sorting by attributed spend puts the planted 4× variant at the top;
  - recovered deviation rates match planted rates within tolerance.

> **Gate M0.** All four assertions green. Fail → the abstraction is wrong; fix it before anything else exists.
> **Do not read the ABM repo until this passes.**

---

## M1 — External validation (Sep 7–13)

### Build
A loader for the ABM repo's 371-case log — an adapter for the *file format only*; the abstraction must not change. Run the M0 pipeline unchanged.

### Tests
- Snapshot test: the variant table over the ABM log is committed as a golden file; any change to it must be deliberate.
- **After** the first run (not before — don't fit to the answer), transcribe the paper's reported deviations into an assertion list: each must appear as a distinct variant or DFG edge.

> **Gate M1.** The table surfaces the paper's deviations without having been told where they are. Fail → diagnose on ground-truth data before building the converter; write down which deviation was missed and why.

---

## M2 — Converter + live intake (Sep 14–27)

### Build
1. Semconv normalizer handling **both attribute generations** (`gen_ai.system` and `gen_ai.provider.name`) and mixed span-name styles.
2. Framework adapters, in order: Pydantic AI (emits natively), LangGraph via OpenInference, OpenAI Agents SDK (dedicated adapter — it does not emit OTel).
3. Three toy agents (one per framework); record their real traces into `testdata/frameworks/` as golden fixtures.
4. Case identity (session-id resolution per framework), XES emitter, Parquet event tables.
5. Data-quality report: fraction of spans with complete usage, unmapped providers, `unknown` never `0`.
6. Extract `aelio-intake` from Openwit's `opw-model`: OTLP/HTTP → Arrow → Parquet, traces only. Its existing test suite comes with it.

### Tests
- Golden fixtures: each recorded framework trace → expected event-log snapshot.
- Dual-generation: the same logical trace in old attrs, new attrs, and both → identical event logs.
- Hostile input: dropped usage fields → `unknown`; out-of-order spans; truncated files; embedding spans not double-counted — no crashes, everything reflected in the quality panel.
- A fixture with 20% missing usage → panel reports exactly 80% complete.
- XES round-trip: output loads in PM4Py and reproduces the same variant table as the Parquet path.
- Intake e2e: stock OTel Python SDK exports over OTLP/HTTP → Parquet lands → `aelio analyze` matches the folder-mode result.

> **Gate M2.** Traces from a framework the converter was *not* written against (e.g. CrewAI via OpenLLMetry) produce a usable event log: case bracketing correct, ≥ 90% of tool calls mapped, quality panel honest about the rest.

---

## M3 — Constraints + divergence (Sep 21 – Oct 9 · overlaps M2 · must not block M4)

### Build
YAML schema + validating parser; hand-written-spec support; conformance replay (skips, insertions, reorderings); DECLARE-style miner (precedence, response, not-succession) + value invariants; divergence report.

### Tests
- Schema round-trip; a broken spec produces a readable error naming the line.
- **Ground-truth recovery on M0 data:** the miner rediscovers the planted rules (verify-before-refund precedence at 99.9% held), and mined violation counts **exactly equal** planted counts. Same for the divergence report given a hand-written spec.
- **Noise test:** shuffle activity labels randomly → the miner emits ~zero high-confidence rules. This catches a miner that hallucinates structure.
- Value invariants: planted `refund.amount ≤ order.total` with 3 planted violations → found, count 3.

> **Gate M3** (human, rubric-scored). Of the top 20 mined constraints on the ABM log, how many read as obviously correct business rules to someone who knows the process? Below ~70% → ship M4 with hand-written specs only; mining becomes a v2 experiment, not a blocker.

---

## M4 — Ship the free tool (by Oct 9 · launch week of Oct 12)

### Build
`aelio analyze <folder>` and `aelio report`; static HTML report implementing the six console screens (variants, process map, findings, session detail, divergence, gate log placeholder); findings engine (expensive tails, loop tax, context growth, cache destruction, model mismatch, wasted spend); README with a 60-second quickstart against bundled sample traces; Apache-2.0; `pipx` packaging.

### Tests
- CLI e2e: run against `testdata/m0`, exit 0, then **parse the emitted HTML** and assert the variant table's numbers match the pipeline output — report and engine cannot drift.
- Cold-start UX: empty folder → helpful message; folder of non-trace JSON → quality report, no traceback.
- Perf smoke: 1M synthetic events end-to-end under a laptop-scale ceiling, asserted in CI.
- Clean-room install: fresh container, `pipx install aelio`, quickstart runs.

> **Gate M4 — the fatal-risk test.** Ten real users on their own traces. At least one "wait, what is variant 31?" moment. Absence of surprise across all ten is the kill signal; the pre-decided pivot is the embedded agent-memory engine.

---

## M5 — The gate (mid-Oct – late Nov · starts only after M4 has real users)

### Build
Python MCP proxy (stdio + HTTP transports); per-session state (activity sequence + fact ledger with timestamps); pre-call tool filtering (forbidden tools removed from the schema list); post-call value / freshness / cost checks; structured, recoverable block responses; every decision emitted as an `aelio.gate.decision` span; hot-reload of `constraints.yaml`. No Rust — sequence-and-value checks cost microseconds against tool calls preceded by seconds of LLM latency.

### Tests — Openwit-grade rigor; test discipline is a sales asset for an enforcement product
- Table-driven units per rule engine: precedence, prohibition, value, freshness, per-case ceiling, repeat cap — allow / warn / block cases each.
- Integration: fake MCP tool server + scripted client; `issue_refund` absent from `tools/list` until `verify_eligibility` occurs, then present; a block returns the structured error and the session continues.
- Real-agent e2e: a toy Pydantic-AI agent behind the proxy, prompted into the forbidden path → gate blocks → agent reads the error, verifies, retries, succeeds; the decision span appears in the exported trace.
- Chaos: kill the proxy mid-session → the harness gets a clean error, never a hang; restart semantics for session state documented and tested.
- Latency benchmark in CI: p99 gate overhead asserted < 5 ms.
- Concurrency: 100 parallel sessions with fully isolated state — no cross-session fact leakage (also a security property).

> **Gate M5.** A design partner runs it in a non-production path. Then a production path.

---

## Standing rules

- One thing at a time, finished, tested, gated. Nothing in M2 starts before M1's gate is answered; M5 waits for M4's users.
- Every later bug becomes a synthetic-generator scenario before it is fixed.
- Section 6 of `aelio-spec.md` remains the refusal list: no storage engine, no DSL, no evals, no message-text ingestion, no Rust gate.

**Next action: Step 0 + M0, this weekend.**
