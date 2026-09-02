# Aelio — Test Report

**2 September 2026 · aelio 0.1.0 · Python 3.10.12 · pytest 9.0.3 · ruff clean**

## Result

**61 passed, 0 failed, 0 flaky** across 9 suites. Line coverage **95%** over
`aelio/` + `aelio_gate/`; the enforcement gate and proxy are at **100%**.
Every milestone gate from `aelio-build-plan.md` that is expressible as code is
an executable, passing assertion.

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
