# Aelio Telemetry Contract v1

Status: binding for search, turn timelines, and ask spheres  
Date: 2026-09-12  
Audience: instrumented agents and intake operators

This contract is what Aelio needs on the wire so the hybrid ask-sphere console
works. It does not replace the OpenTelemetry GenAI semantic conventions; it
states the **minimum Aelio-facing surface**.

---

## 1. Identity

| Product concept | Span / attribute | Notes |
|-----------------|------------------|-------|
| Conversation | `session.id` and/or `gen_ai.conversation.id` | Stable for the whole chat thread |
| Turn | One user `prompt` and everything until the next user prompt | Segmented at intake as `run_index` |
| Span | One timed operation | Prompt, LLM, tool, gate, … |

Storage keeps `case_id` / `run_index`. APIs alias them as `conversation_id` / `turn`.

---

## 2. Required span kinds

Emit separate spans (do not fold tools into the LLM span):

1. **Root agent** — `gen_ai.operation.name = invoke_agent` (or equivalent) with conversation id.
2. **User ask** — `gen_ai.operation.name = prompt`, `aelio.prompt.role = user`, `aelio.prompt.text = …`
3. **LLM call** — `gen_ai.operation.name = chat` (or `generate`), with model + token usage.
4. **Tool call** — `gen_ai.operation.name = execute_tool`, tool name + arguments; result may be hashed at intake.
5. **Assistant reply** — `prompt` with `aelio.prompt.role = assistant` (via `record_answer` or equivalent).

Optional but useful: `gate_decision`, `context_message`, `tool_schema`.

Use `aelio.instrumentation` when the framework does not already emit GenAI spans.

---

## 3. LLM context (required for state + faithful timelines)

On each LLM span, Aelio expects:

- `aelio.context.hashes` — ordered content hashes of every message sent to the model
- Matching `context_message` body spans (hash + role + text) unless retention redacts bodies

Helpers: `llm_call(..., messages=..., tools=...)` records context and available tool schemas.

**Shop demo rule:** pass the system instructions plus the Responses `input` list into `messages=`, and the filtered tool list into `tools=`.

Without context hashes, turn-start **state** cannot be reconstructed and sphere membership still works (message vector) but variant explanation does not.

---

## 4. Retention (deployment requirement)

| Need | Intake profile |
|------|----------------|
| Semantic search / spheres / prompt timeline | `messages` or `keep_prompts=True` (prompts retained) |
| Tool trajectory / variants | Tool names + args (structure survives redaction); results may be hashes only |
| Full tool payloads in UI | `full` / tool payload retention |

Redacted-only intake blanks prompts: search and turn timelines will be empty of text. That is expected, not a console bug.

---

## 5. Indexing

- Message vectors key the **user ask** (and content-addressed bodies).
- Context vectors help ranking follow-ups; they must **not** drive ask-sphere membership.
- Sphere membership: distance(message_embedding, sphere.centroid) ≤ radius.
- Rebuild the index after ingest: `aelio index <store>`.

---

## 6. Ask spheres (product objects)

Persisted beside the store:

- `{store}.spheres.json` — label, exemplars, centroid, radius, embed model
- `{store}.sphere_members.json` — turn keys + assignment source (`manual` \| `centroid`)

Operators create spheres via `POST /api/spheres`. Auto-clustering only **suggests** (`GET /api/spheres/suggest`); it never silently creates or renames spheres.

**State does not split spheres.** Same ask after different memory stays one sphere; different tool paths are variants inside it.

---

## 7. Console API map

| Endpoint | Contract |
|----------|----------|
| `GET /api/search?q=` | Named spheres + soft clusters + ungrouped turns (+ legacy variant cells) |
| `GET /api/search?q=&conversation=` | Nested: filter to one conversation |
| `GET /api/search?q=&turn=` | Nested: search inside one turn window |
| `GET /api/turn?id=case#run` | Ordered spans including prompts; token rollups; state when reconstructable |
| `GET /api/conversation?id=` | Ordered turns + state deltas |
| `GET/POST /api/spheres` | List / create |
| `GET /api/spheres/{id}` | Members + in-sphere variants + trends |
| `GET /api/spheres/suggest` | Non-writing suggestions |

---

## 8. Compatibility

Existing `/api/run` delegates to `/api/turn`. Overview adds aliases (`turns`, `conversations`, `spheres`, `glossary`) without removing `runs` / `behaviours`.
