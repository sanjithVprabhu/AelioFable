# Aelio — Test Report

**4 September 2026 · aelio 0.1.0 · Python 3.10.12 · pytest 9.0.3 · ruff clean**

## Result

**160 passed, 0 failed, 0 skipped, 0 flaky.** Overall line coverage **94%**.

### Verification pass (4 Sep 2026)

Beyond running the suite, the following were checked explicitly, because a
green run on its own hides several classes of problem:

| Check | Method | Result |
|---|---|---|
| Hidden skips | `-rs` skip report | **0 skipped** — nothing silently unrun |
| Test-order coupling | IR files forward, reversed, and each in isolation | identical, despite `register_operators` mutating a module-level map |
| Flakiness | 3 consecutive full runs | 149/149 each time |
| Cross-process fingerprint stability | same case hashed in 3 separate interpreters | byte-identical — blake2b holds, and Python's salted `hash()` is nowhere in the persisted path |
| Packaging | wheel built, installed to a clean target, run from an unrelated cwd | 23 modules present, both console scripts declared, `generate → store → analyze` all worked |
| MCP gate, live | packaged `aelio_gate.server` driven over real stdio | unearned tool withheld, refund blocked on R-01, allowed after verification |
| Debug leftovers | grep for `print`/`breakpoint`/`TODO` in library code | one intentional stderr error message |

**The pass found a real gap.** Coverage reported on modules it had *imported*,
and three were absent from the report entirely — meaning zero exercise:
`dashboard.py` (468 lines), `graph.py` (141 lines) and `server.py`. The console
and process map — the product's visible surface — had **no tests at all**.
Eleven were added (`test_dashboard.py`), taking those modules to 99% and 98%.
`server.py` remains unmeasured but is not untested: `test_mcp_server.py` drives
it as a subprocess, which `coverage` cannot instrument.

One of the new tests is a safety property rather than a correctness one: tool
names arrive from customer traces and are rendered into HTML, so
`test_hostile_tool_names_are_escaped` was **mutation-verified** by removing one
`escape()` call and confirming the test failed.

### The IR layer — and proof its regression tests work

Three bugs shipped into the execution IR and were caught by the labelled
ground-truth suite. Each now has a named regression test, and each test was
**mutation-verified**: the fix was reverted, the suite re-run, and the correct
test confirmed to fail. A regression test that passes proves nothing until you
have seen it fail for the right reason.

| Bug | What broke | Mutation result |
|---|---|---|
| **1. Loop collapse on raw adjacency** | Runs were detected only when identical tool calls were literally adjacent. Real agents emit LLM → tool → LLM → tool, so **retry loops were invisible in every real trace** — the loop-tax finding could never fire in production while passing on synthetic data. | reverting → `test_bug1_loop_collapse_across_intervening_llm_calls` **FAILED** ✓ |
| **2. Value-dependent fingerprints** | The entropy filter rejected round numbers, so whether a data edge formed depended on the *value* carried. Two identical behaviours split into different variants because one refunded 200 and the other 237 — breaking the rule that values are bindings, never identity, and producing variant churn nobody could explain. | reverting → both `test_bug2_*` tests **FAILED** ✓ |
| **3. Zero-width spans never overlapped** | Concurrency used exclusive bounds, so instantaneous spans never grouped and sibling canonicalization silently did nothing. Identical executions fingerprinted differently depending on **exporter flush order**. | reverting → `test_bug3_instantaneous_spans_are_treated_as_concurrent` **FAILED** ✓ |

Each bug also has a companion test asserting the fix did not over-correct:
A-B-A alternation is not a loop; ubiquitous constants still create no edge;
genuinely sequential operations keep their order.

### Live run, from a clean spool (4 Sep 2026)

`python demo/run_shop.py 120` — 120 sessions observed, then the same agent
gated:

```
observe: 48 rule violations across 120 cases
enforce: 11 calls blocked at dispatch
```

IR over the resulting traces:

```
cases: 120
  shape   variants=10   top10 covers 100%
  flow    variants=11   top10 covers  99%
  domain  variants=11   top10 covers  99%
  data edges: 55        unknown-origin inputs: 206
  cases with a collapsed loop: 13
  redundant calls found: 35
```

Three things worth reading in those numbers. **`flow` splits into 11 where
`shape` sees 10** — the IR correctly separates two behaviours that run the same
operations but wire values differently, which is the whole reason data flow is
in the fingerprint. **13 cases carry a collapsed loop**, which is bug 1 fixed
and visible on real data rather than only in fixtures. And **206 unknown-origin
inputs** is the blind-spot metric doing its job: values the agent used that no
observed operation produced. That is honest measurement of what the traces
cannot see, not a failure.

---

Line coverage **94%** over `aelio/` + `aelio_gate/`; the enforcement gate and
proxy are at **100%**, the IR at **99%**. Every milestone gate from
`aelio-build-plan.md` that is expressible as code is an executable, passing
assertion.

| Module | Coverage | | Module | Coverage |
|---|---|---|---|---|
| aelio_gate/gate.py | 100% | | aelio/mining.py | 96% |
| aelio_gate/proxy.py | 100% | | aelio/report.py | 92% |
| aelio/convert.py | 100% | | aelio/loaders.py | 91% |
| aelio/variants.py | 100% | | aelio/events.py | 90% |
| aelio/xes.py | 100% | | aelio/constraints.py | 90% |
| aelio/synth.py | 98% | | aelio/findings.py | 90% |
| aelio/cli.py | 97% | | aelio/intake.py | 94% |

Uncovered lines are interactive loops (the `aelio ingest` serve-forever path),
rare error branches, and defensive fallbacks.

## Suites and what each proves

| Suite | Tests | Proves |
|---|---|---|
| `test_m0_generator.py` | 6 | The ground-truth generator is trustworthy: seed-determinism, span schema, monotonic bracketed timestamps, token accounting exact through flatten+abstract |
| `test_m0_gates.py` | 6 | **Gate M0** on 10,000 cases: the 0.1% catastrophic path is its own variant (count = truth, within binomial CI); retry loops collapse to one variant; the planted expensive variant tops spend ranking at ≥4× median cost/case; all planted rates recovered; loop tax has an exactly known token price; spend accounting sums to the case-level truth |
| `test_m1_abm.py` | 4 | **Gate M1** on the ABM paper's real 371-case log, pipeline unchanged: happy path in the top-5, retry loops surface and collapse, every induced exception (refund, partial refund, remake, alternatives) appears as a distinct variant, and the table is pinned to a golden snapshot |
| `test_m2_converter.py` | 7 | **Gate M2**: both semconv attribute generations produce identical event logs; a shape never coded against (snake_case OTLP + gen-1 attrs) maps 100% of cases (gate floor 90%); 20% stripped usage reports as exactly 80% complete with `None` never `0`; unknown models yield `unknown` spend, never $0; garbage files are skipped, never fatal; XES round-trips through PM4Py |
| `test_m3_constraints.py` | 11 | **Gate M3**: spec round-trip and readable errors; on ground truth the rule engine recovers planted violations **exactly** (precedence=catastrophic count, prohibition=reorder count, repeat-cap=loop count, token-ceiling=expensive count, tampered value args=3/3); freshness on crafted timestamps; the miner rediscovers the planted precedence (conf ≥ 99%), the init rule, and the value invariant at 100% — and emits **zero** structural rules on label-shuffled noise |
| `test_m4_cli.py` | 7 | **Gate M4** (automated half): CLI end-to-end with the HTML report's numbers asserted equal to the pipeline's (report and engine cannot drift); divergence and mined rules rendered; empty folder → readable hint, exit 2; garbage tolerated with a warning; broken spec → readable error; generate→analyze round trip; 5k-case perf ceiling |
| `test_m5_gate.py` | 11 | **Gate M5** (automated half): table-driven allow/block for all six rule types; pre-call tool withholding until precedence met; full proxy block→structured-error→model-recovers→retry→success flow with the blocked call never reaching the tool server; decision audit spans (block, allow, allow); 100 parallel sessions isolated with no fact leakage; decision p99 < 5ms (measured in microseconds) |
| `test_intake.py` | 6 | The live endpoint: JSON batches spool atomically and analyze back exactly; bearer-token auth (401/401/200); hostile payloads (broken JSON, arrays, wrong content-type, wrong path) rejected cleanly with service intact; 20 concurrent POSTs all land; and the **real OpenTelemetry SDK** exporting **protobuf** over OTLP/HTTP lands, decodes, and analyzes into the expected case, path, and token count |
| `test_ir.py` | 26 | **Gate IR**: nine labelled ground-truth families group exactly as labelled — same shape/different domain, retries, transformed values, concurrent siblings, invisible memory, shared constants — plus fingerprint nesting, determinism, and model-change stability |
| `test_ir_stress.py` | 26 | Permutation invariance (25 shuffles), idempotency, malformed and extreme payloads, entropy boundaries, self-reference, and validation against 120 real production traces |
| `test_ir_regressions.py` | 8 | The three shipped IR bugs, each mutation-verified |
| `test_store.py` | 8 | The unified Parquet store: round-trip fidelity, analysis identical from store and from spans, nulls stay `unknown`, three conventions in one schema, append parts |
| `test_mcp_server.py` | 7 | The gate as a real MCP server over stdio against a live upstream: tool filtering, blocked calls never reaching the tool server, model recovery, prohibition, repeat caps |
| `test_frameworks.py` | 3 | Golden fixture recorded from a **real Pydantic AI 2.37 agent** (TestModel, `Agent.instrument_all(version=5)`, stock OTel SDK, protobuf on the wire, through aelio's own intake): parses with 0 unmapped spans and 100% usage completeness into 2 cases with the correct tool paths, distinct `gen_ai.conversation.id` case identity, and tool arguments intact for value rules |

## Real-data and live validations (beyond unit tests)

- **ABM paper log** (371 cases, SAP Signavio/Umeå): 80 variants; loops, refunds,
  remakes, alternatives all surfaced; spend correctly reads `unknown` for
  unpriced models.
- **Live CLI loop**: `aelio ingest --token …` → 3 authenticated POSTs accepted,
  unauthenticated POST 401, `/healthz` reporting, then `aelio analyze` on the
  spool reproduced the full variant/findings/divergence output.
- **Demo report**: `out/aelio-demo-report.html` (5,000 cases) and
  `out/abm-report.html` generated and content-asserted by the M4 suite.

## Defects the suite caught during the build (why it earns its keep)

1. **Vacuous mined rules**: the noise test exposed not-succession rules that
   were "always true" for tool pairs that never co-occur; ordering rules now
   require co-occurrence to count as applicable.
2. **Value-rule fact ordering**: `amount ≤ order_total` never evaluated because
   the check ran before the same event's own facts were ingested; facts now
   land per-step before evaluation.
3. **Fixture pollution**: a test that tampers with events was mutating the
   shared module-scoped ground truth, silently changing miner confidence
   downstream; it now builds its own dataset.
4. **Small-sample gate dishonesty**: at n=500 the 0.1% path legitimately draws
   zero cases; the CLI e2e was resized so its assertion tests the pipeline,
   not the dice.

## Scale benchmark (run 2 Sep 2026)

**1,029,458 spans → 1,119,458 events → 90,000 cases → 8 variants** in 6.1s of
pipeline time (flatten 5.3s + abstract/variants 0.8s; 21.9s including
generating the data). Pure Python holds comfortably at the 1M-event scale —
DuckDB/ClickHouse remain deferred on evidence, per the spec's own rule.

## Known gaps (tracked, not hidden)

- Freshness rules use the fact's *tool run* timestamp, not per-argument read
  timestamps — documented limitation.
- Pydantic AI is fixture-covered from a real agent; LangGraph and OpenAI
  Agents SDK fixtures still need recording (the OpenAI SDK additionally needs
  its own tracing-format adapter, since it does not emit OTel).
- Intake protobuf path depends on `opentelemetry-proto` being installed;
  JSON always works and the 415 fallback is tested.

## How to reproduce

```sh
pip install -e . pytest coverage ruff
ruff check aelio aelio_gate tests
coverage run -m pytest && coverage report --include="aelio/*,aelio_gate/*"
```
