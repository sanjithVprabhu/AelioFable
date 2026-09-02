# Launch checklist

Everything here is ready to run; the steps needing your accounts are marked.

---

## 1. Repo is pushed ✅

`github.com/sanjithVprabhu/AelioFable`, commit `be32512`. 76 tests, lint clean.

**Before making it public**, decide two things:

- **Licence.** `pyproject.toml` says Apache-2.0 but there is no `LICENSE`
  file. Add one — an OSS repo without it is legally ambiguous and blocks
  enterprise adoption, which is the whole distribution thesis.
- **Repo description and topics.** Suggested description: *"Process mining and
  runtime enforcement for AI agents, on OpenTelemetry traces."* Topics:
  `opentelemetry` `ai-agents` `process-mining` `llm-observability`
  `guardrails` `mcp`.

---

## 2. PyPI 🔑 *needs your account*

```sh
python -m build                       # dist/ is already built and verified
python -m twine upload dist/*         # needs a PyPI API token
```

Check the name `aelio` is free first. If taken, `aelio-mining` is the fallback
and only `pyproject.toml` needs to change.

---

## 3. The launch post

Written for Show HN. Keep the title plain — the surprise belongs in the body.

**Title:** `Show HN: Aelio – process mining for AI agents, from OpenTelemetry traces`

**Body:**

> An agent decides its next action one step at a time. No plan exists in
> advance, so the sequence is improvised and then discarded — which is why you
> can't predict spend, can't tell a skipped step from a step that was never
> expected, and end up reconstructing behaviour from footprints.
>
> Aelio reads the OTel traces your agent already emits and collapses thousands
> of runs into a few dozen behavioural variants, ranked by what each one costs.
> Then you can write down what you *believe* the process is, in YAML, and get a
> divergence report: declared vs actual, with the case ids that broke it.
>
> The demo is a support agent with twelve tools and a real business domain. It
> has two bugs planted the way real policies carry them — an "urgent" fast path
> that skips eligibility verification before refunding, and an uncapped
> knowledge-base retry. Aelio isn't told about either. Over 120 sessions it
> finds both: `verify_eligibility before issue_refund` held only 90.9% of the
> time (4 refunds went through unverified), and 13 cases collapsed into one
> `search_kb ⟲` variant carrying ~103k tokens of pure retry.
>
> The second half is enforcement: the same YAML applied at tool dispatch.
> Before the model call, tools whose preconditions aren't met are removed from
> the schema — the model never sees `issue_refund` until verification has run.
> After it requests a call, arguments, freshness, token ceilings and repeat
> caps are checked. A block returns a structured, recoverable error rather than
> a crash, and every decision is written back into the trace as a span, so
> enforcement produces its own audit record.
>
> Things I learned building it that might be useful to others:
>
> - **OpenInference emits no `gen_ai.*` attribute at all.** It routes on
>   `openinference.span.kind` with `llm.*` / `tool.*` payloads. Aelio parsed
>   zero events from real OpenInference traces while claiming to support them —
>   only capturing spans from the actual library revealed it. If you consume
>   agent telemetry, test against real spans, not the spec.
> - **Cached tokens have four live spellings** across the ecosystem.
>   `gen_ai.usage.cache_read.input_tokens` (current), `cache_creation.…`
>   (pre-rename, still emitted by several), `cache_read_input_tokens` (Strands),
>   `llm.token_count.prompt_details.cache_read` (OpenInference).
> - **Protobuf OTLP renders trace ids as base64; OTLP/JSON specifies hex.** Ids
>   from the two encodings never match until you normalise.
> - **83% of a default-instrumented spool is bytes nobody reads** — tool
>   schemas repeated per span, plus full message content. Normalising first and
>   storing that instead took 8.68 MB down to 0.04 MB.
> - **Mining can't find the rule you most need.** The precedence rule the
>   agent's bug breaks sits at 86.2% confidence, below any sane threshold, so
>   the miner won't propose it. Rules you write by hand and rules mined from
>   behaviour catch different failures; you need both.
>
> Apache-2.0, no SDK to install in your agent, and it doesn't touch your
> execution path until you decide to turn the gate on.
> `pipx install aelio && aelio analyze ./traces`

**Where else to post:** r/LLMDevs, the OpenTelemetry Slack `#otel-genai`
channel (the semconv findings above are genuinely useful there), LangChain and
Pydantic AI Discords, and Arize's Phoenix community — the OpenInference gap is
worth telling them about directly.

---

## 4. Gate M4 — the fatal-risk test

Ten real users on their own traces. Listen for one reaction:

> **"wait — what is variant 31?"**

That surprise is the product. Absence of it across all ten is the kill signal,
and the pre-decided pivot is the embedded agent-memory engine
(see `aelio-build-plan.md`).

Ask each user three questions, nothing more:

1. Did any variant surprise you?
2. Did the divergence report tell you something you didn't know?
3. Would you put the gate in a non-production path?

Track the answers verbatim. Three yeses on question 3 is your design-partner
pipeline for M5.

---

## 5. Known gaps to disclose up front

Being first to name these is cheaper than being caught by them:

- The raw spool stores accepted OTLP batches verbatim, so message content
  reaches disk unless you redact at the exporter or keep only the Parquet
  store. An intake-side allowlist is the fix and isn't written yet.
- The MCP stdio/HTTP transport shell isn't written; the proxy core is tested
  but you embed it yourself today.
- The OpenAI Agents SDK needs its own reader — it doesn't emit OTel.
- Gate session state is in memory and lost on restart.
- A mid-session topic change pollutes a case, because the session is the case
  boundary.
