# Aelio Product Vision Plan

Status: vision / design draft  
Date: 2026-09-12  
Purpose: capture the end-user product model clearly before any end-to-end implementation decisions.

This document is the product definition we will plan against.  
It is **not** an implementation ticket list yet.

---

## 1. What we are building

Aelio should let an operator:

1. Inspect agent conversations as time-ordered telemetry.
2. Break each conversation into **turns**.
3. See the **spans inside each turn** (prompt, tool calls, LLM calls, final reply).
4. Group turns into **variants** = different behavioral trajectories that answer similar asks.
5. Search conversations/turns semantically (embeddings).
6. Understand how conversation **memory/state** evolves across turns.

Core idea:

> Search by what people asked → open a conversation/turn → see the trajectory/spans → compare variants of how the agent reached an answer.

---

## 2. Hierarchy of concepts

```text
Conversation  (conversation_id)
└─ Turn 1
│  ├─ Span: user prompt (+ initial context/memory)
│  ├─ Span: LLM call
│  ├─ Span: tool call (args in, result out)
│  ├─ Span: LLM call (with tool result added to context)
│  └─ Span: final chat completion  OR  another tool call...
└─ Turn 2
   └─ ...
```

### Definitions

| Concept | Meaning |
|--------|---------|
| **Conversation** | One ongoing chat thread with one `conversation_id` / `session.id`. |
| **Turn** | One user message and everything that follows until the next user message (or conversation end). |
| **Span** | One timed operation inside a turn (prompt, LLM call, tool call, assistant reply, etc.). |
| **Variant** | A distinct behavioral trajectory (tool/LLM flow) used to handle a class of turns. |

Important:

- A span is **not** a turn.
- A turn contains **multiple spans**.
- A conversation contains **multiple turns**.
- Variants are computed primarily at **turn** level, not by treating whole messy multi-topic sessions as one path.

---

## 3. What the end user should see for one turn

For each turn, the operator should be able to see:

### 3.1 User ask
- The prompt / user message text
- Conversation id
- Turn index
- Timestamp

### 3.2 Model / general metadata
- Model name
- Provider
- Agent name
- Any other general run metadata available

### 3.3 Token usage for the turn
- Total input tokens that went into the LLM during this turn
- Total output tokens produced by the LLM during this turn
- Per-LLM-span token breakdown
- Tool spans normally contribute `0` model tokens

### 3.4 Trajectory / spans of the turn
A visible ordered timeline such as:

1. **Span A — User prompt**
   - message text
   - initial context/memory summary if available
2. **Span B — LLM call**
   - model
   - input tokens
   - output tokens
   - what the model decided next (tool call or final answer)
3. **Span C — Tool call**
   - tool name
   - arguments sent in
   - result returned
   - token usage = 0 for the tool itself
4. **Span D — LLM call again**
   - same conversation/turn
   - input tokens increased because tool result was added into context
   - output tokens for the next decision/reply
5. **Either**
   - final chat completion (turn ends), **or**
   - another tool call (loop continues)

This matches the normal agent harness loop:

```text
user prompt
 → LLM
 → tool call
 → tool result added back into messages
 → LLM again
 → ...
 → final chat completion
```

---

## 4. Span model we are standardizing toward

Yes: keep **LLM calls and tool calls as separate spans**.

That is the correct product model.

### Span types in a turn

| Span type | What it represents | Key fields to show |
|----------|--------------------|--------------------|
| `prompt:user` | User message that opens the turn | text, role, conversation_id, turn_index |
| `chat` / LLM call | Model decision or reply generation | model, provider, input_tokens, output_tokens |
| `execute_tool` | Tool invocation | tool name, arguments, result |
| `prompt:assistant` | Final natural-language reply | text |
| optional `invoke_agent` | Run/root boundary | agent name, conversation_id |

### Why separate LLM and tool spans
- Token accounting belongs on LLM spans.
- Tool identity/args/results belong on tool spans.
- The loop is literally alternating decisions and actions.
- Variants and audits become readable as a timeline, not one blended blob.

### Example turn timeline

```text
Turn 0 of conv-101
1. prompt:user
   "I want a refund for order 8841"
2. chat
   input_tokens = N0
   output_tokens = M0
   decision = call lookup_order
3. execute_tool lookup_order
   args = {order_id: 8841}
   result = {...}
   tokens = 0
4. chat
   input_tokens = N1   # larger, because tool result was added
   output_tokens = M1
   decision = call verify_eligibility
5. execute_tool verify_eligibility
   ...
6. chat
   ...
7. execute_tool issue_refund
   ...
8. chat / prompt:assistant
   "Refunded $60.00."
   turn ends
```

Then later:

```text
Turn 1 of conv-101
1. prompt:user
   "when will it show up on my card?"
2. ...
```

Both turns share `conversation_id = conv-101`.

---

## 5. Variants

### Definition (product)
A **variant** is a distinct flow/trajectory by which the agent handles a turn.

Same kind of user ask can produce different variants depending on state and model decisions.

Example:

- Ask family: refund request
- Variant V1: `lookup_order → verify_eligibility → issue_refund`
- Variant V3: `lookup_order → issue_refund`

Same intent family, different behavior.

### What variants are for
- Show behavioral diversity
- Surface risky shortcuts
- Compare cost/tokens across ways of handling the same ask
- Power the cross-tab: searched question → related turns → grouped trajectories

### Clarified statement from this discussion
> Each turn in a conversation, depending on state, can follow different flow variants to reach an output. Those distinct flows are variants.

Yes — that is the clearest shared understanding.

---

## 6. Conversations

### Identity
- Every conversation has a stable `conversation_id`
- All turns/spans of that chat carry the same id

### Differentiation between conversations
We need both:

1. **Hard identity**
   - explicit `conversation_id` / `session.id` from the app
2. **Soft similarity**
   - embeddings over prompts / turn text / maybe compacted memory summaries
   - used to find related conversations and similar asks

Embeddings are not a replacement for conversation IDs.  
They are how we search and relate conversations/turns.

---

## 7. Memory / state

This is a first-class product requirement.

Because agents carry memory (compacted or full history), each turn happens under a state.

### What we need to know
- What memory/context was available when the turn started
- How state changed after tools/LLM steps
- Whether later turns were influenced by earlier facts

### Why it matters
Two turns with similar prompts can take different variants because memory/state differs.

Example:
- Turn A: first refund ask, no prior verification in memory
- Turn B: later ask, eligibility already known from earlier turn/state

Without memory-state visibility, variant differences look random.

### Product implication
For each turn, show:
- memory/context snapshot or summary at turn start
- key state updates produced by tool results
- optionally a compacted memory representation over the conversation

Exact storage format is a later planning decision.  
The vision requirement is: **state must be observable across successive turns and conversations.**

---

## 8. What the end-user experience should feel like

### Primary flow (locked from product discussion)
1. Operator searches something like: **“Refund tickets”**
2. Search is **semantic**, not exact string match  
   - “refund my order”, “I want my money back”, “urgent refund now” can all match
3. Results show **conversations / turns** where that ask occurred as a turn
4. For that ask-family, the UI shows the **different variants used to finish such turns**
5. Clicking into a turn shows the full span timeline, tokens, tools, and reply

```text
Search: "Refund tickets"
   ↓ semantic embedding match
Ask-cluster / sphere of similar prompts
   (optionally constrained by similar conversational state)
   ↓
Member turns / conversations
   ↓
Variants used to complete those turns
   V1: lookup → verify → refund
   V3: lookup → refund
```

### Semantic grouping model
Grouping is not exact-match prompt equality.

It is embedding-neighborhood / ask-sphere style:

- each turn prompt is embedded
- similar prompts fall near each other in vector space
- an ask cluster/sphere defines an “ask family”
- conversational state does **not** split the sphere
- different trajectories inside the sphere become variants
- state is shown as metadata explaining why a variant differed

So:

> Similar prompts form a sphere.  
> Inside that sphere, record the different trajectories as variants.  
> State explains differences; it does not redefine the ask.

### Secondary views
- Conversation page: all turns in order, memory evolving
- Variant page: one trajectory shape + all member turns
- Cross-tab: ask-cluster × trajectory matrix

---

## 9. Telemetry implications of this vision

To support the product above, each turn needs enough telemetry to reconstruct:

### Required
- user prompt text
- conversation id
- turn boundary signal (user prompt)
- ordered tool calls with names
- tool arguments
- tool results (raw and/or privacy-preserving form)
- LLM input/output token counts per model call
- model/provider
- final assistant text when turn completes

### Strongly desired
- memory/context representation used for the LLM call
- whether context was compacted
- embeddings for prompt/turn search
- gate decisions if enforcement is on

### Important architectural note
Not all of this is reliably present in every framework’s default OTel export.

So the product vision implies a **telemetry contract**:
- prefer standard OTel GenAI fields where they exist
- require explicit message/answer capture for search and turn UX
- keep LLM spans and tool spans separate
- attach conversation id on every span

---

## 10. Alignment with current Aelio (quick reality check)

Already aligned / partially present:
- conversation/session ids
- turn segmentation from user prompts
- separate tool and LLM event kinds
- tool args capture
- token usage on LLM events
- variants from tool trajectories
- prompt/answer recording helpers
- embedding providers / index / console beginnings
- retention profiles for keeping messages

Still needs explicit productization against this vision:
- turn detail UX that shows the exact span timeline described above
- clear per-span and per-turn token rollups in the UI
- memory/state visibility model
- conversation differentiation + successive-conversation similarity UX
- search → message → variants cross-tab as the primary operator surface
- final decision on how tool results are shown vs hashed for privacy

This section is only a compass. Detailed gap planning comes after this vision is locked.

---

## 11. Decisions captured from this conversation

1. **LLM call and tool call remain separate spans.**
2. **A turn is the unit of behavioral analysis.**
3. **A conversation is a sequence of turns under one conversation_id.**
4. **Variants are distinct turn trajectories for similar asks / outcomes.**
5. **Prompt text and assistant text are first-class for the operator UI.**
6. **Token growth across the loop must be visible** because tool results re-enter LLM context.
7. **Memory/state is essential**, not optional metadata.
8. **Embeddings are used to search/relate**, while conversation IDs remain hard identity.
9. Search is **semantic**, never exact-match only.
10. Similar prompts are grouped into an embedding **ask sphere / cluster**.
11. Variants are recorded **inside** that similar-ask group.
12. **State does NOT split ask spheres.**  
    “refund please” at turn 0 and “refund please” after eligibility are the **same ask sphere**; different trajectories become **variants** inside it. State is metadata/explanation, not the cluster key.
13. **Search landing object = ask clusters first**, ranked by similarity to the query.  
    Click cluster → conversations/turns in that cluster.  
    Nested search also works inside conversations and inside a turn window.
14. **v1 sphere strategy (recommended):** hybrid  
    - query-time nearest neighbors for retrieval  
    - persisted, operator-named ask spheres (exemplars + calibrated radius/centroid) for stable revisit  
    - automatic clustering later only as suggestions, not as silent source of truth
15. We will **fully chalk the vision and plan before executing end to end.**

---

## 12. Ask-sphere / clustering decision

### Operator flow
```text
Search: "Refund tickets"
  → ranked ASK CLUSTERS / spheres
  → click a cluster
  → conversations + turns in that cluster
  → variants used to finish those turns
Also: search inside a conversation or inside a turn window
```

### Recommendation for sphere boundary
**Do not choose only one of: fixed radius / auto-cluster / raw kNN.**

Recommended v1 hybrid:

1. **Nearest-neighbor search** finds relevant turns for a query.
2. From a good result set, operator can **save an ask sphere**  
   (“Refund asks”) with:
   - label
   - exemplar prompts/turns
   - centroid from exemplars
   - radius calibrated from those exemplars (not a magic global number)
3. Later ingest assigns new turns into existing spheres by similarity to centroids.
4. Always also show **ungrouped matching turns**, so nothing is hidden.
5. Later: automatic clustering (e.g. HDBSCAN) can **suggest** new spheres, but should not silently create/rename them.

### Why this
- Pure fixed radius needs good centroids and portable thresholds; hard at first.
- Pure auto-clustering churns identities and can’t name clusters well.
- Pure kNN has no stable object to revisit for trends (“refund asks up 12%”).
- Hybrid gives searchable recall + named persistent spheres + operator control.

### State rule
Cluster on **prompt meaning**.  
Use conversational state to **explain variant differences**, not to split the ask sphere.

---

## 13. Next step

Once this vision document is accepted:

1. Produce an architecture/plan that maps each vision requirement to current modules.
2. Define the telemetry contract v1 needed to feed the UI.
3. Define the operator screens and data queries.
4. Only then execute end to end.

---

## One-sentence summary

Aelio should show conversations as sequences of turns; each turn as an ordered span timeline of prompts, LLM calls, and tool calls with token and state context; and then group those turns into searchable behavioral variants.
