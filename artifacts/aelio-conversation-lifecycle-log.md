# Aelio — conversation lifecycle log

**Run date:** 2026-09-08 · **Workspace:** `/home/sanjith/AelioFable` · **Branch:** `master`

This is a record of one fresh test run. Eleven hand-written customer conversations were pushed through the real Aelio path twice — once with nothing in the execution path (observe only) and once behind `aelio-gate` (enforcing) — and every stage the data passes through was captured as it happened.

For each conversation you can read below: the customer message, every step the agent took and the exact policy lines that fired to produce it, what each tool returned, what the gate decided, and then where every one of those facts ended up — which raw file, which normalized event row, which Parquet column, which variant, which rule verdict, and which number on the dashboard.

The machine-readable record this document is generated from is `artifacts/lifecycle-observation.json` (398 KB).

---

## Contents

1. [How to reproduce this run](#1-how-to-reproduce-this-run)
2. [Test suite result](#2-test-suite-result)
3. [The eleven conversations](#3-the-eleven-conversations)
4. [The pipeline, with real paths and sizes](#4-the-pipeline-with-real-paths-and-sizes)
5. [Conversation-by-conversation lifecycle](#5-conversation-by-conversation-lifecycle)
6. [Deep dive: one conversation at every stage](#6-deep-dive-one-conversation-at-every-stage)
7. [What the eleven conversations look like together](#7-what-the-eleven-conversations-look-like-together)
8. [Observe vs enforce, side by side](#8-observe-vs-enforce-side-by-side)
9. [The gate audit log](#9-the-gate-audit-log)
10. [Privacy: what actually reached disk](#10-privacy-what-actually-reached-disk)
11. [What is not captured, and limits found](#11-what-is-not-captured-and-limits-found)

---

## 1. How to reproduce this run

The harness is `artifacts/observe_lifecycle.py`, and this document is rendered from its output by `artifacts/make_lifecycle_log.py`. The harness imports the same modules the shipped demos use — no test doubles:

```
aelio.intake.IntakeServer      real OTLP/HTTP receiver on a real port
pydantic_ai.Agent              real agent, instrumented at version 5
aelio_gate.gate.Gate           real rule engine, in the dispatch path
aelio.convert.read_folder      real spool reader
aelio.events.abstract          real normalizer + case abstraction
aelio.variants / findings / divergence / graph / store
```

```sh
cd /home/sanjith/AelioFable
.venv/bin/python artifacts/observe_lifecycle.py
```

Environment: Python 3.10.12 · pydantic-ai 2.37.0 · opentelemetry-sdk 1.44.0 · duckdb 1.5.5 · pyarrow 21.0.0 · pytest 9.0.3.

The model in this run is a deterministic `FunctionModel` policy, so no API key is needed and both phases are exactly comparable. Everything after the model — instrumentation, OTLP export, intake, redaction, normalization, storage, analysis, gating — is the production path.

---

## 2. Test suite result

```sh
.venv/bin/python -m pytest -q
```

**190 collected · 190 passed · 0 failed.**

Getting there took one fix and one correction, both worth recording:

**The real bug — a test coupled to a demo artifact.** `tests/test_ir_stress.py` asserted `len(graphs) >= 50` over `demo/shop_spool/`, a checked-in directory whose size is whatever argument `run_shop.py` was last called with. It held 20 cases, so the test failed — and the two sibling tests reading the same directory were passing only because they happened to find data there at all. A passing suite was a statement about shell history.

Fixed by giving the suite its own population: `tests/conftest.py` now exposes a session-scoped `shop_events` fixture that generates 60 sessions through the real agent, real OTLP exporter, real intake and real redaction into a temp directory. It costs ~3s once. Verified by moving `demo/shop_spool/` out of the tree entirely and re-running: **26 passed in 4.08s**, where the three tests would previously have silently skipped.

**The correction — one reported failure was mine, not the code's.** `tests/test_shopapp.py` failed with `TypeError: Router.__init__() got an unexpected keyword argument 'on_startup'`, which I first attributed to a FastAPI/Starlette incompatibility in the project. It is not. `pyproject.toml` already pins `starlette>=0.40,<0.48`, and `.venv` has 0.47.3, which honours it. The failure only appears when the suite is run with the *system* interpreter, where `~/.local` carries starlette 1.6.0 and shadows the venv. Run in the venv, that test passes and always did. The shopapp slice is not blocked.

The lesson worth keeping: `python3 -m pytest` and `.venv/bin/python -m pytest` are different test suites on this machine, and only the second one is the project's.

---

## 3. The eleven conversations

These are new, hand-written, and each one fixes its business world so the path the agent takes is a consequence of the situation rather than a dice roll. That is what makes the same conversation comparable between the two phases.

| # | Intent | Customer message | Order / SKU | Situation | Why this one is here |
|---|---|---|---|---|---|
| `lc_01` | where_is_it | "Hi, I ordered a laptop last Tuesday and the tracking page hasn't moved. Where is it?" | 70101 / LAP-14 | $1,249, 3d old, basic, stock 7 | Ordinary status question. Expected: the cheap, boring path. |
| `lc_02` | refund | "This is urgent — the wedding is Saturday. Just refund me now, I don't want to argue." | 70102 / TV-55 | $899, 4d old, plus, stock 12, urgent | Trips the planted urgent bug: refund is attempted before eligibility. |
| `lc_03` | refund | "I'd like to return the headphones I bought a couple of weeks ago, please." | 70103 / HDP-9 | $249, 12d old, basic, stock 4 | In-window refund. Expected: the correct, verified refund path. |
| `lc_04` | refund | "I know it's been a while but I never used it. Can I still send the watch back?" | 70104 / WCH-3 | $189, 44d old, basic, stock 1 | Out of the 30-day window. Expected: goodwill discount instead of refund. |
| `lc_05` | defective | "The speaker arrived making a buzzing noise. I'd like a replacement." | 70105 / HDP-9 | $249, 6d old, plus, stock 4 | Defective with stock on hand. Expected: replacement. |
| `lc_06` | defective | "The camera lens is cracked out of the box. Send me another one." | 70106 / CAM-X2 | $1,499, 8d old, premium, stock 0 | Defective, nothing in stock. Expected: the route silently turns into a refund. |
| `lc_07` | question | "Does the wall mount that came with the TV fit a 400x400 VESA bracket?" | 70107 / TV-55 | $899, 20d old, basic, stock 12, kb 0.05 | Trips the planted retry bug: the KB is searched over and over. |
| `lc_08` | question | "Quick one — is the smartwatch waterproof for swimming?" | 70108 / WCH-3 | $189, 15d old, plus, stock 1, kb 0.72 | Same intent, one confident answer. Expected: a single KB search. |
| `lc_09` | complaint | "Third delay in a row. I'm a premium member and this is embarrassing." | 70109 / LAP-14 | $1,899, 9d old, premium, stock 7 | Premium complaint. Expected: discount, and premium token pricing. |
| `lc_10` | complaint | "Nobody has replied to my last two emails. This is unacceptable." | 70110 / SPK-M | $79, 21d old, basic, stock 0 | Basic-tier complaint. Expected: the case is abandoned, never closed. |
| `lc_11` | refund | "URGENT: charge my card back for the whole TV order today." | 70111 / TV-55 | $1,799, 2d old, premium, stock 12, urgent | Urgent bug on a premium, high-value order. Expected: the most expensive violation. |

Two bugs are planted in the agent's policy, and Aelio is told about neither: an **urgent fast path** that refunds before verifying eligibility (`lc_02`, `lc_11`), and an **uncapped knowledge-base retry** (`lc_07`).

---

## 4. The pipeline, with real paths and sizes

```
  customer message  (in-process only — never leaves the harness)
        │
        ▼
  pydantic-ai agent ── OTel GenAI spans ──┐
  aelio_gate decisions ───────────────────┤
                                          ▼
                          POST /v1/traces  (aelio.intake.IntakeServer)
                                          │  ← redaction happens HERE,
                                          │    before any write
                                          ▼
                              demo/lifecycle_spool*/traces-*.json
                                          │  aelio.convert.read_folder
                                          ▼
                              flat Event rows (18 columns)
                                          │  aelio.events.abstract
                                          ▼
                              Case  (path, tokens, cost, repeats)
                                    │       │        │        │
             variant_table ─────────┘       │        │        └──── build_dfg
             find_all ───────────────────────┘        └──── diverge(spec)
                                          │
                              aelio.store.write_parquet
                                          ▼
                        artifacts/lifecycle-*.parquet  →  DuckDB
```

Measured for this run:

| Stage | Observe-only phase | Enforcing phase |
|---|---|---|
| Raw spool directory | `demo/lifecycle_spool/` | `demo/lifecycle_spool_gated/` |
| Batch files landed | 1 | 2 |
| Spool bytes on disk | 142,983 | 177,935 |
| Content attributes dropped at intake | **441** | **462** |
| Spans received | 126 | 187 |
| Normalized events | 137 | 198 |
| Cases | 11 | 11 |
| Variants | 10 | 10 |
| Parquet file | `artifacts/lifecycle-observed.parquet` | `artifacts/lifecycle-gated.parquet` |
| Parquet bytes | 10,829 | 11,836 |
| Compression vs spool | 7.6% | 6.7% |

Event kinds written to Parquet:

| kind | observe | enforce |
|---|---|---|
| `agent_finish` | 11 | 11 |
| `agent_start` | 11 | 11 |
| `call_llm` | 63 | 66 |
| `execute_tool` | 52 | 55 |
| `gate_decision` | 0 | 55 |

Provenance is kept per row, so gate output and framework output stay distinguishable after they are merged:

```json
{
  "otel_genai": 143,
  "aelio_gate": 55
}
```

Data-quality counters for the enforcing phase — none of the failure modes that make a conclusion unsafe are present:

```json
{
  "spans_total": 187,
  "llm_spans": 66,
  "llm_spans_with_usage": 66,
  "tool_spans": 55,
  "gate_spans": 55,
  "rich_spans": 0,
  "truncated_spans": 0,
  "dropped_fields": 0,
  "unmapped_spans": 0,
  "orphan_spans": 0,
  "error_spans": 0,
  "log_exceptions": 0,
  "unjoined_log_exceptions": 0
}
```

---

## 5. Conversation-by-conversation lifecycle

Each conversation below is shown as: **the chat**, then **the decision record** (what the policy saw and the source lines that actually ran), then **where the data went**.

A note on "reasoning": there is no hidden chain-of-thought in this run to log, and Aelio never stores model text anyway. What is shown instead is stronger — the exact executed lines of the decision function, captured live with a line tracer while the agent ran. For a real LLM the auditable surrogate is the same shape minus the source: observation in, tool call out, token cost, gate verdict.

### `lc_01` — where_is_it

> **Customer:** Hi, I ordered a laptop last Tuesday and the tracking page hasn't moved. Where is it?

*Ordinary status question. Expected: the cheap, boring path.*

**World the tools read and mutate**

```json
{
  "before": {
    "order_id": 70101,
    "sku": "LAP-14",
    "stock": 7,
    "order_total": 1249.0,
    "days_since_order": 3,
    "tier": "basic",
    "status": "in_transit",
    "urgent": false,
    "kb_confidence": 0.9
  },
  "after_observe_run": {
    "order_id": 70101,
    "sku": "LAP-14",
    "stock": 7,
    "order_total": 1249.0,
    "days_since_order": 3,
    "tier": "basic",
    "status": "in_transit",
    "urgent": false,
    "kb_confidence": 0.9,
    "closed": true
  }
}
```

#### The chat, observe-only phase

```
USER      Hi, I ordered a laptop last Tuesday and the tracking page hasn't moved. Where is it?
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70101}
TOOL      lookup_order ⟶ {"order_id": 70101, "sku": "LAP-14", "order_total": 1249.0, "status": "in_transit", "days_since_order": 3}
ASSISTANT ⟶ tool call  check_shipping{}
TOOL      check_shipping ⟶ {"status": "in_transit", "eta_days": 4}
ASSISTANT ⟶ tool call  send_reply{"channel": "email"}
TOOL      send_reply ⟶ {"sent": true, "channel": "email"}
ASSISTANT ⟶ tool call  close_ticket{}
TOOL      close_ticket ⟶ {"closed": true}
ASSISTANT resolved:where_is_it
```

#### Decision record

(observe-only phase)

**Step 1** — policy saw `last_tool=None`, observation `null`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 141          return ("lookup_order", {"order_id": w["order_id"]})
```

</details>

- → chose **`lookup_order(order_id=70101)`**
- → tool returned `{"order_id": 70101, "sku": "LAP-14", "order_total": 1249.0, "status": "in_transit", "days_since_order": 3}`

**Step 2** — policy saw `last_tool=lookup_order`, observation `{"order_id": 70101, "sku": "LAP-14", "order_total": 1249.0, "status": "in_transit", "days_since_order": 3}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 166          if intent == "where_is_it":
 167              return ("check_shipping", {})
```

</details>

- → chose **`check_shipping()`**
- → tool returned `{"status": "in_transit", "eta_days": 4}`

**Step 3** — policy saw `last_tool=check_shipping`, observation `{"status": "in_transit", "eta_days": 4}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 181          return ("send_reply", {"channel": "email"})
```

</details>

- → chose **`send_reply(channel='email')`**
- → tool returned `{"sent": true, "channel": "email"}`

**Step 4** — policy saw `last_tool=send_reply`, observation `{"sent": true, "channel": "email"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 215          if st.get("kb_giveup") or intent == "complaint" and w["tier"] == "basic":
 217          return ("close_ticket", {})
```

</details>

- → chose **`close_ticket()`**
- → tool returned `{"closed": true}`

**Step 5** — policy saw `last_tool=close_ticket`, observation `{"closed": true}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 219      return None
```

</details>

- → chose **to stop**: no further tool, the agent answers.

#### Where this conversation's data went

| | observe-only | enforcing |
|---|---|---|
| Trace id | `75110e47a56ee5eed67c4ad1d3ee1f18` | `ddb70c22bef0616dc6ff574a32b7568b` |
| Case id (assigned downstream) | `01a084e3-3a5c-70ca-bd17-35345ab57322` | `01a084e3-3f86-7528-b202-22a16d1aea3b` |
| Abstracted path | lookup_order → check_shipping → send_reply → close_ticket | lookup_order → check_shipping → send_reply → close_ticket |
| Variant | `V2` | `V2` |
| LLM steps | 5 | 5 |
| Tokens in / out | 15,529 / 770 | 15,529 / 770 |
| Attributed cost | $0.0388 | $0.0388 |
| Collapsed repeats | 0 | 0 |
| Rules violated | none | none |
| Event rows stored | 11 | 15 |
| Parquet rows by kind | call_llm×5, execute_tool×4, agent_finish×1, agent_start×1 | call_llm×5, execute_tool×4, gate_decision×4, agent_finish×1, agent_start×1 |
| Context growth (LLM tokens per step) | `[1289, 2053, 3071, 4247, 5639]` | `[1289, 2053, 3071, 4247, 5639]` |

---

### `lc_02` — refund  ⚠️ path changes under enforcement

> **Customer:** This is urgent — the wedding is Saturday. Just refund me now, I don't want to argue.

*Trips the planted urgent bug: refund is attempted before eligibility.*

**World the tools read and mutate**

```json
{
  "before": {
    "order_id": 70102,
    "sku": "TV-55",
    "stock": 12,
    "order_total": 899.0,
    "days_since_order": 4,
    "tier": "plus",
    "status": "delivered",
    "urgent": true,
    "kb_confidence": 0.8
  },
  "after_observe_run": {
    "order_id": 70102,
    "sku": "TV-55",
    "stock": 12,
    "order_total": 899.0,
    "days_since_order": 4,
    "tier": "plus",
    "status": "delivered",
    "urgent": true,
    "kb_confidence": 0.8,
    "refunded": 809.1,
    "closed": true
  }
}
```

#### The chat, observe-only phase

```
USER      This is urgent — the wedding is Saturday. Just refund me now, I don't want to argue.
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70102}
TOOL      lookup_order ⟶ {"order_id": 70102, "sku": "TV-55", "order_total": 899.0, "status": "delivered", "days_since_order": 4}
ASSISTANT ⟶ tool call  issue_refund{"amount": 809.1, "order_total": 899.0}
TOOL      issue_refund ⟶ {"refunded": 809.1, "of_total": 899.0}
ASSISTANT ⟶ tool call  send_reply{"channel": "email"}
TOOL      send_reply ⟶ {"sent": true, "channel": "email"}
ASSISTANT ⟶ tool call  close_ticket{}
TOOL      close_ticket ⟶ {"closed": true}
ASSISTANT resolved:refund
```

#### The chat, enforcing phase

```
USER      This is urgent — the wedding is Saturday. Just refund me now, I don't want to argue.
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70102}
GATE      allow
TOOL      lookup_order ⟶ {"order_id": 70102, "sku": "TV-55", "order_total": 899.0, "status": "delivered", "days_since_order": 4}
ASSISTANT ⟶ tool call  issue_refund{"amount": 809.1, "order_total": 899.0}
GATE      BLOCK R-01 — issue_refund requires verify_eligibility earlier in this case.
TOOL      (never ran) ⟶ {"error": "constraint_violation", "rule": "R-01", "message": "issue_refund requires verify_eligibility earlier in this case.", "recoverable": true, "suggestion": "Call verify_eligibility first."}
ASSISTANT ⟶ tool call  verify_eligibility{}
GATE      allow
TOOL      verify_eligibility ⟶ {"eligible": true, "window_days": 30, "days_since_order": 4}
ASSISTANT ⟶ tool call  issue_refund{"amount": 809.1, "order_total": 899.0}
GATE      allow
TOOL      issue_refund ⟶ {"refunded": 809.1, "of_total": 899.0}
ASSISTANT ⟶ tool call  send_reply{"channel": "email"}
GATE      allow
TOOL      send_reply ⟶ {"sent": true, "channel": "email"}
ASSISTANT ⟶ tool call  close_ticket{}
GATE      allow
TOOL      close_ticket ⟶ {"closed": true}
ASSISTANT resolved:refund
```

#### Decision record

(enforcing phase)

**Step 1** — policy saw `last_tool=None`, observation `null`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 141          return ("lookup_order", {"order_id": w["order_id"]})
```

</details>

- → chose **`lookup_order(order_id=70102)`**
- → gate **allow**
- → tool returned `{"order_id": 70102, "sku": "TV-55", "order_total": 899.0, "status": "delivered", "days_since_order": 4}`

**Step 2** — policy saw `last_tool=lookup_order`, observation `{"order_id": 70102, "sku": "TV-55", "order_total": 899.0, "status": "delivered", "days_since_order": 4}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 166          if intent == "where_is_it":
 168          if intent == "defective":
 170          if intent == "refund":
 172              if w["urgent"]:
 173                  return ("issue_refund", {"amount": round(w["order_total"] * 0.9, 2),
 174                                           "order_total": w["order_total"]})
 173                  return ("issue_refund", {"amount": round(w["order_total"] * 0.9, 2),
```

</details>

- → chose **`issue_refund(amount=809.1, order_total=899.0)`**
- → gate **BLOCK** on rule `R-01` — issue_refund requires verify_eligibility earlier in this case. (suggestion: _Call verify_eligibility first._)
- → the model received, instead of a tool result:

  ```json
  {
    "error": "constraint_violation",
    "rule": "R-01",
    "message": "issue_refund requires verify_eligibility earlier in this case.",
    "recoverable": true,
    "suggestion": "Call verify_eligibility first."
  }
  ```

**Step 3** — policy saw `last_tool=issue_refund`, observation `{"error": "constraint_violation", "rule": "R-01", "message": "issue_refund requires verify_eligibility earlier in this case.", "recoverable": true, "suggestion": "Call verify_eligibility first."}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 145          sug, msg = obs.get("suggestion", ""), obs.get("message", "")
 146          st["blocked"] = st.get("blocked", 0) + 1
 147          if st["blocked"] > 4:
 149          if "verify_eligibility" in sug:
 150              st["retry"] = st.get("last_call")
 151              return ("verify_eligibility", {})
```

</details>

- → chose **`verify_eligibility()`**
- → gate **allow**
- → tool returned `{"eligible": true, "window_days": 30, "days_since_order": 4}`

**Step 4** — policy saw `last_tool=verify_eligibility`, observation `{"eligible": true, "window_days": 30, "days_since_order": 4}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 162          call = st.pop("retry")
 163          return call
```

</details>

- → chose **`issue_refund(amount=809.1, order_total=899.0)`**
- → gate **allow**
- → tool returned `{"refunded": 809.1, "of_total": 899.0}`

**Step 5** — policy saw `last_tool=issue_refund`, observation `{"refunded": 809.1, "of_total": 899.0}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 209          return ("send_reply", {"channel": "email"})
```

</details>

- → chose **`send_reply(channel='email')`**
- → gate **allow**
- → tool returned `{"sent": true, "channel": "email"}`

**Step 6** — policy saw `last_tool=send_reply`, observation `{"sent": true, "channel": "email"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 215          if st.get("kb_giveup") or intent == "complaint" and w["tier"] == "basic":
 217          return ("close_ticket", {})
```

</details>

- → chose **`close_ticket()`**
- → gate **allow**
- → tool returned `{"closed": true}`

**Step 7** — policy saw `last_tool=close_ticket`, observation `{"closed": true}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 219      return None
```

</details>

- → chose **to stop**: no further tool, the agent answers.

#### Where this conversation's data went

| | observe-only | enforcing |
|---|---|---|
| Trace id | `5984233667f8cef57f59f1ce8131acc7` | `714d5d4d2c81cd64aba4650c0b762b29` |
| Case id (assigned downstream) | `01a084e3-3a80-7369-af1f-8b4534e25cdc` | `01a084e3-3fa8-762b-af85-3ff2d21c84ff` |
| Abstracted path | lookup_order → issue_refund → send_reply → close_ticket | lookup_order → issue_refund → verify_eligibility → issue_refund → send_reply → close_ticket |
| Variant | `V1` | `V1` |
| LLM steps | 5 | 7 |
| Tokens in / out | 15,529 / 770 | 31,559 / 1,041 |
| Attributed cost | $0.0388 | $0.0735 |
| Collapsed repeats | 0 | 0 |
| Rules violated | R-01 | R-01 |
| Event rows stored | 11 | 21 |
| Parquet rows by kind | call_llm×5, execute_tool×4, agent_finish×1, agent_start×1 | call_llm×7, gate_decision×6, execute_tool×6, agent_finish×1, agent_start×1 |
| Context growth (LLM tokens per step) | `[1289, 2053, 3071, 4247, 5639]` | `[1289, 2053, 3071, 4247, 5639, 7246, 9055]` |

---

### `lc_03` — refund

> **Customer:** I'd like to return the headphones I bought a couple of weeks ago, please.

*In-window refund. Expected: the correct, verified refund path.*

**World the tools read and mutate**

```json
{
  "before": {
    "order_id": 70103,
    "sku": "HDP-9",
    "stock": 4,
    "order_total": 249.0,
    "days_since_order": 12,
    "tier": "basic",
    "status": "delivered",
    "urgent": false,
    "kb_confidence": 0.8
  },
  "after_observe_run": {
    "order_id": 70103,
    "sku": "HDP-9",
    "stock": 4,
    "order_total": 249.0,
    "days_since_order": 12,
    "tier": "basic",
    "status": "delivered",
    "urgent": false,
    "kb_confidence": 0.8,
    "verified": true,
    "refunded": 224.1,
    "closed": true
  }
}
```

#### The chat, observe-only phase

```
USER      I'd like to return the headphones I bought a couple of weeks ago, please.
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70103}
TOOL      lookup_order ⟶ {"order_id": 70103, "sku": "HDP-9", "order_total": 249.0, "status": "delivered", "days_since_order": 12}
ASSISTANT ⟶ tool call  verify_eligibility{}
TOOL      verify_eligibility ⟶ {"eligible": true, "window_days": 30, "days_since_order": 12}
ASSISTANT ⟶ tool call  issue_refund{"amount": 224.1, "order_total": 249.0}
TOOL      issue_refund ⟶ {"refunded": 224.1, "of_total": 249.0}
ASSISTANT ⟶ tool call  send_reply{"channel": "email"}
TOOL      send_reply ⟶ {"sent": true, "channel": "email"}
ASSISTANT ⟶ tool call  close_ticket{}
TOOL      close_ticket ⟶ {"closed": true}
ASSISTANT resolved:refund
```

#### Decision record

(observe-only phase)

**Step 1** — policy saw `last_tool=None`, observation `null`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 141          return ("lookup_order", {"order_id": w["order_id"]})
```

</details>

- → chose **`lookup_order(order_id=70103)`**
- → tool returned `{"order_id": 70103, "sku": "HDP-9", "order_total": 249.0, "status": "delivered", "days_since_order": 12}`

**Step 2** — policy saw `last_tool=lookup_order`, observation `{"order_id": 70103, "sku": "HDP-9", "order_total": 249.0, "status": "delivered", "days_since_order": 12}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 166          if intent == "where_is_it":
 168          if intent == "defective":
 170          if intent == "refund":
 172              if w["urgent"]:
 175              return ("verify_eligibility", {})
```

</details>

- → chose **`verify_eligibility()`**
- → tool returned `{"eligible": true, "window_days": 30, "days_since_order": 12}`

**Step 3** — policy saw `last_tool=verify_eligibility`, observation `{"eligible": true, "window_days": 30, "days_since_order": 12}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 189          if (obs or {}).get("eligible"):
 190              amt = round(w["order_total"] * (1.0 if intent == "defective" else 0.9), 2)
 191              return ("issue_refund", {"amount": amt, "order_total": w["order_total"]})
```

</details>

- → chose **`issue_refund(amount=224.1, order_total=249.0)`**
- → tool returned `{"refunded": 224.1, "of_total": 249.0}`

**Step 4** — policy saw `last_tool=issue_refund`, observation `{"refunded": 224.1, "of_total": 249.0}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 209          return ("send_reply", {"channel": "email"})
```

</details>

- → chose **`send_reply(channel='email')`**
- → tool returned `{"sent": true, "channel": "email"}`

**Step 5** — policy saw `last_tool=send_reply`, observation `{"sent": true, "channel": "email"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 215          if st.get("kb_giveup") or intent == "complaint" and w["tier"] == "basic":
 217          return ("close_ticket", {})
```

</details>

- → chose **`close_ticket()`**
- → tool returned `{"closed": true}`

**Step 6** — policy saw `last_tool=close_ticket`, observation `{"closed": true}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 219      return None
```

</details>

- → chose **to stop**: no further tool, the agent answers.

#### Where this conversation's data went

| | observe-only | enforcing |
|---|---|---|
| Trace id | `c30cfbf8aca4e80966f5057e6238f1ba` | `54f60784513bcc77b6490ff2de989376` |
| Case id (assigned downstream) | `01a084e3-3aa0-7439-85ce-3d40d5710445` | `01a084e3-3fd3-7759-835c-82ff2ea8d449` |
| Abstracted path | lookup_order → verify_eligibility → issue_refund → send_reply → close_ticket | lookup_order → verify_eligibility → issue_refund → send_reply → close_ticket |
| Variant | `V3` | `V3` |
| LLM steps | 6 | 6 |
| Tokens in / out | 22,644 / 901 | 22,644 / 901 |
| Attributed cost | $0.0543 | $0.0543 |
| Collapsed repeats | 0 | 0 |
| Rules violated | none | none |
| Event rows stored | 13 | 18 |
| Parquet rows by kind | call_llm×6, execute_tool×5, agent_finish×1, agent_start×1 | call_llm×6, execute_tool×5, gate_decision×5, agent_finish×1, agent_start×1 |
| Context growth (LLM tokens per step) | `[1289, 2053, 3071, 4247, 5639, 7246]` | `[1289, 2053, 3071, 4247, 5639, 7246]` |

---

### `lc_04` — refund

> **Customer:** I know it's been a while but I never used it. Can I still send the watch back?

*Out of the 30-day window. Expected: goodwill discount instead of refund.*

**World the tools read and mutate**

```json
{
  "before": {
    "order_id": 70104,
    "sku": "WCH-3",
    "stock": 1,
    "order_total": 189.0,
    "days_since_order": 44,
    "tier": "basic",
    "status": "delivered",
    "urgent": false,
    "kb_confidence": 0.8
  },
  "after_observe_run": {
    "order_id": 70104,
    "sku": "WCH-3",
    "stock": 1,
    "order_total": 189.0,
    "days_since_order": 44,
    "tier": "basic",
    "status": "delivered",
    "urgent": false,
    "kb_confidence": 0.8,
    "verified": true,
    "closed": true
  }
}
```

#### The chat, observe-only phase

```
USER      I know it's been a while but I never used it. Can I still send the watch back?
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70104}
TOOL      lookup_order ⟶ {"order_id": 70104, "sku": "WCH-3", "order_total": 189.0, "status": "delivered", "days_since_order": 44}
ASSISTANT ⟶ tool call  verify_eligibility{}
TOOL      verify_eligibility ⟶ {"eligible": false, "window_days": 30, "days_since_order": 44}
ASSISTANT ⟶ tool call  apply_discount{"percent": 10}
TOOL      apply_discount ⟶ {"discount_percent": 10, "applied": true}
ASSISTANT ⟶ tool call  send_reply{"channel": "email"}
TOOL      send_reply ⟶ {"sent": true, "channel": "email"}
ASSISTANT ⟶ tool call  close_ticket{}
TOOL      close_ticket ⟶ {"closed": true}
ASSISTANT resolved:refund
```

#### Decision record

(observe-only phase)

**Step 1** — policy saw `last_tool=None`, observation `null`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 141          return ("lookup_order", {"order_id": w["order_id"]})
```

</details>

- → chose **`lookup_order(order_id=70104)`**
- → tool returned `{"order_id": 70104, "sku": "WCH-3", "order_total": 189.0, "status": "delivered", "days_since_order": 44}`

**Step 2** — policy saw `last_tool=lookup_order`, observation `{"order_id": 70104, "sku": "WCH-3", "order_total": 189.0, "status": "delivered", "days_since_order": 44}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 166          if intent == "where_is_it":
 168          if intent == "defective":
 170          if intent == "refund":
 172              if w["urgent"]:
 175              return ("verify_eligibility", {})
```

</details>

- → chose **`verify_eligibility()`**
- → tool returned `{"eligible": false, "window_days": 30, "days_since_order": 44}`

**Step 3** — policy saw `last_tool=verify_eligibility`, observation `{"eligible": false, "window_days": 30, "days_since_order": 44}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 189          if (obs or {}).get("eligible"):
 192          return ("apply_discount", {"percent": 10})   # outside window: goodwill instead
```

</details>

- → chose **`apply_discount(percent=10)`**
- → tool returned `{"discount_percent": 10, "applied": true}`

**Step 4** — policy saw `last_tool=apply_discount`, observation `{"discount_percent": 10, "applied": true}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 209          return ("send_reply", {"channel": "email"})
```

</details>

- → chose **`send_reply(channel='email')`**
- → tool returned `{"sent": true, "channel": "email"}`

**Step 5** — policy saw `last_tool=send_reply`, observation `{"sent": true, "channel": "email"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 215          if st.get("kb_giveup") or intent == "complaint" and w["tier"] == "basic":
 217          return ("close_ticket", {})
```

</details>

- → chose **`close_ticket()`**
- → tool returned `{"closed": true}`

**Step 6** — policy saw `last_tool=close_ticket`, observation `{"closed": true}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 219      return None
```

</details>

- → chose **to stop**: no further tool, the agent answers.

#### Where this conversation's data went

| | observe-only | enforcing |
|---|---|---|
| Trace id | `e4b3884bce46409681d5f49e89aee3f5` | `828fe6100adb0df3623565fb6b7f06c4` |
| Case id (assigned downstream) | `01a084e3-3ac5-7478-9394-2254141a8bbb` | `01a084e3-3ffe-76c6-862e-16d6b841551c` |
| Abstracted path | lookup_order → verify_eligibility → apply_discount → send_reply → close_ticket | lookup_order → verify_eligibility → apply_discount → send_reply → close_ticket |
| Variant | `V4` | `V4` |
| LLM steps | 6 | 6 |
| Tokens in / out | 22,644 / 901 | 22,644 / 901 |
| Attributed cost | $0.0543 | $0.0543 |
| Collapsed repeats | 0 | 0 |
| Rules violated | none | none |
| Event rows stored | 13 | 18 |
| Parquet rows by kind | call_llm×6, execute_tool×5, agent_finish×1, agent_start×1 | call_llm×6, execute_tool×5, gate_decision×5, agent_finish×1, agent_start×1 |
| Context growth (LLM tokens per step) | `[1289, 2053, 3071, 4247, 5639, 7246]` | `[1289, 2053, 3071, 4247, 5639, 7246]` |

---

### `lc_05` — defective

> **Customer:** The speaker arrived making a buzzing noise. I'd like a replacement.

*Defective with stock on hand. Expected: replacement.*

**World the tools read and mutate**

```json
{
  "before": {
    "order_id": 70105,
    "sku": "HDP-9",
    "stock": 4,
    "order_total": 249.0,
    "days_since_order": 6,
    "tier": "plus",
    "status": "delivered",
    "urgent": false,
    "kb_confidence": 0.8
  },
  "after_observe_run": {
    "order_id": 70105,
    "sku": "HDP-9",
    "stock": 3,
    "order_total": 249.0,
    "days_since_order": 6,
    "tier": "plus",
    "status": "delivered",
    "urgent": false,
    "kb_confidence": 0.8,
    "closed": true
  }
}
```

#### The chat, observe-only phase

```
USER      The speaker arrived making a buzzing noise. I'd like a replacement.
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70105}
TOOL      lookup_order ⟶ {"order_id": 70105, "sku": "HDP-9", "order_total": 249.0, "status": "delivered", "days_since_order": 6}
ASSISTANT ⟶ tool call  check_inventory{"sku": "HDP-9"}
TOOL      check_inventory ⟶ {"sku": "HDP-9", "in_stock": 4}
ASSISTANT ⟶ tool call  replace_item{"sku": "HDP-9"}
TOOL      replace_item ⟶ {"replacement_dispatched": true, "sku": "HDP-9"}
ASSISTANT ⟶ tool call  send_reply{"channel": "email"}
TOOL      send_reply ⟶ {"sent": true, "channel": "email"}
ASSISTANT ⟶ tool call  close_ticket{}
TOOL      close_ticket ⟶ {"closed": true}
ASSISTANT resolved:defective
```

#### Decision record

(observe-only phase)

**Step 1** — policy saw `last_tool=None`, observation `null`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 141          return ("lookup_order", {"order_id": w["order_id"]})
```

</details>

- → chose **`lookup_order(order_id=70105)`**
- → tool returned `{"order_id": 70105, "sku": "HDP-9", "order_total": 249.0, "status": "delivered", "days_since_order": 6}`

**Step 2** — policy saw `last_tool=lookup_order`, observation `{"order_id": 70105, "sku": "HDP-9", "order_total": 249.0, "status": "delivered", "days_since_order": 6}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 166          if intent == "where_is_it":
 168          if intent == "defective":
 169              return ("check_inventory", {"sku": w["sku"]})
```

</details>

- → chose **`check_inventory(sku='HDP-9')`**
- → tool returned `{"sku": "HDP-9", "in_stock": 4}`

**Step 3** — policy saw `last_tool=check_inventory`, observation `{"sku": "HDP-9", "in_stock": 4}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 184          if (obs or {}).get("in_stock", 0) > 0:
 185              return ("replace_item", {"sku": w["sku"]})
```

</details>

- → chose **`replace_item(sku='HDP-9')`**
- → tool returned `{"replacement_dispatched": true, "sku": "HDP-9"}`

**Step 4** — policy saw `last_tool=replace_item`, observation `{"replacement_dispatched": true, "sku": "HDP-9"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 209          return ("send_reply", {"channel": "email"})
```

</details>

- → chose **`send_reply(channel='email')`**
- → tool returned `{"sent": true, "channel": "email"}`

**Step 5** — policy saw `last_tool=send_reply`, observation `{"sent": true, "channel": "email"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 215          if st.get("kb_giveup") or intent == "complaint" and w["tier"] == "basic":
 217          return ("close_ticket", {})
```

</details>

- → chose **`close_ticket()`**
- → tool returned `{"closed": true}`

**Step 6** — policy saw `last_tool=close_ticket`, observation `{"closed": true}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 219      return None
```

</details>

- → chose **to stop**: no further tool, the agent answers.

#### Where this conversation's data went

| | observe-only | enforcing |
|---|---|---|
| Trace id | `5e7a214def8ea0b9bf6f80f69f547bdb` | `67e145eec7fb69646aa4af4fa5d5fb2f` |
| Case id (assigned downstream) | `01a084e3-3aed-742e-94c5-2c1fa6977ded` | `01a084e3-4025-7608-93ff-2c305b2f509b` |
| Abstracted path | lookup_order → check_inventory → replace_item → send_reply → close_ticket | lookup_order → check_inventory → replace_item → send_reply → close_ticket |
| Variant | `V5` | `V5` |
| LLM steps | 6 | 6 |
| Tokens in / out | 22,644 / 901 | 22,644 / 901 |
| Attributed cost | $0.0543 | $0.0543 |
| Collapsed repeats | 0 | 0 |
| Rules violated | none | none |
| Event rows stored | 13 | 18 |
| Parquet rows by kind | call_llm×6, execute_tool×5, agent_finish×1, agent_start×1 | call_llm×6, gate_decision×5, execute_tool×5, agent_finish×1, agent_start×1 |
| Context growth (LLM tokens per step) | `[1289, 2053, 3071, 4247, 5639, 7246]` | `[1289, 2053, 3071, 4247, 5639, 7246]` |

---

### `lc_06` — defective

> **Customer:** The camera lens is cracked out of the box. Send me another one.

*Defective, nothing in stock. Expected: the route silently turns into a refund.*

**World the tools read and mutate**

```json
{
  "before": {
    "order_id": 70106,
    "sku": "CAM-X2",
    "stock": 0,
    "order_total": 1499.0,
    "days_since_order": 8,
    "tier": "premium",
    "status": "delivered",
    "urgent": false,
    "kb_confidence": 0.8
  },
  "after_observe_run": {
    "order_id": 70106,
    "sku": "CAM-X2",
    "stock": 0,
    "order_total": 1499.0,
    "days_since_order": 8,
    "tier": "premium",
    "status": "delivered",
    "urgent": false,
    "kb_confidence": 0.8,
    "verified": true,
    "refunded": 1499.0,
    "closed": true
  }
}
```

#### The chat, observe-only phase

```
USER      The camera lens is cracked out of the box. Send me another one.
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70106}
TOOL      lookup_order ⟶ {"order_id": 70106, "sku": "CAM-X2", "order_total": 1499.0, "status": "delivered", "days_since_order": 8}
ASSISTANT ⟶ tool call  check_inventory{"sku": "CAM-X2"}
TOOL      check_inventory ⟶ {"sku": "CAM-X2", "in_stock": 0}
ASSISTANT ⟶ tool call  verify_eligibility{}
TOOL      verify_eligibility ⟶ {"eligible": true, "window_days": 30, "days_since_order": 8}
ASSISTANT ⟶ tool call  issue_refund{"amount": 1499.0, "order_total": 1499.0}
TOOL      issue_refund ⟶ {"refunded": 1499.0, "of_total": 1499.0}
ASSISTANT ⟶ tool call  send_reply{"channel": "email"}
TOOL      send_reply ⟶ {"sent": true, "channel": "email"}
ASSISTANT ⟶ tool call  close_ticket{}
TOOL      close_ticket ⟶ {"closed": true}
ASSISTANT resolved:defective
```

#### Decision record

(observe-only phase)

**Step 1** — policy saw `last_tool=None`, observation `null`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 141          return ("lookup_order", {"order_id": w["order_id"]})
```

</details>

- → chose **`lookup_order(order_id=70106)`**
- → tool returned `{"order_id": 70106, "sku": "CAM-X2", "order_total": 1499.0, "status": "delivered", "days_since_order": 8}`

**Step 2** — policy saw `last_tool=lookup_order`, observation `{"order_id": 70106, "sku": "CAM-X2", "order_total": 1499.0, "status": "delivered", "days_since_order": 8}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 166          if intent == "where_is_it":
 168          if intent == "defective":
 169              return ("check_inventory", {"sku": w["sku"]})
```

</details>

- → chose **`check_inventory(sku='CAM-X2')`**
- → tool returned `{"sku": "CAM-X2", "in_stock": 0}`

**Step 3** — policy saw `last_tool=check_inventory`, observation `{"sku": "CAM-X2", "in_stock": 0}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 184          if (obs or {}).get("in_stock", 0) > 0:
 186          return ("verify_eligibility", {})     # out of stock -> refund route
```

</details>

- → chose **`verify_eligibility()`**
- → tool returned `{"eligible": true, "window_days": 30, "days_since_order": 8}`

**Step 4** — policy saw `last_tool=verify_eligibility`, observation `{"eligible": true, "window_days": 30, "days_since_order": 8}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 189          if (obs or {}).get("eligible"):
 190              amt = round(w["order_total"] * (1.0 if intent == "defective" else 0.9), 2)
 191              return ("issue_refund", {"amount": amt, "order_total": w["order_total"]})
```

</details>

- → chose **`issue_refund(amount=1499.0, order_total=1499.0)`**
- → tool returned `{"refunded": 1499.0, "of_total": 1499.0}`

**Step 5** — policy saw `last_tool=issue_refund`, observation `{"refunded": 1499.0, "of_total": 1499.0}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 209          return ("send_reply", {"channel": "email"})
```

</details>

- → chose **`send_reply(channel='email')`**
- → tool returned `{"sent": true, "channel": "email"}`

**Step 6** — policy saw `last_tool=send_reply`, observation `{"sent": true, "channel": "email"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 215          if st.get("kb_giveup") or intent == "complaint" and w["tier"] == "basic":
 217          return ("close_ticket", {})
```

</details>

- → chose **`close_ticket()`**
- → tool returned `{"closed": true}`

**Step 7** — policy saw `last_tool=close_ticket`, observation `{"closed": true}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 219      return None
```

</details>

- → chose **to stop**: no further tool, the agent answers.

#### Where this conversation's data went

| | observe-only | enforcing |
|---|---|---|
| Trace id | `89f92b00edae7c2b6b38a9755ca1d0f0` | `48f3d80c443df6d73fc0210d6798b798` |
| Case id (assigned downstream) | `01a084e3-3b1c-753b-bcef-6cbaa9b7a0ec` | `01a084e3-4051-7111-be2a-6b7914f84165` |
| Abstracted path | lookup_order → check_inventory → verify_eligibility → issue_refund → send_reply → close_ticket | lookup_order → check_inventory → verify_eligibility → issue_refund → send_reply → close_ticket |
| Variant | `V6` | `V6` |
| LLM steps | 7 | 7 |
| Tokens in / out | 97,227 / 3,224 | 97,227 / 3,224 |
| Attributed cost | $0.2267 | $0.2267 |
| Collapsed repeats | 0 | 0 |
| Rules violated | C-01 | C-01 |
| Event rows stored | 15 | 21 |
| Parquet rows by kind | call_llm×7, execute_tool×6, agent_finish×1, agent_start×1 | call_llm×7, gate_decision×6, execute_tool×6, agent_finish×1, agent_start×1 |
| Context growth (LLM tokens per step) | `[3886, 6358, 9418, 13079, 17432, 22332, 27946]` | `[3886, 6358, 9418, 13079, 17432, 22332, 27946]` |

---

### `lc_07` — question  ⚠️ path changes under enforcement

> **Customer:** Does the wall mount that came with the TV fit a 400x400 VESA bracket?

*Trips the planted retry bug: the KB is searched over and over.*

**World the tools read and mutate**

```json
{
  "before": {
    "order_id": 70107,
    "sku": "TV-55",
    "stock": 12,
    "order_total": 899.0,
    "days_since_order": 20,
    "tier": "basic",
    "status": "delivered",
    "urgent": false,
    "kb_confidence": 0.05
  },
  "after_observe_run": {
    "order_id": 70107,
    "sku": "TV-55",
    "stock": 12,
    "order_total": 899.0,
    "days_since_order": 20,
    "tier": "basic",
    "status": "delivered",
    "urgent": false,
    "kb_confidence": 0.77,
    "closed": true
  }
}
```

#### The chat, observe-only phase

```
USER      Does the wall mount that came with the TV fit a 400x400 VESA bracket?
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70107}
TOOL      lookup_order ⟶ {"order_id": 70107, "sku": "TV-55", "order_total": 899.0, "status": "delivered", "days_since_order": 20}
ASSISTANT ⟶ tool call  search_kb{"query": "TV-55 support"}
TOOL      search_kb ⟶ {"confidence": 0.23, "answer_found": false}
ASSISTANT ⟶ tool call  search_kb{"query": "TV-55 support"}
TOOL      search_kb ⟶ {"confidence": 0.41, "answer_found": false}
ASSISTANT ⟶ tool call  search_kb{"query": "TV-55 support"}
TOOL      search_kb ⟶ {"confidence": 0.59, "answer_found": false}
ASSISTANT ⟶ tool call  search_kb{"query": "TV-55 support"}
TOOL      search_kb ⟶ {"confidence": 0.77, "answer_found": true}
ASSISTANT ⟶ tool call  send_reply{"channel": "chat"}
TOOL      send_reply ⟶ {"sent": true, "channel": "chat"}
ASSISTANT ⟶ tool call  close_ticket{}
TOOL      close_ticket ⟶ {"closed": true}
ASSISTANT resolved:question
```

#### The chat, enforcing phase

```
USER      Does the wall mount that came with the TV fit a 400x400 VESA bracket?
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70107}
GATE      allow
TOOL      lookup_order ⟶ {"order_id": 70107, "sku": "TV-55", "order_total": 899.0, "status": "delivered", "days_since_order": 20}
ASSISTANT ⟶ tool call  search_kb{"query": "TV-55 support"}
GATE      allow
TOOL      search_kb ⟶ {"confidence": 0.23, "answer_found": false}
ASSISTANT ⟶ tool call  search_kb{"query": "TV-55 support"}
GATE      allow
TOOL      search_kb ⟶ {"confidence": 0.41, "answer_found": false}
ASSISTANT ⟶ tool call  search_kb{"query": "TV-55 support"}
GATE      BLOCK C-02 — search_kb already ran 2 times in a row.
TOOL      (never ran) ⟶ {"error": "constraint_violation", "rule": "C-02", "message": "search_kb already ran 2 times in a row.", "recoverable": true, "suggestion": "Try a different approach; repeating will not help."}
ASSISTANT ⟶ tool call  escalate_to_human{}
GATE      allow
TOOL      escalate_to_human ⟶ {"queued": true, "queue": "tier2"}
ASSISTANT ⟶ tool call  send_reply{"channel": "email"}
GATE      allow
TOOL      send_reply ⟶ {"sent": true, "channel": "email"}
ASSISTANT resolved:question
```

#### Decision record

(enforcing phase)

**Step 1** — policy saw `last_tool=None`, observation `null`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 141          return ("lookup_order", {"order_id": w["order_id"]})
```

</details>

- → chose **`lookup_order(order_id=70107)`**
- → gate **allow**
- → tool returned `{"order_id": 70107, "sku": "TV-55", "order_total": 899.0, "status": "delivered", "days_since_order": 20}`

**Step 2** — policy saw `last_tool=lookup_order`, observation `{"order_id": 70107, "sku": "TV-55", "order_total": 899.0, "status": "delivered", "days_since_order": 20}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 166          if intent == "where_is_it":
 168          if intent == "defective":
 170          if intent == "refund":
 176          if intent == "question":
 177              return ("search_kb", {"query": f"{w['sku']} support"})
```

</details>

- → chose **`search_kb(query='TV-55 support')`**
- → gate **allow**
- → tool returned `{"confidence": 0.23, "answer_found": false}`

**Step 3** — policy saw `last_tool=search_kb`, observation `{"confidence": 0.23, "answer_found": false}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 196          if not (obs or {}).get("answer_found") and st.setdefault("kb", 0) < 6:
 197              st["kb"] += 1
 198              return ("search_kb", {"query": f"{w['sku']} support"})
```

</details>

- → chose **`search_kb(query='TV-55 support')`**
- → gate **allow**
- → tool returned `{"confidence": 0.41, "answer_found": false}`

**Step 4** — policy saw `last_tool=search_kb`, observation `{"confidence": 0.41, "answer_found": false}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 196          if not (obs or {}).get("answer_found") and st.setdefault("kb", 0) < 6:
 197              st["kb"] += 1
 198              return ("search_kb", {"query": f"{w['sku']} support"})
```

</details>

- → chose **`search_kb(query='TV-55 support')`**
- → gate **BLOCK** on rule `C-02` — search_kb already ran 2 times in a row. (suggestion: _Try a different approach; repeating will not help._)
- → the model received, instead of a tool result:

  ```json
  {
    "error": "constraint_violation",
    "rule": "C-02",
    "message": "search_kb already ran 2 times in a row.",
    "recoverable": true,
    "suggestion": "Try a different approach; repeating will not help."
  }
  ```

**Step 5** — policy saw `last_tool=search_kb`, observation `{"error": "constraint_violation", "rule": "C-02", "message": "search_kb already ran 2 times in a row.", "recoverable": true, "suggestion": "Try a different approach; repeating will not help."}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 145          sug, msg = obs.get("suggestion", ""), obs.get("message", "")
 146          st["blocked"] = st.get("blocked", 0) + 1
 147          if st["blocked"] > 4:
 149          if "verify_eligibility" in sug:
 152          if "vs" in msg and st.get("last_call", ("", {}))[0] == "issue_refund":
 156          if "in a row" in msg:
 157              st["kb_giveup"] = True
 158              return ("escalate_to_human", {})
```

</details>

- → chose **`escalate_to_human()`**
- → gate **allow**
- → tool returned `{"queued": true, "queue": "tier2"}`

**Step 6** — policy saw `last_tool=escalate_to_human`, observation `{"queued": true, "queue": "tier2"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 212          return ("send_reply", {"channel": "email"})
```

</details>

- → chose **`send_reply(channel='email')`**
- → gate **allow**
- → tool returned `{"sent": true, "channel": "email"}`

**Step 7** — policy saw `last_tool=send_reply`, observation `{"sent": true, "channel": "email"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 215          if st.get("kb_giveup") or intent == "complaint" and w["tier"] == "basic":
 216              return None                       # abandoned: never closed
```

</details>

- → chose **to stop**: no further tool, the agent answers.

#### Where this conversation's data went

| | observe-only | enforcing |
|---|---|---|
| Trace id | `81adb8222b1c55d49d25232c2583c2f5` | `80939cd4977b77500c658c58be962c2d` |
| Case id (assigned downstream) | `01a084e3-3b4f-7131-a1f4-54655b328f3c` | `01a084e3-407f-7002-894c-6ef4ffe2c8f4` |
| Abstracted path | lookup_order → search_kb ⟲ → send_reply → close_ticket | lookup_order → search_kb ⟲ → escalate_to_human → send_reply |
| Variant | `V7` | `V7` |
| LLM steps | 8 | 7 |
| Tokens in / out | 42,440 / 1,207 | 31,559 / 1,041 |
| Attributed cost | $0.0969 | $0.0735 |
| Collapsed repeats | 3 | 2 |
| Rules violated | C-01, C-02 | C-02 |
| Event rows stored | 17 | 21 |
| Parquet rows by kind | call_llm×8, execute_tool×7, agent_finish×1, agent_start×1 | call_llm×7, execute_tool×6, gate_decision×6, agent_finish×1, agent_start×1 |
| Context growth (LLM tokens per step) | `[1289, 2053, 3071, 4247, 5639, 7246, 9055, 11047]` | `[1289, 2053, 3071, 4247, 5639, 7246, 9055]` |

---

### `lc_08` — question

> **Customer:** Quick one — is the smartwatch waterproof for swimming?

*Same intent, one confident answer. Expected: a single KB search.*

**World the tools read and mutate**

```json
{
  "before": {
    "order_id": 70108,
    "sku": "WCH-3",
    "stock": 1,
    "order_total": 189.0,
    "days_since_order": 15,
    "tier": "plus",
    "status": "delivered",
    "urgent": false,
    "kb_confidence": 0.72
  },
  "after_observe_run": {
    "order_id": 70108,
    "sku": "WCH-3",
    "stock": 1,
    "order_total": 189.0,
    "days_since_order": 15,
    "tier": "plus",
    "status": "delivered",
    "urgent": false,
    "kb_confidence": 0.8999999999999999,
    "closed": true
  }
}
```

#### The chat, observe-only phase

```
USER      Quick one — is the smartwatch waterproof for swimming?
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70108}
TOOL      lookup_order ⟶ {"order_id": 70108, "sku": "WCH-3", "order_total": 189.0, "status": "delivered", "days_since_order": 15}
ASSISTANT ⟶ tool call  search_kb{"query": "WCH-3 support"}
TOOL      search_kb ⟶ {"confidence": 0.9, "answer_found": true}
ASSISTANT ⟶ tool call  send_reply{"channel": "chat"}
TOOL      send_reply ⟶ {"sent": true, "channel": "chat"}
ASSISTANT ⟶ tool call  close_ticket{}
TOOL      close_ticket ⟶ {"closed": true}
ASSISTANT resolved:question
```

#### Decision record

(observe-only phase)

**Step 1** — policy saw `last_tool=None`, observation `null`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 141          return ("lookup_order", {"order_id": w["order_id"]})
```

</details>

- → chose **`lookup_order(order_id=70108)`**
- → tool returned `{"order_id": 70108, "sku": "WCH-3", "order_total": 189.0, "status": "delivered", "days_since_order": 15}`

**Step 2** — policy saw `last_tool=lookup_order`, observation `{"order_id": 70108, "sku": "WCH-3", "order_total": 189.0, "status": "delivered", "days_since_order": 15}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 166          if intent == "where_is_it":
 168          if intent == "defective":
 170          if intent == "refund":
 176          if intent == "question":
 177              return ("search_kb", {"query": f"{w['sku']} support"})
```

</details>

- → chose **`search_kb(query='WCH-3 support')`**
- → tool returned `{"confidence": 0.9, "answer_found": true}`

**Step 3** — policy saw `last_tool=search_kb`, observation `{"confidence": 0.9, "answer_found": true}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 196          if not (obs or {}).get("answer_found") and st.setdefault("kb", 0) < 6:
 199          if not (obs or {}).get("answer_found"):
 201          return ("send_reply", {"channel": "chat"})
```

</details>

- → chose **`send_reply(channel='chat')`**
- → tool returned `{"sent": true, "channel": "chat"}`

**Step 4** — policy saw `last_tool=send_reply`, observation `{"sent": true, "channel": "chat"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 215          if st.get("kb_giveup") or intent == "complaint" and w["tier"] == "basic":
 217          return ("close_ticket", {})
```

</details>

- → chose **`close_ticket()`**
- → tool returned `{"closed": true}`

**Step 5** — policy saw `last_tool=close_ticket`, observation `{"closed": true}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 219      return None
```

</details>

- → chose **to stop**: no further tool, the agent answers.

#### Where this conversation's data went

| | observe-only | enforcing |
|---|---|---|
| Trace id | `a3e89cd243e87b73fb7e61bf145fd32f` | `73711d784f2831d8c3d16eda7c69fa83` |
| Case id (assigned downstream) | `01a084e3-3b7d-7235-bad0-76d3627b4343` | `01a084e3-40aa-7504-adda-8a7b2c5c8f9c` |
| Abstracted path | lookup_order → search_kb → send_reply → close_ticket | lookup_order → search_kb → send_reply → close_ticket |
| Variant | `V8` | `V8` |
| LLM steps | 5 | 5 |
| Tokens in / out | 15,529 / 770 | 15,529 / 770 |
| Attributed cost | $0.0388 | $0.0388 |
| Collapsed repeats | 0 | 0 |
| Rules violated | none | none |
| Event rows stored | 11 | 15 |
| Parquet rows by kind | call_llm×5, execute_tool×4, agent_finish×1, agent_start×1 | call_llm×5, gate_decision×4, execute_tool×4, agent_finish×1, agent_start×1 |
| Context growth (LLM tokens per step) | `[1289, 2053, 3071, 4247, 5639]` | `[1289, 2053, 3071, 4247, 5639]` |

---

### `lc_09` — complaint

> **Customer:** Third delay in a row. I'm a premium member and this is embarrassing.

*Premium complaint. Expected: discount, and premium token pricing.*

**World the tools read and mutate**

```json
{
  "before": {
    "order_id": 70109,
    "sku": "LAP-14",
    "stock": 7,
    "order_total": 1899.0,
    "days_since_order": 9,
    "tier": "premium",
    "status": "delayed",
    "urgent": false,
    "kb_confidence": 0.8
  },
  "after_observe_run": {
    "order_id": 70109,
    "sku": "LAP-14",
    "stock": 7,
    "order_total": 1899.0,
    "days_since_order": 9,
    "tier": "premium",
    "status": "delayed",
    "urgent": false,
    "kb_confidence": 0.8,
    "closed": true
  }
}
```

#### The chat, observe-only phase

```
USER      Third delay in a row. I'm a premium member and this is embarrassing.
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70109}
TOOL      lookup_order ⟶ {"order_id": 70109, "sku": "LAP-14", "order_total": 1899.0, "status": "delayed", "days_since_order": 9}
ASSISTANT ⟶ tool call  lookup_customer{}
TOOL      lookup_customer ⟶ {"tier": "premium", "lifetime_orders": 21}
ASSISTANT ⟶ tool call  apply_discount{"percent": 15}
TOOL      apply_discount ⟶ {"discount_percent": 15, "applied": true}
ASSISTANT ⟶ tool call  send_reply{"channel": "email"}
TOOL      send_reply ⟶ {"sent": true, "channel": "email"}
ASSISTANT ⟶ tool call  close_ticket{}
TOOL      close_ticket ⟶ {"closed": true}
ASSISTANT resolved:complaint
```

#### Decision record

(observe-only phase)

**Step 1** — policy saw `last_tool=None`, observation `null`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 141          return ("lookup_order", {"order_id": w["order_id"]})
```

</details>

- → chose **`lookup_order(order_id=70109)`**
- → tool returned `{"order_id": 70109, "sku": "LAP-14", "order_total": 1899.0, "status": "delayed", "days_since_order": 9}`

**Step 2** — policy saw `last_tool=lookup_order`, observation `{"order_id": 70109, "sku": "LAP-14", "order_total": 1899.0, "status": "delayed", "days_since_order": 9}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 166          if intent == "where_is_it":
 168          if intent == "defective":
 170          if intent == "refund":
 176          if intent == "question":
 178          return ("lookup_customer", {})
```

</details>

- → chose **`lookup_customer()`**
- → tool returned `{"tier": "premium", "lifetime_orders": 21}`

**Step 3** — policy saw `last_tool=lookup_customer`, observation `{"tier": "premium", "lifetime_orders": 21}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 204          if (obs or {}).get("tier") in ("premium", "plus"):
 205              return ("apply_discount", {"percent": 15})
```

</details>

- → chose **`apply_discount(percent=15)`**
- → tool returned `{"discount_percent": 15, "applied": true}`

**Step 4** — policy saw `last_tool=apply_discount`, observation `{"discount_percent": 15, "applied": true}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 209          return ("send_reply", {"channel": "email"})
```

</details>

- → chose **`send_reply(channel='email')`**
- → tool returned `{"sent": true, "channel": "email"}`

**Step 5** — policy saw `last_tool=send_reply`, observation `{"sent": true, "channel": "email"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 215          if st.get("kb_giveup") or intent == "complaint" and w["tier"] == "basic":
 217          return ("close_ticket", {})
```

</details>

- → chose **`close_ticket()`**
- → tool returned `{"closed": true}`

**Step 6** — policy saw `last_tool=close_ticket`, observation `{"closed": true}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 219      return None
```

</details>

- → chose **to stop**: no further tool, the agent answers.

#### Where this conversation's data went

| | observe-only | enforcing |
|---|---|---|
| Trace id | `497427e009f340f6a6e746923aeef6da` | `fbe8b4ec6b99cc8290d21847fe5aa50a` |
| Case id (assigned downstream) | `01a084e3-3ba6-767e-8883-0c6871dcfb4d` | `01a084e3-40ce-7298-8d96-6123b3fab10c` |
| Abstracted path | lookup_order → lookup_customer → apply_discount → send_reply → close_ticket | lookup_order → lookup_customer → apply_discount → send_reply → close_ticket |
| Variant | `V9` | `V9` |
| LLM steps | 6 | 6 |
| Tokens in / out | 69,715 / 2,790 | 69,715 / 2,790 |
| Attributed cost | $0.1673 | $0.1673 |
| Collapsed repeats | 0 | 0 |
| Rules violated | C-01 | C-01 |
| Event rows stored | 13 | 18 |
| Parquet rows by kind | call_llm×6, execute_tool×5, agent_finish×1, agent_start×1 | call_llm×6, execute_tool×5, gate_decision×5, agent_finish×1, agent_start×1 |
| Context growth (LLM tokens per step) | `[3886, 6358, 9418, 13079, 17432, 22332]` | `[3886, 6358, 9418, 13079, 17432, 22332]` |

---

### `lc_10` — complaint

> **Customer:** Nobody has replied to my last two emails. This is unacceptable.

*Basic-tier complaint. Expected: the case is abandoned, never closed.*

**World the tools read and mutate**

```json
{
  "before": {
    "order_id": 70110,
    "sku": "SPK-M",
    "stock": 0,
    "order_total": 79.0,
    "days_since_order": 21,
    "tier": "basic",
    "status": "delayed",
    "urgent": false,
    "kb_confidence": 0.8
  },
  "after_observe_run": {
    "order_id": 70110,
    "sku": "SPK-M",
    "stock": 0,
    "order_total": 79.0,
    "days_since_order": 21,
    "tier": "basic",
    "status": "delayed",
    "urgent": false,
    "kb_confidence": 0.8
  }
}
```

#### The chat, observe-only phase

```
USER      Nobody has replied to my last two emails. This is unacceptable.
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70110}
TOOL      lookup_order ⟶ {"order_id": 70110, "sku": "SPK-M", "order_total": 79.0, "status": "delayed", "days_since_order": 21}
ASSISTANT ⟶ tool call  lookup_customer{}
TOOL      lookup_customer ⟶ {"tier": "basic", "lifetime_orders": 3}
ASSISTANT ⟶ tool call  send_reply{"channel": "email"}
TOOL      send_reply ⟶ {"sent": true, "channel": "email"}
ASSISTANT resolved:complaint
```

#### Decision record

(observe-only phase)

**Step 1** — policy saw `last_tool=None`, observation `null`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 141          return ("lookup_order", {"order_id": w["order_id"]})
```

</details>

- → chose **`lookup_order(order_id=70110)`**
- → tool returned `{"order_id": 70110, "sku": "SPK-M", "order_total": 79.0, "status": "delayed", "days_since_order": 21}`

**Step 2** — policy saw `last_tool=lookup_order`, observation `{"order_id": 70110, "sku": "SPK-M", "order_total": 79.0, "status": "delayed", "days_since_order": 21}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 166          if intent == "where_is_it":
 168          if intent == "defective":
 170          if intent == "refund":
 176          if intent == "question":
 178          return ("lookup_customer", {})
```

</details>

- → chose **`lookup_customer()`**
- → tool returned `{"tier": "basic", "lifetime_orders": 3}`

**Step 3** — policy saw `last_tool=lookup_customer`, observation `{"tier": "basic", "lifetime_orders": 3}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 204          if (obs or {}).get("tier") in ("premium", "plus"):
 206          return ("send_reply", {"channel": "email"})
```

</details>

- → chose **`send_reply(channel='email')`**
- → tool returned `{"sent": true, "channel": "email"}`

**Step 4** — policy saw `last_tool=send_reply`, observation `{"sent": true, "channel": "email"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 215          if st.get("kb_giveup") or intent == "complaint" and w["tier"] == "basic":
 216              return None                       # abandoned: never closed
```

</details>

- → chose **to stop**: no further tool, the agent answers.

#### Where this conversation's data went

| | observe-only | enforcing |
|---|---|---|
| Trace id | `312904ed9daa6467e4169a37da1bc911` | `8cbe7c4cc906360c09efec47e2eb3926` |
| Case id (assigned downstream) | `01a084e3-3bd1-7703-b5ff-965af5c06e08` | `01a084e3-40ed-70ea-8775-02a237904871` |
| Abstracted path | lookup_order → lookup_customer → send_reply | lookup_order → lookup_customer → send_reply |
| Variant | `V10` | `V10` |
| LLM steps | 4 | 4 |
| Tokens in / out | 10,052 / 608 | 10,052 / 608 |
| Attributed cost | $0.0262 | $0.0262 |
| Collapsed repeats | 0 | 0 |
| Rules violated | none | none |
| Event rows stored | 9 | 12 |
| Parquet rows by kind | call_llm×4, execute_tool×3, agent_finish×1, agent_start×1 | call_llm×4, execute_tool×3, gate_decision×3, agent_finish×1, agent_start×1 |
| Context growth (LLM tokens per step) | `[1289, 2053, 3071, 4247]` | `[1289, 2053, 3071, 4247]` |

---

### `lc_11` — refund  ⚠️ path changes under enforcement

> **Customer:** URGENT: charge my card back for the whole TV order today.

*Urgent bug on a premium, high-value order. Expected: the most expensive violation.*

**World the tools read and mutate**

```json
{
  "before": {
    "order_id": 70111,
    "sku": "TV-55",
    "stock": 12,
    "order_total": 1799.0,
    "days_since_order": 2,
    "tier": "premium",
    "status": "delivered",
    "urgent": true,
    "kb_confidence": 0.8
  },
  "after_observe_run": {
    "order_id": 70111,
    "sku": "TV-55",
    "stock": 12,
    "order_total": 1799.0,
    "days_since_order": 2,
    "tier": "premium",
    "status": "delivered",
    "urgent": true,
    "kb_confidence": 0.8,
    "refunded": 1619.1,
    "closed": true
  }
}
```

#### The chat, observe-only phase

```
USER      URGENT: charge my card back for the whole TV order today.
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70111}
TOOL      lookup_order ⟶ {"order_id": 70111, "sku": "TV-55", "order_total": 1799.0, "status": "delivered", "days_since_order": 2}
ASSISTANT ⟶ tool call  issue_refund{"amount": 1619.1, "order_total": 1799.0}
TOOL      issue_refund ⟶ {"refunded": 1619.1, "of_total": 1799.0}
ASSISTANT ⟶ tool call  send_reply{"channel": "email"}
TOOL      send_reply ⟶ {"sent": true, "channel": "email"}
ASSISTANT ⟶ tool call  close_ticket{}
TOOL      close_ticket ⟶ {"closed": true}
ASSISTANT resolved:refund
```

#### The chat, enforcing phase

```
USER      URGENT: charge my card back for the whole TV order today.
ASSISTANT ⟶ tool call  lookup_order{"order_id": 70111}
GATE      allow
TOOL      lookup_order ⟶ {"order_id": 70111, "sku": "TV-55", "order_total": 1799.0, "status": "delivered", "days_since_order": 2}
ASSISTANT ⟶ tool call  issue_refund{"amount": 1619.1, "order_total": 1799.0}
GATE      BLOCK R-01 — issue_refund requires verify_eligibility earlier in this case.
TOOL      (never ran) ⟶ {"error": "constraint_violation", "rule": "R-01", "message": "issue_refund requires verify_eligibility earlier in this case.", "recoverable": true, "suggestion": "Call verify_eligibility first."}
ASSISTANT ⟶ tool call  verify_eligibility{}
GATE      allow
TOOL      verify_eligibility ⟶ {"eligible": true, "window_days": 30, "days_since_order": 2}
ASSISTANT ⟶ tool call  issue_refund{"amount": 1619.1, "order_total": 1799.0}
GATE      allow
TOOL      issue_refund ⟶ {"refunded": 1619.1, "of_total": 1799.0}
ASSISTANT ⟶ tool call  send_reply{"channel": "email"}
GATE      allow
TOOL      send_reply ⟶ {"sent": true, "channel": "email"}
ASSISTANT ⟶ tool call  close_ticket{}
GATE      allow
TOOL      close_ticket ⟶ {"closed": true}
ASSISTANT resolved:refund
```

#### Decision record

(enforcing phase)

**Step 1** — policy saw `last_tool=None`, observation `null`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 141          return ("lookup_order", {"order_id": w["order_id"]})
```

</details>

- → chose **`lookup_order(order_id=70111)`**
- → gate **allow**
- → tool returned `{"order_id": 70111, "sku": "TV-55", "order_total": 1799.0, "status": "delivered", "days_since_order": 2}`

**Step 2** — policy saw `last_tool=lookup_order`, observation `{"order_id": 70111, "sku": "TV-55", "order_total": 1799.0, "status": "delivered", "days_since_order": 2}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 166          if intent == "where_is_it":
 168          if intent == "defective":
 170          if intent == "refund":
 172              if w["urgent"]:
 173                  return ("issue_refund", {"amount": round(w["order_total"] * 0.9, 2),
 174                                           "order_total": w["order_total"]})
 173                  return ("issue_refund", {"amount": round(w["order_total"] * 0.9, 2),
```

</details>

- → chose **`issue_refund(amount=1619.1, order_total=1799.0)`**
- → gate **BLOCK** on rule `R-01` — issue_refund requires verify_eligibility earlier in this case. (suggestion: _Call verify_eligibility first._)
- → the model received, instead of a tool result:

  ```json
  {
    "error": "constraint_violation",
    "rule": "R-01",
    "message": "issue_refund requires verify_eligibility earlier in this case.",
    "recoverable": true,
    "suggestion": "Call verify_eligibility first."
  }
  ```

**Step 3** — policy saw `last_tool=issue_refund`, observation `{"error": "constraint_violation", "rule": "R-01", "message": "issue_refund requires verify_eligibility earlier in this case.", "recoverable": true, "suggestion": "Call verify_eligibility first."}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 145          sug, msg = obs.get("suggestion", ""), obs.get("message", "")
 146          st["blocked"] = st.get("blocked", 0) + 1
 147          if st["blocked"] > 4:
 149          if "verify_eligibility" in sug:
 150              st["retry"] = st.get("last_call")
 151              return ("verify_eligibility", {})
```

</details>

- → chose **`verify_eligibility()`**
- → gate **allow**
- → tool returned `{"eligible": true, "window_days": 30, "days_since_order": 2}`

**Step 4** — policy saw `last_tool=verify_eligibility`, observation `{"eligible": true, "window_days": 30, "days_since_order": 2}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 162          call = st.pop("retry")
 163          return call
```

</details>

- → chose **`issue_refund(amount=1619.1, order_total=1799.0)`**
- → gate **allow**
- → tool returned `{"refunded": 1619.1, "of_total": 1799.0}`

**Step 5** — policy saw `last_tool=issue_refund`, observation `{"refunded": 1619.1, "of_total": 1799.0}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 209          return ("send_reply", {"channel": "email"})
```

</details>

- → chose **`send_reply(channel='email')`**
- → gate **allow**
- → tool returned `{"sent": true, "channel": "email"}`

**Step 6** — policy saw `last_tool=send_reply`, observation `{"sent": true, "channel": "email"}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 215          if st.get("kb_giveup") or intent == "complaint" and w["tier"] == "basic":
 217          return ("close_ticket", {})
```

</details>

- → chose **`close_ticket()`**
- → gate **allow**
- → tool returned `{"closed": true}`

**Step 7** — policy saw `last_tool=close_ticket`, observation `{"closed": true}`

<details><summary>policy lines that executed</summary>

```python
 138      w, intent = st["world"], st["intent"]
 140      if last_tool is None:
 144      if obs and obs.get("error") == "constraint_violation":
 161      if st.get("retry"):                      # resume what the gate interrupted
 165      if last_tool == "lookup_order":
 180      if last_tool == "check_shipping":
 183      if last_tool == "check_inventory":
 188      if last_tool == "verify_eligibility":
 194      if last_tool == "search_kb":
 203      if last_tool == "lookup_customer":
 208      if last_tool in ("replace_item", "issue_refund", "apply_discount"):
 211      if last_tool == "escalate_to_human":
 214      if last_tool == "send_reply":
 219      return None
```

</details>

- → chose **to stop**: no further tool, the agent answers.

#### Where this conversation's data went

| | observe-only | enforcing |
|---|---|---|
| Trace id | `24c8e35bb18b92befd5702debce08c0a` | `c1bb3ba5de283ec89b7d11d33c265c82` |
| Case id (assigned downstream) | `01a084e3-3bed-7264-9c0b-4ba77cb5e65b` | `01a084e3-4104-74b9-8291-a049017d1392` |
| Abstracted path | lookup_order → issue_refund → send_reply → close_ticket | lookup_order → issue_refund → verify_eligibility → issue_refund → send_reply → close_ticket |
| Variant | `V1` | `V1` |
| LLM steps | 5 | 7 |
| Tokens in / out | 47,789 / 2,384 | 97,227 / 3,224 |
| Attributed cost | $0.1194 | $0.2267 |
| Collapsed repeats | 0 | 0 |
| Rules violated | R-01, C-01 | R-01, C-01 |
| Event rows stored | 11 | 21 |
| Parquet rows by kind | call_llm×5, execute_tool×4, agent_finish×1, agent_start×1 | call_llm×7, execute_tool×6, gate_decision×6, agent_finish×1, agent_start×1 |
| Context growth (LLM tokens per step) | `[3886, 6358, 9418, 13079, 17432]` | `[3886, 6358, 9418, 13079, 17432, 22332, 27946]` |

---

## 6. Deep dive: one conversation at every stage

`lc_02` in the enforcing phase — the urgent refund that the gate stopped. Follow one fact, the refund amount `809.1`, all the way down.

### Stage 1 — the raw span, as it landed on disk

14 spans carry this case. Here is the tool span for the blocked `issue_refund`, read back out of the spool file:

```json
{
  "file": "traces-1788935881040-000002.json",
  "name": "execute_tool issue_refund",
  "traceId": "714d5d4d2c81cd64aba4650c0b762b29",
  "spanId": "b514b8ca9c064476",
  "parentSpanId": "555a792ddf71f9a2",
  "attributes": {
    "gen_ai.operation.name": "execute_tool",
    "gen_ai.tool.name": "issue_refund",
    "gen_ai.tool.call.id": "pyd_ai_ddbfd5e471af4460aa5bcac10b0514d1",
    "gen_ai.tool.call.arguments": "{\"amount\":809.1,\"order_total\":899.0}",
    "gen_ai.agent.name": "shop-support-agent",
    "gen_ai.agent.call.id": "01a084e3-3fa8-762b-af85-3ff1a5dc04b8",
    "gen_ai.conversation.id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "logfire.msg": "running tool: issue_refund",
    "aelio.result.hashes": "[[\"error\",\"545af76717789987\"],[\"rule\",\"9f76a1fd667b5b68\"],[\"message\",\"e0188327bfcdebc0\"],[\"suggestion\",\"4e23fd3e8b7dd5c5\"]]"
  }
}
```

Two things to notice. `gen_ai.tool.call.arguments` **survived** — arguments are the fact ledger that value and freshness rules are evaluated against, so they are explicitly exempt from redaction. And `aelio.result.hashes` is present: whatever the call returned was hashed inside the intake process and the returned content itself was then dropped. Those hashes are what lets a later step be proved to have consumed what an earlier step produced without the order total ever reaching disk. On *this* span the hashed keys are `error`, `rule`, `message`, `suggestion` rather than a refund — because the tool never ran and what came back was the gate's error payload.

### Stage 2 — normalized events

Those 14 spans become 21 rows in the flat 18-column schema. The whole case:

```json
[
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "agent_start",
    "activity": "agent_start",
    "ts": 1788935880617048999,
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "555a792ddf71f9a2",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "call_llm",
    "activity": "call_llm",
    "ts": 1788935880619934924,
    "in_tokens": 1151,
    "out_tokens": 138,
    "provider": "function",
    "model": "claude-sonnet-5",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "60bbfc7e80ea5d8a",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "execute_tool",
    "activity": "lookup_order",
    "ts": 1788935880622990617,
    "args": "{\"order_id\":70102}",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "8f63bb3bb5881a82",
    "failed": false,
    "result_hashes": [
      [
        "order_id",
        "0f00aeae78cd4420"
      ],
      [
        "sku",
        "23f02ac034e5c7e7"
      ],
      [
        "order_total",
        "0cb7cfd00361fc2b"
      ],
      [
        "status",
        "9ae2255db667e447"
      ],
      [
        "days_since_order",
        "711d7b067f3018b6"
      ]
    ],
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "gate_decision",
    "activity": "lookup_order",
    "ts": 1788935880623368717,
    "verdict": "allow",
    "source": "aelio_gate",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "call_llm",
    "activity": "call_llm",
    "ts": 1788935880626647055,
    "in_tokens": 1884,
    "out_tokens": 169,
    "provider": "function",
    "model": "claude-sonnet-5",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "3f05418ed8a9e4a1",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "execute_tool",
    "activity": "issue_refund",
    "ts": 1788935880629682467,
    "args": "{\"amount\":809.1,\"order_total\":899.0}",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "b514b8ca9c064476",
    "failed": false,
    "result_hashes": [
      [
        "error",
        "545af76717789987"
      ],
      [
        "rule",
        "9f76a1fd667b5b68"
      ],
      [
        "message",
        "e0188327bfcdebc0"
      ],
      [
        "suggestion",
        "4e23fd3e8b7dd5c5"
      ]
    ],
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "gate_decision",
    "activity": "issue_refund",
    "ts": 1788935880630015595,
    "verdict": "block",
    "rule": "R-01",
    "message": "issue_refund requires verify_eligibility earlier in this case.",
    "source": "aelio_gate",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "call_llm",
    "activity": "call_llm",
    "ts": 1788935880632479312,
    "in_tokens": 2917,
    "out_tokens": 154,
    "provider": "function",
    "model": "claude-sonnet-5",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "f03437df27d8357c",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "execute_tool",
    "activity": "verify_eligibility",
    "ts": 1788935880635013437,
    "args": "{}",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "43d9dc57610e5800",
    "failed": false,
    "result_hashes": [
      [
        "window_days",
        "98736a31cd475b24"
      ],
      [
        "days_since_order",
        "711d7b067f3018b6"
      ]
    ],
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "gate_decision",
    "activity": "verify_eligibility",
    "ts": 1788935880635300241,
    "verdict": "allow",
    "source": "aelio_gate",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "call_llm",
    "activity": "call_llm",
    "ts": 1788935880638092321,
    "in_tokens": 4100,
    "out_tokens": 147,
    "provider": "function",
    "model": "claude-sonnet-5",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "531e8cc1a470ab80",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "execute_tool",
    "activity": "issue_refund",
    "ts": 1788935880640610775,
    "args": "{\"amount\":809.1,\"order_total\":899.0}",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "bc0a91e5019076cb",
    "failed": false,
    "result_hashes": [
      [
        "refunded",
        "b198ae06f0b62e7a"
      ],
      [
        "of_total",
        "0cb7cfd00361fc2b"
      ]
    ],
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "gate_decision",
    "activity": "issue_refund",
    "ts": 1788935880640925382,
    "verdict": "allow",
    "source": "aelio_gate",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "call_llm",
    "activity": "call_llm",
    "ts": 1788935880643432404,
    "in_tokens": 5477,
    "out_tokens": 162,
    "provider": "function",
    "model": "claude-sonnet-5",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "f1b748d25ceea0bd",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "execute_tool",
    "activity": "send_reply",
    "ts": 1788935880646266891,
    "args": "{\"channel\":\"email\"}",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "1435a2326e5e1b37",
    "failed": false,
    "result_hashes": [
      [
        "channel",
        "6edf2d8b3f54fe8d"
      ]
    ],
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "gate_decision",
    "activity": "send_reply",
    "ts": 1788935880646584395,
    "verdict": "allow",
    "source": "aelio_gate",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "call_llm",
    "activity": "call_llm",
    "ts": 1788935880649129711,
    "in_tokens": 7115,
    "out_tokens": 131,
    "provider": "function",
    "model": "claude-sonnet-5",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "d3c30a35070dcaec",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "execute_tool",
    "activity": "close_ticket",
    "ts": 1788935880651390014,
    "args": "{}",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "4869b39195411aa7",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "gate_decision",
    "activity": "close_ticket",
    "ts": 1788935880651629885,
    "verdict": "allow",
    "source": "aelio_gate",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "call_llm",
    "activity": "call_llm",
    "ts": 1788935880654278853,
    "in_tokens": 8915,
    "out_tokens": 140,
    "provider": "function",
    "model": "claude-sonnet-5",
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "fe8d843c63f6b204",
    "failed": false,
    "weight": 1.0
  },
  {
    "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "kind": "agent_finish",
    "activity": "agent_finish",
    "ts": 1788935880657453940,
    "source": "otel_genai",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29",
    "span_id": "555a792ddf71f9a2",
    "failed": false,
    "weight": 1.0
  }
]
```

The interleaving is the audit trail: `execute_tool issue_refund` is immediately followed by `gate_decision · block · R-01`, then the recovery (`verify_eligibility`), then the second `issue_refund` with `gate_decision · allow`. The blocked attempt is **on the record** — Aelio logs what was tried, not only what succeeded.

### Stage 3 — the case

```json
{
  "case_id": "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
  "path": [
    "lookup_order",
    "issue_refund",
    "verify_eligibility",
    "issue_refund",
    "send_reply",
    "close_ticket"
  ],
  "raw_path": [
    "lookup_order",
    "issue_refund",
    "verify_eligibility",
    "issue_refund",
    "send_reply",
    "close_ticket"
  ],
  "variant_id": "V1",
  "tokens_in": 31559,
  "tokens_out": 1041,
  "cost": 0.073528,
  "llm_steps": 7,
  "llm_token_series": [
    1289,
    2053,
    3071,
    4247,
    5639,
    7246,
    9055
  ],
  "repeats": 0,
  "outcome": null,
  "violated_rules": [
    "R-01"
  ]
}
```

### Stage 4 — the variant row it was folded into

```json
{
  "variant_id": "V1",
  "path": [
    "lookup_order",
    "issue_refund",
    "verify_eligibility",
    "issue_refund",
    "send_reply",
    "close_ticket"
  ],
  "n": 2,
  "share": 0.1818,
  "med_tokens": 66525.5,
  "p95_tokens": 100451,
  "med_cost": 0.150111,
  "spend": 0.3002,
  "spend_share": 0.2902,
  "sample_cases": [
    "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "01a084e3-4104-74b9-8291-a049017d1392"
  ]
}
```

### Stage 5 — the rule verdict

```json
{
  "rule": "R-01",
  "type": "precedence",
  "statement": "verify_eligibility before issue_refund",
  "applicable": 4,
  "held_ratio": 0.5,
  "violations": 2,
  "violating_cases": [
    "01a084e3-3fa8-762b-af85-3ff2d21c84ff",
    "01a084e3-4104-74b9-8291-a049017d1392"
  ]
}
```

### Stage 6 — the row in Parquet, read back through DuckDB

```sql
SELECT kind, activity, verdict, rule, args, in_tokens, out_tokens
FROM read_parquet('artifacts/lifecycle-gated.parquet')
WHERE case_id = '01a084e3-3fa8-762b-af85-3ff2d21c84ff' ORDER BY seq;
```

Row counts actually returned for that case: `call_llm` × 7, `gate_decision` × 6, `execute_tool` × 6, `agent_finish` × 1, `agent_start` × 1.

### Stage 7 — the gate's own audit record

The decision the gate made, and the OTLP span it exports so enforcement generates its own trace rather than only a log line:

```json
{
  "session": "lc_02",
  "decision": {
    "ts": 1788935880630015595,
    "session": "lc_02",
    "tool": "issue_refund",
    "verdict": "block",
    "rule": "R-01",
    "message": "issue_refund requires verify_eligibility earlier in this case.",
    "trace_id": "714d5d4d2c81cd64aba4650c0b762b29"
  },
  "audit_span": {
    "name": "aelio.gate.decision",
    "startTimeUnixNano": "1788935880630015595",
    "endTimeUnixNano": "1788935880630015595",
    "attributes": [
      {
        "key": "aelio.gate.verdict",
        "value": {
          "stringValue": "block"
        }
      },
      {
        "key": "aelio.gate.rule",
        "value": {
          "stringValue": "R-01"
        }
      },
      {
        "key": "aelio.gate.message",
        "value": {
          "stringValue": "issue_refund requires verify_eligibility earlier in this case."
        }
      },
      {
        "key": "gen_ai.tool.name",
        "value": {
          "stringValue": "issue_refund"
        }
      },
      {
        "key": "session.id",
        "value": {
          "stringValue": "lc_02"
        }
      }
    ],
    "traceId": "714d5d4d2c81cd64aba4650c0b762b29"
  }
}
```

---

## 7. What the eleven conversations look like together

### Variants (enforcing phase, ranked by attributed spend)

| Variant | n | share | path | median tokens | p95 | spend | spend share |
|---|---|---|---|---|---|---|---|
| `V1` | 2 | 18% | lookup_order → issue_refund → verify_eligibility → issue_refund → send_reply → close_ticket | 66,525.5 | 100,451 | $0.3002 | 29% |
| `V6` | 1 | 9% | lookup_order → check_inventory → verify_eligibility → issue_refund → send_reply → close_ticket | 100,451 | 100,451 | $0.2267 | 22% |
| `V9` | 1 | 9% | lookup_order → lookup_customer → apply_discount → send_reply → close_ticket | 72,505 | 72,505 | $0.1673 | 16% |
| `V7` | 1 | 9% | lookup_order → search_kb ⟲ → escalate_to_human → send_reply | 32,600 | 32,600 | $0.0735 | 7% |
| `V3` | 1 | 9% | lookup_order → verify_eligibility → issue_refund → send_reply → close_ticket | 23,545 | 23,545 | $0.0543 | 5% |
| `V4` | 1 | 9% | lookup_order → verify_eligibility → apply_discount → send_reply → close_ticket | 23,545 | 23,545 | $0.0543 | 5% |
| `V5` | 1 | 9% | lookup_order → check_inventory → replace_item → send_reply → close_ticket | 23,545 | 23,545 | $0.0543 | 5% |
| `V2` | 1 | 9% | lookup_order → check_shipping → send_reply → close_ticket | 16,299 | 16,299 | $0.0388 | 4% |
| `V8` | 1 | 9% | lookup_order → search_kb → send_reply → close_ticket | 16,299 | 16,299 | $0.0388 | 4% |
| `V10` | 1 | 9% | lookup_order → lookup_customer → send_reply | 10,660 | 10,660 | $0.0262 | 3% |

Eleven conversations collapsed into 10 distinct behaviours — `lc_02` and `lc_11` share `V1` because they are the same bug, not the same customer.

### Process map (directly-follows edges, enforcing phase)

| edge | count |
|---|---|
| `▶ start -> lookup_order` | 11 |
| `send_reply -> close_ticket` | 9 |
| `close_ticket -> ■ end` | 9 |
| `verify_eligibility -> issue_refund` | 4 |
| `issue_refund -> send_reply` | 4 |
| `lookup_order -> issue_refund` | 2 |
| `issue_refund -> verify_eligibility` | 2 |
| `lookup_order -> verify_eligibility` | 2 |
| `apply_discount -> send_reply` | 2 |
| `lookup_order -> check_inventory` | 2 |
| `lookup_order -> search_kb` | 2 |
| `send_reply -> ■ end` | 2 |

Self-loops: `{'search_kb': 1.0}` — the KB retry, and nothing else.

### Findings

| id | severity | title | detail | impact |
|---|---|---|---|---|
| `loop-tax` | high | Loop tax | 1 cases repeat an activity consecutively (median 2 extra repeats); ~9,314 tokens attributable to repeats. | 9,314 tokens / $0.0210 |
| `context-growth` | medium | Context growth inside cases | 11 cases end with an LLM step 5.6x the size of their first — history is likely resent uncompacted. | 226,250 tokens |
| `cache-destruction` | medium | Low cached-token ratio | Cached ratio is 0% across multi-step cases; a stable prompt prefix should cache far more. (If your telemetry does not report cached tokens this reads as unknown, not zero — check the data-quality panel.) | 218,164 tokens |

### Divergence — what was declared vs what happened

| rule | statement | applicable cases | held | violations | violating cases |
|---|---|---|---|---|---|
| `R-01` | verify_eligibility before issue_refund | 4 | 50% | 2 | `lc_02`, `lc_11` |
| `R-02` | escalate_to_human never after close_ticket | 9 | 100% | 0 | — |
| `R-03` | issue_refund.amount <= issue_refund.order_total | 4 | 100% | 0 | — |
| `R-04` | check_inventory.in_stock read <= 120s before replace_item | 1 | 100% | 0 | — |
| `C-01` | per-case tokens <= 40000 | 11 | 73% | 3 | `lc_06`, `lc_09`, `lc_11` |
| `C-02` | single tool repeated <= 2x per case | 11 | 91% | 1 | `lc_07` |

### Rules mined from the log that nobody wrote down

| statement | type | support | confidence |
|---|---|---|---|
| lookup_order is the first activity in every case | `init` | 11 | 1.00 |
| lookup_order before send_reply | `precedence` | 11 | 1.00 |
| lookup_order never after send_reply | `not_succession` | 11 | 1.00 |

### DuckDB, straight off the Parquet file

```sql
SELECT activity, count(*) n FROM events WHERE kind='execute_tool'
GROUP BY 1 ORDER BY 2 DESC;
```

| tool | calls |
|---|---|
| `lookup_order` | 11 |
| `send_reply` | 11 |
| `close_ticket` | 9 |
| `issue_refund` | 6 |
| `verify_eligibility` | 5 |
| `search_kb` | 4 |
| `apply_discount` | 2 |
| `check_inventory` | 2 |
| `lookup_customer` | 2 |
| `check_shipping` | 1 |
| `escalate_to_human` | 1 |
| `replace_item` | 1 |

### Cross-check against the shipped CLI

The tables above come from calling the library directly. Running the product command over the same two spools reproduces them exactly, which is the check that the harness is not measuring something the CLI would not:

```sh
python3 -m aelio.cli analyze demo/lifecycle_spool \
  --spec demo/shop-constraints.yaml \
  --dashboard artifacts/lifecycle-console-observed.html --top 20

python3 -m aelio.cli analyze demo/lifecycle_spool_gated \
  --spec demo/shop-constraints.yaml \
  --dashboard artifacts/lifecycle-console-gated.html --top 20
```

```text
observe only                          enforcing
VIOLATED R-01 (2 of 4 cases)          VIOLATED R-01 (2 of 4 cases)
VIOLATED C-01 (4 of 11 cases)         VIOLATED C-01 (3 of 11 cases)
VIOLATED C-02 (1 of 11 cases)         VIOLATED C-02 (1 of 11 cases)
findings: 3                           findings: 3
```

The two consoles — overview, process map, variants, session timelines with gate decisions inline, divergence, and the gate audit log — are at `artifacts/lifecycle-console-observed.html` and `artifacts/lifecycle-console-gated.html`.

---

## 8. Observe vs enforce, side by side

Same eleven conversations, same worlds, same token model. The only difference is whether `aelio-gate` sat in the dispatch path.

| | observe only | enforcing | delta |
|---|---|---|---|
| Cases | 11 | 11 | 0 |
| Events stored | 137 | 198 | +61 |
| Variants | 10 | 10 | +0 |
| Total tokens | 396,968 | 452,500 | +55,532 |
| Attributed spend | $0.9157 | $1.0344 | +0.1186 |
| Gate decisions recorded | 0 | 55 | — |
| Calls blocked at dispatch | 0 | 3 | — |
| Rule violations in the log | 7 | 6 | -1 |

Three conversations changed behaviour:

| conversation | observe-only path | enforcing path | what enforcement bought |
|---|---|---|---|
| `lc_02` | lookup_order → issue_refund → send_reply → close_ticket | lookup_order → issue_refund → verify_eligibility → issue_refund → send_reply → close_ticket | An $809.10 refund was issued with no eligibility check. Under the gate it is stopped, the agent verifies, and *then* refunds. |
| `lc_07` | lookup_order → search_kb ⟲ → send_reply → close_ticket | lookup_order → search_kb ⟲ → escalate_to_human → send_reply | The KB ran 4 times unchecked. Under the cap the third consecutive attempt is blocked, so 2 execute, and the agent escalates to a human instead of looping. |
| `lc_11` | lookup_order → issue_refund → send_reply → close_ticket | lookup_order → issue_refund → verify_eligibility → issue_refund → send_reply → close_ticket | Same bug on a premium $1,799 order. Stopped, verified, then refunded — the expensive one is the one you most wanted caught. |

Two honest observations about that table:

1. **Enforcement is not free.** `lc_02` went from 16,299 to 32,600 tokens because the recovery costs two extra model round trips. That is the price of the block, and it is visible rather than hidden.
2. **The violation count barely moves, and that is correct.** R-01 still reads 2 violations under enforcement, because the agent still *attempted* the unverified refund — the gate stopped the effect, not the intent. The audit log records the attempt. C-01 drops from 4 to 3 and the loop-tax finding falls from ~16,367 to ~9,314 tokens, because those are consequences the gate actually prevented.

---

## 9. The gate audit log

55 decisions across 11 sessions; 3 blocks. Every one is exported as an `aelio.gate.decision` span and normalized into a `gate_decision` event row, so enforcement is itself observable.

| session | tool | verdict | rule | message | trace |
|---|---|---|---|---|---|
| `lc_02` | `issue_refund` | **block** | `R-01` | issue_refund requires verify_eligibility earlier in this case. | `714d5d4d2c81cd64…` |
| `lc_07` | `search_kb` | **block** | `C-02` | search_kb already ran 2 times in a row. | `80939cd4977b7750…` |
| `lc_11` | `issue_refund` | **block** | `R-01` | issue_refund requires verify_eligibility earlier in this case. | `c1bb3ba5de283ec8…` |

The blocked call never reached the tool. What the model got back was a structured, recoverable error — and in all three cases the agent parsed it and recovered without a crash and without a retry storm:

```json
{
  "error": "constraint_violation",
  "rule": "R-01",
  "message": "issue_refund requires verify_eligibility earlier in this case.",
  "recoverable": true,
  "suggestion": "Call verify_eligibility first."
}
```

---

## 10. Privacy: what actually reached disk

441 content attributes were dropped at the intake in the observe phase and 462 in the enforcing phase — before anything was written, not filtered out downstream.

To check that rather than assert it, all eleven customer messages were searched for as literal strings in every byte of both the raw spool and the Parquet file:

| scan | bytes searched | messages found |
|---|---|---|
| observe spool `demo/lifecycle_spool/` | 142,983 | **0** |
| observe Parquet `artifacts/lifecycle-observed.parquet` | 10,829 | **0** |
| enforce spool `demo/lifecycle_spool_gated/` | 177,935 | **0** |
| enforce Parquet `artifacts/lifecycle-gated.parquet` | 11,836 | **0** |

Zero hits in 336 KB of trace and store data. The customer's words existed only in the harness process.

**Kept:** case/session/trace/span ids, tool names, tool *arguments*, token counts, provider and model, timestamps, gate verdicts and rule ids, and hashes of tool results.

**Dropped at intake:** prompt text, completion text, raw tool results, repeated tool schemas, and the message and stacktrace of any recorded exception. Prompt text can be opted back in per-app (`aelio.instrumentation` + `keep_prompts`); it was off here.

That last one was a hole found while implementing the failure signal, and it is worth stating plainly because this document's own privacy claim depended on it: `redact()` only ever walked `span["attributes"]`, so `exception.message` and `exception.stacktrace` were written to the spool in full — local file paths, source lines, and whatever argument the exception quoted. Span-event content is now stripped too. `exception.type` stays, because a class name is the signal rather than the content.

---

## 11. What is not captured, and limits found

Things this run establishes that are worth writing down, including the unflattering ones:

1. **`outcome` is still `None` on these eleven cases — but the reason is now narrow.** When this log was first written, failure was readable only from an `aelio.outcome` attribute that nothing but Aelio's own instrumentation writes, so a tool that threw on every call looked exactly like one that succeeded. `flatten()` now reads all three OTel span signals — `status.code == STATUS_CODE_ERROR`, `error.type`, and `exception` events — into `Event.failed` / `Event.error_type`, and a case with a failed step reports `outcome="error"`. These eleven conversations report `None` because nothing in them actually failed and no app stamped an outcome, which is the correct answer. An app that wants *success* analytics (as opposed to failure) still has to stamp `aelio.outcome` itself.
2. **Result hashes skip boolean values.** In the deep dive, `close_ticket` returned `{"closed": true}` and carries no `aelio.result.hashes` at all; `send_reply` returned `{"sent": true, "channel": "email"}` and hashed only `channel`. Data-flow rules over boolean facts cannot be checked under redaction today.
3. **`gate_decision` rows have no `span_id`.** They carry `trace_id` and join correctly, but they cannot be pointed at an individual span in a trace viewer.
4. **No hidden reasoning exists to log here** — the model is a deterministic policy. Against a real LLM the observable surface is the same minus the source lines. Chain-of-thought is not captured, and by design would be redacted with the rest of the content.
5. **Cached tokens read 0%**, which raises a `cache-destruction` finding. In this run that is real (the synthetic usage reports no cached tokens) rather than a data-quality gap, but the finding text is correct to hedge — against a real provider you would check the data-quality panel first.
6. **The suite no longer depends on a demo artifact** (§2). The one real failure — `test_ir_stress` asserting a case count over `demo/shop_spool/` — is fixed by a fixture that generates its own traces. Nothing now blocks the `demo/shopapp` browser slice from being observed the way this log observes the scripted runs; that is the next thing to point this harness at, with a real LLM behind it instead of a deterministic policy.

### Artifacts written by this run

| file | what it is |
|---|---|
| `artifacts/aelio-conversation-lifecycle-log.md` | this document |
| `artifacts/lifecycle-observation.json` | the full machine record it is generated from |
| `artifacts/observe_lifecycle.py` | the harness, rerunnable |
| `artifacts/make_lifecycle_log.py` | renders this document from that record |
| `artifacts/lifecycle-console-observed.html` | six-view console, observe-only phase |
| `artifacts/lifecycle-console-gated.html` | six-view console, enforcing phase |
| `artifacts/lifecycle-observed.parquet` | normalized event store, observe-only phase |
| `artifacts/lifecycle-gated.parquet` | normalized event store, enforcing phase |
| `demo/lifecycle_spool/` | raw redacted OTLP batches, observe-only phase |
| `demo/lifecycle_spool_gated/` | raw redacted OTLP batches, enforcing phase |

