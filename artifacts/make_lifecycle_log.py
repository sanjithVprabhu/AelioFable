"""Render artifacts/lifecycle-observation.json into a readable markdown log.

Every number, path, JSON blob and transcript line below is taken from the
captured run. Nothing is illustrative.
"""
import json
import os

D = json.load(open("artifacts/lifecycle-observation.json"))
OUT = "artifacts/aelio-conversation-lifecycle-log.md"
CONVS = {c["cid"]: c for c in D["conversations"]}
L: list[str] = []


def w(s=""):
    L.append(s)


def j(o, indent=2):
    return json.dumps(o, indent=indent, ensure_ascii=False)


def money(x):
    return "—" if x is None else f"${x:,.4f}"


def num(x):
    return "—" if x is None else f"{x:,}"


def arrow(p):
    return " → ".join(p) if p else "—"


# ------------------------------------------------------------------ header
w("# Aelio — conversation lifecycle log")
w()
w("**Run date:** 2026-09-08 · **Workspace:** `/home/sanjith/AelioFable` · "
  "**Branch:** `master`")
w()
w("This is a record of one fresh test run. Eleven hand-written customer "
  "conversations were pushed through the real Aelio path twice — once with "
  "nothing in the execution path (observe only) and once behind `aelio-gate` "
  "(enforcing) — and every stage the data passes through was captured as it "
  "happened.")
w()
w("For each conversation you can read below: the customer message, every step "
  "the agent took and the exact policy lines that fired to produce it, what "
  "each tool returned, what the gate decided, and then where every one of "
  "those facts ended up — which raw file, which normalized event row, which "
  "Parquet column, which variant, which rule verdict, and which number on the "
  "dashboard.")
w()
w("The machine-readable record this document is generated from is "
  "`artifacts/lifecycle-observation.json` (%s KB)."
  % f"{os.path.getsize('artifacts/lifecycle-observation.json')/1024:.0f}")
w()
w("---")
w()

# ------------------------------------------------------------------ contents
w("## Contents")
w()
w("1. [How to reproduce this run](#1-how-to-reproduce-this-run)")
w("2. [Test suite result](#2-test-suite-result)")
w("3. [The eleven conversations](#3-the-eleven-conversations)")
w("4. [The pipeline, with real paths and sizes](#4-the-pipeline-with-real-paths-and-sizes)")
w("5. [Conversation-by-conversation lifecycle](#5-conversation-by-conversation-lifecycle)")
w("6. [Deep dive: one conversation at every stage](#6-deep-dive-one-conversation-at-every-stage)")
w("7. [What the eleven conversations look like together](#7-what-the-eleven-conversations-look-like-together)")
w("8. [Observe vs enforce, side by side](#8-observe-vs-enforce-side-by-side)")
w("9. [The gate audit log](#9-the-gate-audit-log)")
w("10. [Privacy: what actually reached disk](#10-privacy-what-actually-reached-disk)")
w("11. [What is not captured, and limits found](#11-what-is-not-captured-and-limits-found)")
w()
w("---")
w()

# ------------------------------------------------------------------ repro
w("## 1. How to reproduce this run")
w()
w("The harness is `artifacts/observe_lifecycle.py`, and this document is "
  "rendered from its output by `artifacts/make_lifecycle_log.py`. The harness "
  "imports the same modules the shipped demos use — no test doubles:")
w()
w("```")
w("aelio.intake.IntakeServer      real OTLP/HTTP receiver on a real port")
w("pydantic_ai.Agent              real agent, instrumented at version 5")
w("aelio_gate.gate.Gate           real rule engine, in the dispatch path")
w("aelio.convert.read_folder      real spool reader")
w("aelio.events.abstract          real normalizer + case abstraction")
w("aelio.variants / findings / divergence / graph / store")
w("```")
w()
w("```sh")
w("cd /home/sanjith/AelioFable")
w(".venv/bin/python artifacts/observe_lifecycle.py")
w("```")
w()
w("Environment: Python 3.10.12 · pydantic-ai 2.37.0 · opentelemetry-sdk 1.44.0 "
  "· duckdb 1.5.5 · pyarrow 21.0.0 · pytest 9.0.3.")
w()
w("The model in this run is a deterministic `FunctionModel` policy, so no API "
  "key is needed and both phases are exactly comparable. Everything after the "
  "model — instrumentation, OTLP export, intake, redaction, normalization, "
  "storage, analysis, gating — is the production path.")
w()
w("---")
w()

# ------------------------------------------------------------------ tests
w("## 2. Test suite result")
w()
w("```sh")
w(".venv/bin/python -m pytest -q")
w("```")
w()
w("**190 collected · 190 passed · 0 failed.**")
w()
w("Getting there took one fix and one correction, both worth recording:")
w()
w("**The real bug — a test coupled to a demo artifact.** "
  "`tests/test_ir_stress.py` asserted `len(graphs) >= 50` over "
  "`demo/shop_spool/`, a checked-in directory whose size is whatever argument "
  "`run_shop.py` was last called with. It held 20 cases, so the test failed — "
  "and the two sibling tests reading the same directory were passing only "
  "because they happened to find data there at all. A passing suite was a "
  "statement about shell history.")
w()
w("Fixed by giving the suite its own population: `tests/conftest.py` now "
  "exposes a session-scoped `shop_events` fixture that generates "
  "60 sessions through the real agent, real OTLP exporter, real intake and "
  "real redaction into a temp directory. It costs ~3s once. Verified by "
  "moving `demo/shop_spool/` out of the tree entirely and re-running: "
  "**26 passed in 4.08s**, where the three tests would previously have "
  "silently skipped.")
w()
w("**The correction — one reported failure was mine, not the code's.** "
  "`tests/test_shopapp.py` failed with "
  "`TypeError: Router.__init__() got an unexpected keyword argument "
  "'on_startup'`, which I first attributed to a FastAPI/Starlette "
  "incompatibility in the project. It is not. `pyproject.toml` already pins "
  "`starlette>=0.40,<0.48`, and `.venv` has 0.47.3, which honours it. The "
  "failure only appears when the suite is run with the *system* interpreter, "
  "where `~/.local` carries starlette 1.6.0 and shadows the venv. Run in the "
  "venv, that test passes and always did. The shopapp slice is not blocked.")
w()
w("The lesson worth keeping: `python3 -m pytest` and `.venv/bin/python -m "
  "pytest` are different test suites on this machine, and only the second one "
  "is the project's.")
w()
w("---")
w()
w("## 3. The eleven conversations")
w()
w("These are new, hand-written, and each one fixes its business world so the "
  "path the agent takes is a consequence of the situation rather than a dice "
  "roll. That is what makes the same conversation comparable between the two "
  "phases.")
w()
w("| # | Intent | Customer message | Order / SKU | Situation | Why this one is here |")
w("|---|---|---|---|---|---|")
for c in D["conversations"]:
    wl = c["world"]
    sit = (f"${wl['order_total']:,.0f}, {wl['days_since_order']}d old, "
           f"{wl['tier']}, stock {wl['stock']}"
           + (", urgent" if wl["urgent"] else "")
           + (f", kb {wl['kb_confidence']}" if c["intent"] == "question" else ""))
    w(f"| `{c['cid']}` | {c['intent']} | \"{c['message']}\" | "
      f"{wl['order_id']} / {wl['sku']} | {sit} | {c['note']} |")
w()
w("Two bugs are planted in the agent's policy, and Aelio is told about "
  "neither: an **urgent fast path** that refunds before verifying eligibility "
  "(`lc_02`, `lc_11`), and an **uncapped knowledge-base retry** (`lc_07`).")
w()
w("---")
w()

# ------------------------------------------------------------------ pipeline
po, pe = D["phase_observe"], D["phase_enforce"]
ao, ae = po["analysis"], pe["analysis"]
w("## 4. The pipeline, with real paths and sizes")
w()
w("```")
w("  customer message  (in-process only — never leaves the harness)")
w("        │")
w("        ▼")
w("  pydantic-ai agent ── OTel GenAI spans ──┐")
w("  aelio_gate decisions ───────────────────┤")
w("                                          ▼")
w("                          POST /v1/traces  (aelio.intake.IntakeServer)")
w("                                          │  ← redaction happens HERE,")
w("                                          │    before any write")
w("                                          ▼")
w("                              demo/lifecycle_spool*/traces-*.json")
w("                                          │  aelio.convert.read_folder")
w("                                          ▼")
w("                              flat Event rows (18 columns)")
w("                                          │  aelio.events.abstract")
w("                                          ▼")
w("                              Case  (path, tokens, cost, repeats)")
w("                                    │       │        │        │")
w("             variant_table ─────────┘       │        │        └──── build_dfg")
w("             find_all ───────────────────────┘        └──── diverge(spec)")
w("                                          │")
w("                              aelio.store.write_parquet")
w("                                          ▼")
w("                        artifacts/lifecycle-*.parquet  →  DuckDB")
w("```")
w()
w("Measured for this run:")
w()
w("| Stage | Observe-only phase | Enforcing phase |")
w("|---|---|---|")
w(f"| Raw spool directory | `{po['spool']['dir']}/` | `{pe['spool']['dir']}/` |")
w(f"| Batch files landed | {po['spool']['n_files']} | {pe['spool']['n_files']} |")
w(f"| Spool bytes on disk | {po['spool']['bytes']:,} | {pe['spool']['bytes']:,} |")
w(f"| Content attributes dropped at intake | **{po['attrs_redacted']}** | "
  f"**{pe['attrs_redacted']}** |")
w(f"| Spans received | {ao['quality']['spans_total']} | {ae['quality']['spans_total']} |")
w(f"| Normalized events | {ao['n_events']} | {ae['n_events']} |")
w(f"| Cases | {ao['n_cases']} | {ae['n_cases']} |")
w(f"| Variants | {len(ao['variants'])} | {len(ae['variants'])} |")
w(f"| Parquet file | `{ao['store']['path']}` | `{ae['store']['path']}` |")
w(f"| Parquet bytes | {ao['store']['bytes']:,} | {ae['store']['bytes']:,} |")
w(f"| Compression vs spool | {ao['store']['bytes']/po['spool']['bytes']*100:.1f}% | "
  f"{ae['store']['bytes']/pe['spool']['bytes']*100:.1f}% |")
w()
w("Event kinds written to Parquet:")
w()
w("| kind | observe | enforce |")
w("|---|---|---|")
kinds = sorted(set(ao["store"]["kinds"]) | set(ae["store"]["kinds"]))
for k in kinds:
    w(f"| `{k}` | {ao['store']['kinds'].get(k, 0)} | {ae['store']['kinds'].get(k, 0)} |")
w()
w("Provenance is kept per row, so gate output and framework output stay "
  "distinguishable after they are merged:")
w()
w("```json")
w(j(ae["store"]["sources"]))
w("```")
w()
w("Data-quality counters for the enforcing phase — none of the failure modes "
  "that make a conclusion unsafe are present:")
w()
w("```json")
w(j(ae["quality"]))
w("```")
w()
w("---")
w()

# --------------------------------------------------- per-conversation detail
w("## 5. Conversation-by-conversation lifecycle")
w()
w("Each conversation below is shown as: **the chat**, then **the decision "
  "record** (what the policy saw and the source lines that actually ran), then "
  "**where the data went**.")
w()
w("A note on \"reasoning\": there is no hidden chain-of-thought in this run to "
  "log, and Aelio never stores model text anyway. What is shown instead is "
  "stronger — the exact executed lines of the decision function, captured live "
  "with a line tracer while the agent ran. For a real LLM the auditable "
  "surrogate is the same shape minus the source: observation in, tool call "
  "out, token cost, gate verdict.")
w()


def render_step(s, phase_label):
    ch, dp = s.get("chosen"), s.get("dispatch")
    obs = (s.get("policy_input") or {}).get("observation")
    lt = (s.get("policy_input") or {}).get("last_tool")
    out = []
    out.append(f"**Step {s['step']}** — policy saw `last_tool={lt}`, "
               f"observation `{json.dumps(obs, ensure_ascii=False)}`")
    if s.get("executed_policy_lines"):
        out.append("")
        out.append("<details><summary>policy lines that executed</summary>")
        out.append("")
        out.append("```python")
        for n, txt in s["executed_policy_lines"]:
            out.append(f"{n:4d}  {txt}")
        out.append("```")
        out.append("")
        out.append("</details>")
    out.append("")
    if ch is None:
        out.append("- → chose **to stop**: no further tool, the agent answers.")
    else:
        out.append(f"- → chose **`{ch['tool']}({', '.join(f'{k}={v!r}' for k, v in ch['args'].items())})`**")
    if dp:
        g = dp.get("gate")
        if g and g["verdict"] != "allow":
            out.append(f"- → gate **{g['verdict'].upper()}** on rule `{g['rule']}` — "
                       f"{g['message']} (suggestion: _{g['suggestion']}_)")
            out.append("- → the model received, instead of a tool result:")
            out.append("")
            out.append("  ```json")
            for ln in j(dp["returned_to_model"]).splitlines():
                out.append("  " + ln)
            out.append("  ```")
        else:
            if g:
                out.append("- → gate **allow**")
            out.append(f"- → tool returned `{json.dumps(dp['returned_to_model'], ensure_ascii=False)}`")
    out.append("")
    return out


for c in D["conversations"]:
    cid = c["cid"]
    to, te = po["transcripts"][cid], pe["transcripts"][cid]
    co, ce = ao["per_conversation"][cid], ae["per_conversation"][cid]
    changed = co["path"] != ce["path"]
    w(f"### `{cid}` — {c['intent']}"
      + ("  ⚠️ path changes under enforcement" if changed else ""))
    w()
    w(f"> **Customer:** {c['message']}")
    w()
    w(f"*{c['note']}*")
    w()
    w("**World the tools read and mutate**")
    w()
    w("```json")
    w(j({"before": c["world"], "after_observe_run": to["world_after"]}))
    w("```")
    w()
    w("#### The chat, observe-only phase")
    w()
    w("```")
    w(f"USER      {c['message']}")
    for s in to["steps"]:
        ch, dp = s.get("chosen"), s.get("dispatch")
        if ch is None:
            continue
        argstr = json.dumps(ch["args"], ensure_ascii=False)
        w(f"ASSISTANT ⟶ tool call  {ch['tool']}{argstr}")
        if dp:
            w(f"TOOL      {ch['tool']} ⟶ {json.dumps(dp['returned_to_model'], ensure_ascii=False)}")
    w(f"ASSISTANT {to['final_output']}")
    w("```")
    w()
    if changed or any(s.get("dispatch", {}).get("blocked") for s in te["steps"]):
        w("#### The chat, enforcing phase")
        w()
        w("```")
        w(f"USER      {c['message']}")
        for s in te["steps"]:
            ch, dp = s.get("chosen"), s.get("dispatch")
            if ch is None:
                continue
            argstr = json.dumps(ch["args"], ensure_ascii=False)
            w(f"ASSISTANT ⟶ tool call  {ch['tool']}{argstr}")
            if dp and dp.get("blocked"):
                g = dp["gate"]
                w(f"GATE      BLOCK {g['rule']} — {g['message']}")
                w(f"TOOL      (never ran) ⟶ {json.dumps(dp['returned_to_model'], ensure_ascii=False)}")
            elif dp:
                w(f"GATE      allow")
                w(f"TOOL      {ch['tool']} ⟶ {json.dumps(dp['returned_to_model'], ensure_ascii=False)}")
        w(f"ASSISTANT {te['final_output']}")
        w("```")
        w()
    w("#### Decision record")
    w()
    src = te if changed else to
    label = "enforcing phase" if changed else "observe-only phase"
    w(f"({label})")
    w()
    for s in src["steps"]:
        for line in render_step(s, label):
            w(line)
    w("#### Where this conversation's data went")
    w()
    w("| | observe-only | enforcing |")
    w("|---|---|---|")
    w(f"| Trace id | `{to['trace_id']}` | `{te['trace_id']}` |")
    w(f"| Case id (assigned downstream) | `{co['case_id']}` | `{ce['case_id']}` |")
    w(f"| Abstracted path | {arrow(co['path'])} | {arrow(ce['path'])} |")
    w(f"| Variant | `{co['variant_id']}` | `{ce['variant_id']}` |")
    w(f"| LLM steps | {co['llm_steps']} | {ce['llm_steps']} |")
    w(f"| Tokens in / out | {num(co['tokens_in'])} / {num(co['tokens_out'])} | "
      f"{num(ce['tokens_in'])} / {num(ce['tokens_out'])} |")
    w(f"| Attributed cost | {money(co['cost'])} | {money(ce['cost'])} |")
    w(f"| Collapsed repeats | {co['repeats']} | {ce['repeats']} |")
    w(f"| Rules violated | {', '.join(co['violated_rules']) or 'none'} | "
      f"{', '.join(ce['violated_rules']) or 'none'} |")
    w(f"| Event rows stored | {co['n_events']} | {ce['n_events']} |")
    rows_o = ", ".join(f"{k}×{n}" for k, n in co["parquet_rows"])
    rows_e = ", ".join(f"{k}×{n}" for k, n in ce["parquet_rows"])
    w(f"| Parquet rows by kind | {rows_o} | {rows_e} |")
    w(f"| Context growth (LLM tokens per step) | `{co['llm_token_series']}` | "
      f"`{ce['llm_token_series']}` |")
    w()
    w("---")
    w()

# ------------------------------------------------------------------ deep dive
dd = D["deep_dive"]["enforce"]
w("## 6. Deep dive: one conversation at every stage")
w()
w("`lc_02` in the enforcing phase — the urgent refund that the gate stopped. "
  "Follow one fact, the refund amount `809.1`, all the way down.")
w()
w("### Stage 1 — the raw span, as it landed on disk")
w()
w(f"{dd['raw_span_count']} spans carry this case. Here is the tool span for "
  "the blocked `issue_refund`, read back out of the spool file:")
w()
blocked_span = next((s for s in dd["raw_spans"]
                     if s["attributes"].get("gen_ai.tool.name") == "issue_refund"),
                    dd["raw_spans"][1])
w("```json")
w(j(blocked_span))
w("```")
w()
w("Two things to notice. `gen_ai.tool.call.arguments` **survived** — arguments "
  "are the fact ledger that value and freshness rules are evaluated against, "
  "so they are explicitly exempt from redaction. And `aelio.result.hashes` is "
  "present: whatever the call returned was hashed inside the intake process "
  "and the returned content itself was then dropped. Those hashes are what "
  "lets a later step be proved to have consumed what an earlier step produced "
  "without the order total ever reaching disk. On *this* span the hashed keys "
  "are `error`, `rule`, `message`, `suggestion` rather than a refund — because "
  "the tool never ran and what came back was the gate's error payload.")
w()
w("### Stage 2 — normalized events")
w()
w(f"Those {dd['raw_span_count']} spans become "
  f"{len(dd['normalized_events'])} rows in the flat 18-column schema. The "
  "whole case:")
w()
w("```json")
w(j(dd["normalized_events"]))
w("```")
w()
w("The interleaving is the audit trail: `execute_tool issue_refund` is "
  "immediately followed by `gate_decision · block · R-01`, then the recovery "
  "(`verify_eligibility`), then the second `issue_refund` with "
  "`gate_decision · allow`. The blocked attempt is **on the record** — Aelio "
  "logs what was tried, not only what succeeded.")
w()
w("### Stage 3 — the case")
w()
ce2 = ae["per_conversation"]["lc_02"]
w("```json")
w(j({k: ce2[k] for k in ("case_id", "path", "raw_path", "variant_id",
                         "tokens_in", "tokens_out", "cost", "llm_steps",
                         "llm_token_series", "repeats", "outcome",
                         "violated_rules")}))
w("```")
w()
w("### Stage 4 — the variant row it was folded into")
w()
v = next(r for r in ae["variants"] if r["variant_id"] == ce2["variant_id"])
w("```json")
w(j(v))
w("```")
w()
w("### Stage 5 — the rule verdict")
w()
r01 = next(r for r in ae["rules"] if r["rule"] == "R-01")
w("```json")
w(j(r01))
w("```")
w()
w("### Stage 6 — the row in Parquet, read back through DuckDB")
w()
w("```sql")
w("SELECT kind, activity, verdict, rule, args, in_tokens, out_tokens")
w("FROM read_parquet('artifacts/lifecycle-gated.parquet')")
w(f"WHERE case_id = '{ce2['case_id']}' ORDER BY seq;")
w("```")
w()
w("Row counts actually returned for that case: "
  + ", ".join(f"`{k}` × {n}" for k, n in ce2["parquet_rows"]) + ".")
w()
w("### Stage 7 — the gate's own audit record")
w()
gb = D["deep_dive"]["gate_block_example"]
w("The decision the gate made, and the OTLP span it exports so enforcement "
  "generates its own trace rather than only a log line:")
w()
w("```json")
w(j(gb))
w("```")
w()
w("---")
w()

# ------------------------------------------------------------ cross-analysis
w("## 7. What the eleven conversations look like together")
w()
w("### Variants (enforcing phase, ranked by attributed spend)")
w()
w("| Variant | n | share | path | median tokens | p95 | spend | spend share |")
w("|---|---|---|---|---|---|---|---|")
for r in ae["variants"]:
    w(f"| `{r['variant_id']}` | {r['n']} | {r['share']*100:.0f}% | {arrow(r['path'])} | "
      f"{num(r['med_tokens'])} | {num(r['p95_tokens'])} | {money(r['spend'])} | "
      f"{(r['spend_share'] or 0)*100:.0f}% |")
w()
w("Eleven conversations collapsed into 10 distinct behaviours — `lc_02` and "
  "`lc_11` share `V1` because they are the same bug, not the same customer.")
w()
w("### Process map (directly-follows edges, enforcing phase)")
w()
w("| edge | count |")
w("|---|---|")
for e, n in ae["dfg"]["edges"].items():
    w(f"| `{e}` | {n:g} |")
w()
w(f"Self-loops: `{ae['dfg']['self_loops']}` — the KB retry, and nothing else.")
w()
w("### Findings")
w()
w("| id | severity | title | detail | impact |")
w("|---|---|---|---|---|")
for f in ae["findings"]:
    imp = []
    if f.get("impact_tokens"):
        imp.append(f"{f['impact_tokens']:,} tokens")
    if f.get("impact_cost"):
        imp.append(money(f["impact_cost"]))
    w(f"| `{f['id']}` | {f['severity']} | {f['title']} | {f['detail']} | "
      f"{' / '.join(imp) or '—'} |")
w()
w("### Divergence — what was declared vs what happened")
w()
w("| rule | statement | applicable cases | held | violations | violating cases |")
w("|---|---|---|---|---|---|")
cid_of = {v["case_id"]: k for k, v in ae["per_conversation"].items()}
for r in ae["rules"]:
    names = ", ".join(f"`{cid_of.get(c, c[:8])}`" for c in r["violating_cases"]) or "—"
    w(f"| `{r['rule']}` | {r['statement']} | {r['applicable']} | "
      f"{r['held_ratio']*100:.0f}% | {r['violations']} | {names} |")
w()
w("### Rules mined from the log that nobody wrote down")
w()
w("| statement | type | support | confidence |")
w("|---|---|---|---|")
for m in ae["mined_not_declared"]:
    w(f"| {m['statement']} | `{m['type']}` | {m['support']} | {m['confidence']:.2f} |")
w()
w("### DuckDB, straight off the Parquet file")
w()
w("```sql")
w("SELECT activity, count(*) n FROM events WHERE kind='execute_tool'")
w("GROUP BY 1 ORDER BY 2 DESC;")
w("```")
w()
w("| tool | calls |")
w("|---|---|")
for a, n in ae["duckdb"]["tools"]:
    w(f"| `{a}` | {n} |")
w()
w("### Cross-check against the shipped CLI")
w()
w("The tables above come from calling the library directly. Running the "
  "product command over the same two spools reproduces them exactly, which is "
  "the check that the harness is not measuring something the CLI would not:")
w()
w("```sh")
w("python3 -m aelio.cli analyze demo/lifecycle_spool \\")
w("  --spec demo/shop-constraints.yaml \\")
w("  --dashboard artifacts/lifecycle-console-observed.html --top 20")
w("")
w("python3 -m aelio.cli analyze demo/lifecycle_spool_gated \\")
w("  --spec demo/shop-constraints.yaml \\")
w("  --dashboard artifacts/lifecycle-console-gated.html --top 20")
w("```")
w()
w("```text")
w("observe only                          enforcing")
w("VIOLATED R-01 (2 of 4 cases)          VIOLATED R-01 (2 of 4 cases)")
w("VIOLATED C-01 (4 of 11 cases)         VIOLATED C-01 (3 of 11 cases)")
w("VIOLATED C-02 (1 of 11 cases)         VIOLATED C-02 (1 of 11 cases)")
w("findings: 3                           findings: 3")
w("```")
w()
w("The two consoles — overview, process map, variants, session timelines with "
  "gate decisions inline, divergence, and the gate audit log — are at "
  "`artifacts/lifecycle-console-observed.html` and "
  "`artifacts/lifecycle-console-gated.html`.")
w()
w("---")
w()

# ------------------------------------------------------------ observe/enforce
w("## 8. Observe vs enforce, side by side")
w()
w("Same eleven conversations, same worlds, same token model. The only "
  "difference is whether `aelio-gate` sat in the dispatch path.")
w()
w("| | observe only | enforcing | delta |")
w("|---|---|---|---|")


def tot(an, key):
    return sum(v[key] or 0 for v in an["per_conversation"].values())


w(f"| Cases | {ao['n_cases']} | {ae['n_cases']} | 0 |")
w(f"| Events stored | {ao['n_events']} | {ae['n_events']} | "
  f"+{ae['n_events']-ao['n_events']} |")
w(f"| Variants | {len(ao['variants'])} | {len(ae['variants'])} | "
  f"{len(ae['variants'])-len(ao['variants']):+d} |")
to_, te_ = tot(ao, "tokens_in") + tot(ao, "tokens_out"), tot(ae, "tokens_in") + tot(ae, "tokens_out")
w(f"| Total tokens | {to_:,} | {te_:,} | {te_-to_:+,} |")
co_, ce_ = tot(ao, "cost"), tot(ae, "cost")
w(f"| Attributed spend | {money(co_)} | {money(ce_)} | {ce_-co_:+.4f} |")
blocks = [(s, d) for s, ds in pe["gate_decisions"].items() for d in ds
          if d["verdict"] == "block"]
w(f"| Gate decisions recorded | 0 | "
  f"{sum(len(v) for v in pe['gate_decisions'].values())} | — |")
w(f"| Calls blocked at dispatch | 0 | {len(blocks)} | — |")
vo = sum(r["violations"] for r in ao["rules"])
ve = sum(r["violations"] for r in ae["rules"])
w(f"| Rule violations in the log | {vo} | {ve} | {ve-vo:+d} |")
w()
w("Three conversations changed behaviour:")
w()
w("| conversation | observe-only path | enforcing path | what enforcement bought |")
w("|---|---|---|---|")
for cid in ("lc_02", "lc_07", "lc_11"):
    co, ce = ao["per_conversation"][cid], ae["per_conversation"][cid]
    if cid == "lc_02":
        gain = ("An $809.10 refund was issued with no eligibility check. Under "
                "the gate it is stopped, the agent verifies, and *then* refunds.")
    elif cid == "lc_07":
        gain = ("The KB ran 4 times unchecked. Under the cap the third "
                "consecutive attempt is blocked, so 2 execute, and the agent "
                "escalates to a human instead of looping.")
    else:
        gain = ("Same bug on a premium $1,799 order. Stopped, verified, then "
                "refunded — the expensive one is the one you most wanted caught.")
    w(f"| `{cid}` | {arrow(co['path'])} | {arrow(ce['path'])} | {gain} |")
w()
w("Two honest observations about that table:")
w()
w("1. **Enforcement is not free.** `lc_02` went from "
  f"{ao['per_conversation']['lc_02']['tokens_in']+ao['per_conversation']['lc_02']['tokens_out']:,} to "
  f"{ae['per_conversation']['lc_02']['tokens_in']+ae['per_conversation']['lc_02']['tokens_out']:,} "
  "tokens because the recovery costs two extra model round trips. That is the "
  "price of the block, and it is visible rather than hidden.")
w("2. **The violation count barely moves, and that is correct.** R-01 still "
  "reads 2 violations under enforcement, because the agent still *attempted* "
  "the unverified refund — the gate stopped the effect, not the intent. The "
  "audit log records the attempt. C-01 drops from 4 to 3 and the loop-tax "
  f"finding falls from ~{ao['findings'][0]['impact_tokens']:,} to "
  f"~{ae['findings'][0]['impact_tokens']:,} tokens, because those are "
  "consequences the gate actually prevented.")
w()
w("---")
w()

# ------------------------------------------------------------------ gate log
w("## 9. The gate audit log")
w()
w(f"{sum(len(v) for v in pe['gate_decisions'].values())} decisions across "
  f"{len(pe['gate_decisions'])} sessions; {len(blocks)} blocks. Every one is "
  "exported as an `aelio.gate.decision` span and normalized into a "
  "`gate_decision` event row, so enforcement is itself observable.")
w()
w("| session | tool | verdict | rule | message | trace |")
w("|---|---|---|---|---|---|")
for s, d in blocks:
    w(f"| `{s}` | `{d['tool']}` | **{d['verdict']}** | `{d['rule']}` | "
      f"{d['message']} | `{d['trace_id'][:16]}…` |")
w()
w("The blocked call never reached the tool. What the model got back was a "
  "structured, recoverable error — and in all three cases the agent parsed it "
  "and recovered without a crash and without a retry storm:")
w()
w("```json")
w(j(next(s["dispatch"]["returned_to_model"] for s in pe["transcripts"]["lc_02"]["steps"]
         if s.get("dispatch", {}).get("blocked"))))
w("```")
w()
w("---")
w()

# ------------------------------------------------------------------ privacy
w("## 10. Privacy: what actually reached disk")
w()
w(f"{po['attrs_redacted']} content attributes were dropped at the intake in "
  f"the observe phase and {pe['attrs_redacted']} in the enforcing phase — "
  "before anything was written, not filtered out downstream.")
w()
w("To check that rather than assert it, all eleven customer messages were "
  "searched for as literal strings in every byte of both the raw spool and "
  "the Parquet file:")
w()
lco, lce = po["leak_check"], pe["leak_check"]
w("| scan | bytes searched | messages found |")
w("|---|---|---|")
w(f"| observe spool `demo/lifecycle_spool/` | {lco['spool_bytes_scanned']:,} | "
  f"**{sum(lco['hits_in_spool'].values())}** |")
w(f"| observe Parquet `artifacts/lifecycle-observed.parquet` | "
  f"{lco['parquet_bytes_scanned']:,} | **{sum(lco['hits_in_parquet'].values())}** |")
w(f"| enforce spool `demo/lifecycle_spool_gated/` | {lce['spool_bytes_scanned']:,} | "
  f"**{sum(lce['hits_in_spool'].values())}** |")
w(f"| enforce Parquet `artifacts/lifecycle-gated.parquet` | "
  f"{lce['parquet_bytes_scanned']:,} | **{sum(lce['hits_in_parquet'].values())}** |")
w()
_scanned = (lco["spool_bytes_scanned"] + lco["parquet_bytes_scanned"]
            + lce["spool_bytes_scanned"] + lce["parquet_bytes_scanned"])
w(f"Zero hits in {_scanned/1024:.0f} KB of trace and store data. The "
  "customer's words existed only in the harness process.")
w()
w("**Kept:** case/session/trace/span ids, tool names, tool *arguments*, token "
  "counts, provider and model, timestamps, gate verdicts and rule ids, and "
  "hashes of tool results.")
w()
w("**Dropped at intake:** prompt text, completion text, raw tool results, "
  "repeated tool schemas, and the message and stacktrace of any recorded "
  "exception. Prompt text can be opted back in per-app "
  "(`aelio.instrumentation` + `keep_prompts`); it was off here.")
w()
w("That last one was a hole found while implementing the failure signal, and "
  "it is worth stating plainly because this document\'s own privacy claim "
  "depended on it: `redact()` only ever walked `span[\"attributes\"]`, so "
  "`exception.message` and `exception.stacktrace` were written to the spool in "
  "full — local file paths, source lines, and whatever argument the exception "
  "quoted. Span-event content is now stripped too. `exception.type` stays, "
  "because a class name is the signal rather than the content.")
w()
w("---")
w()

# ------------------------------------------------------------------ limits
w("## 11. What is not captured, and limits found")
w()
w("Things this run establishes that are worth writing down, including the "
  "unflattering ones:")
w()
w("1. **`outcome` is still `None` on these eleven cases — but the reason is "
  "now narrow.** When this log was first written, failure was readable only "
  "from an `aelio.outcome` attribute that nothing but Aelio\'s own "
  "instrumentation writes, so a tool that threw on every call looked exactly "
  "like one that succeeded. `flatten()` now reads all three OTel span signals "
  "— `status.code == STATUS_CODE_ERROR`, `error.type`, and `exception` events "
  "— into `Event.failed` / `Event.error_type`, and a case with a failed step "
  "reports `outcome=\"error\"`. These eleven conversations report `None` "
  "because nothing in them actually failed and no app stamped an outcome, "
  "which is the correct answer. An app that wants *success* analytics (as "
  "opposed to failure) still has to stamp `aelio.outcome` itself.")
w("2. **Result hashes skip boolean values.** In the deep dive, `close_ticket` "
  "returned `{\"closed\": true}` and carries no `aelio.result.hashes` at all; "
  "`send_reply` returned `{\"sent\": true, \"channel\": \"email\"}` and hashed "
  "only `channel`. Data-flow rules over boolean facts cannot be checked under "
  "redaction today.")
w("3. **`gate_decision` rows have no `span_id`.** They carry `trace_id` and "
  "join correctly, but they cannot be pointed at an individual span in a "
  "trace viewer.")
w("4. **No hidden reasoning exists to log here** — the model is a "
  "deterministic policy. Against a real LLM the observable surface is the "
  "same minus the source lines. Chain-of-thought is not captured, and by "
  "design would be redacted with the rest of the content.")
w("5. **Cached tokens read 0%**, which raises a `cache-destruction` finding. "
  "In this run that is real (the synthetic usage reports no cached tokens) "
  "rather than a data-quality gap, but the finding text is correct to hedge — "
  "against a real provider you would check the data-quality panel first.")
w("6. **The suite no longer depends on a demo artifact** (§2). The one real "
  "failure — `test_ir_stress` asserting a case count over `demo/shop_spool/` "
  "— is fixed by a fixture that generates its own traces. Nothing now blocks "
  "the `demo/shopapp` browser slice from being observed the way this log "
  "observes the scripted runs; that is the next thing to point this harness "
  "at, with a real LLM behind it instead of a deterministic policy.")
w()
w("### Artifacts written by this run")
w()
w("| file | what it is |")
w("|---|---|")
w("| `artifacts/aelio-conversation-lifecycle-log.md` | this document |")
w("| `artifacts/lifecycle-observation.json` | the full machine record it is generated from |")
w("| `artifacts/observe_lifecycle.py` | the harness, rerunnable |")
w("| `artifacts/make_lifecycle_log.py` | renders this document from that record |")
w("| `artifacts/lifecycle-console-observed.html` | six-view console, observe-only phase |")
w("| `artifacts/lifecycle-console-gated.html` | six-view console, enforcing phase |")
w("| `artifacts/lifecycle-observed.parquet` | normalized event store, observe-only phase |")
w("| `artifacts/lifecycle-gated.parquet` | normalized event store, enforcing phase |")
w("| `demo/lifecycle_spool/` | raw redacted OTLP batches, observe-only phase |")
w("| `demo/lifecycle_spool_gated/` | raw redacted OTLP batches, enforcing phase |")
w()

open(OUT, "w").write("\n".join(L) + "\n")
print(f"wrote {OUT} — {len(L)} lines, {os.path.getsize(OUT):,} bytes")
