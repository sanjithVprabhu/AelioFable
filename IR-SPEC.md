# Aelio IR — the execution intermediate representation

**v0 · the contract every downstream analysis reads**

A case is not a list of spans. It is an **instance of a behaviour**:

```
Case  =  Variant (graph shape + data-flow topology)  +  Bindings (concrete values)
```

The same relationship a prepared statement has to its parameters. `SELECT …
WHERE id = ?` is one plan; `id=8841` and `id=9902` are two executions of it.
Getting this separation right is what makes grouping exact, storage cheap, and
structural rules evaluable once per variant instead of once per case.

---

## 1. The identity table

**The single highest-leverage decision in the system.** For every field: is it
*identity* (part of a fingerprint) or *metadata* (carried, queryable, but never
identifying)? Wrong in one direction and everything collapses into one variant;
wrong in the other and every case is unique.

| Field | Level | Why |
|---|---|---|
| `opcode` | **shape** | the kind of operation *is* the behaviour |
| `operator` | **shape** | `check_inventory` ≡ `getAvailability` ≡ `INVENTORY_LOOKUP`; without this, shape is too coarse to mean anything |
| control topology | **shape** | order is behaviour |
| loop marker | **shape** | *that* it loops is structural |
| loop repeat count | metadata | 3 retries and 5 retries are the same behaviour, differently unlucky |
| data-flow topology | **flow** | which step feeds which is behaviour |
| `tool_name` | **domain** | the concrete tool separates airline from restaurant |
| `provider` | **domain** | same |
| argument **keys** | **schema** | a changed API surface is changed behaviour |
| argument **values** | **never** | these are *bindings*, the parameters of the instance |
| result values | **never** | same — outcomes vary per instance |
| `model` | metadata | a model upgrade must never re-partition every variant |
| tokens, cost, latency | metadata | measures attached to behaviour, not identity |
| `status` / `error.type` | metadata | queryable dimension; a failed instance of a variant is still that variant |
| timestamps, span ids, trace ids | **stripped** | monotonic or unique ⇒ every case becomes its own variant |
| retry counters, sequence numbers | **stripped** | same |
| `session.id`, `user.id` | **stripped** | the case *is* the session |

### The four fingerprints

Computed as a tuple, hashed independently, so a query can group at any prefix:

| Hash | Covers | Groups together |
|---|---|---|
| `shape` | `(opcode, operator)` sequence + control topology | flight booking and food ordering, when the shape matches |
| `flow` | shape + data-flow edges | runs that wire values the same way |
| `domain` | flow + `tool_name` + `provider` | separates airline from restaurant |
| `schema` | domain + argument key sets | separates API versions |

**The default variant key is `flow`.** Shape alone merges behaviours that
differ in dependency; domain splits things a human would call the same
behaviour in two verticals.

> **Intent is not recoverable from structure and we do not try.** "Book a
> flight" and "order food" are the same `shape`. They separate at `domain`, or
> by a label the customer supplies. Intent is a dimension you group by, never
> something baked into a fingerprint.

---

## 2. Opcodes

The operation kind. Derived from `gen_ai.operation.name` and its equivalents in
every other convention.

```
AGENT_START · AGENT_FINISH · LLM_CALL · TOOL_CALL · RETRIEVE
MEMORY_READ · MEMORY_WRITE · MEMORY_ADMIN · PLAN · ROUTE
HANDOFF · POLICY_CHECK · GATE_DECISION · EMBED · WORKFLOW · UNKNOWN
```

**Path-bearing** (enters the shape): `TOOL_CALL`, `RETRIEVE`, `MEMORY_READ`,
`MEMORY_WRITE`, `PLAN`, `ROUTE`, `HANDOFF`.
**Path-neutral** (recorded, not identifying): `LLM_CALL`, `AGENT_START`,
`AGENT_FINISH`, `POLICY_CHECK`, `GATE_DECISION`, `EMBED`, `MEMORY_ADMIN`,
`WORKFLOW`.

`LLM_CALL` is path-neutral on purpose: the model call between two tools is
plumbing, and including it doubles path length without adding a distinction.
Its cost and its *data edges* are still recorded — that is how context growth
becomes measurable rather than inferred.

## 3. Operators

The semantic class of a tool, so `check_inventory`, `getAvailability` and
`lookup_stock` are one behaviour. Derived by an offline mapping over the tool
**vocabulary** — dozens of names, reviewed by a human, then frozen as a table.

> **Normalize the names semantically. Match the values exactly.** Embeddings
> belong on the vocabulary (small, stable, reviewable), never on values (high
> cardinality, identity-critical, and where semantic similarity is actively
> wrong — `order 4565` and `order 4566` are *different orders*).

Unmapped tool names fall back to the upper-cased tool name, so the IR degrades
to today's behaviour rather than failing.

---

## 4. Values

### Extraction
Scalars only, from tool **arguments** and tool **results**. Nested objects are
flattened to dotted key paths. Arrays contribute their scalar elements.

### Canonicalization (before hashing)
1. Numbers → a single normal form. `60`, `60.0`, `"60.00"` are one value.
2. Strings → trimmed; case preserved (ids are case-sensitive).
3. **Type-aware id extraction**: a string matching `prefix-?<digits≥3>` also
   yields its numeric part as an alternate hash. This is what links
   `order 4565` to `4565` — **normalization, not semantics**.
4. Booleans and `null` are never hashed.

### Hashing
`blake2b(canonical_form, digest_size=8)` — stable across processes and
releases. **Python's built-in `hash()` is salted per process and must never be
used for anything persisted.**

### The entropy filter
Low-cardinality values create phantom data edges — two unrelated steps both
passing `limit=10` are not related. A value is linkable only if:
- integers: `|v| ≥ 100` and not a round hundred under 1000
- floats: not integral, or `≥ 100`
- strings: length ≥ 6
- booleans, `null`, empty: never

Values below the bar are still extracted and recorded as bindings; they simply
cannot originate a data edge.

### Privacy
Results are stored as **hashes only**, computed at intake *before* redaction
drops the raw attribute. A hash proves step 5 consumed what step 2 produced
without ever storing an order total. The contract is unchanged: no content on
disk.

---

## 5. Data flow

For each operation in case order:
1. Record its output hashes into a producer table.
2. For each input hash, link to the **most recent prior producer**.

Every input resolves to an `origin`:

| Origin | Meaning |
|---|---|
| `op_id` | produced by an observed operation — a real def-use edge |
| `PROMPT` | present in the first operation's inputs; a free variable of the case |
| `UNKNOWN` | consumed but never produced and not from the prompt — **the agent's invisible memory** |

`UNKNOWN` count per variant is a first-class metric: it measures how much of
the agent's behaviour we cannot see. Make the blind spot visible rather than
silently guessing.

---

## 6. Canonicalization of structure

**Sibling ordering.** Operations whose time ranges overlap have no natural
order. Within a concurrency group, sort by `(opcode, operator, first input
hash)`. Without this, identical behaviour hashes differently depending on
thread scheduling.

**Loop collapse.** Consecutive identical `(opcode, operator)` collapse to one
node carrying a repeat count. The marker is structural; the count is not.

**Stripping.** Timestamps, ids, retry counters and monotonic fields are removed
before hashing.

---

## 7. What the IR must prove (the gate)

The IR is correct when the ground-truth scenarios group exactly as labelled:

| Scenario | Assertion |
|---|---|
| same shape, different domain | same `shape`, different `domain` |
| same domain, different shape | different `shape` |
| identical but 3 vs 5 retries | same `shape`, different repeat counts |
| `4565` → `"order-4565"` between steps | data edge resolves |
| concurrent siblings emitted in either order | same `shape` |
| value consumed but never produced | `origin = UNKNOWN`, no phantom edge |
| two steps sharing `limit=10` | **no** data edge |
| same op, same bindings, twice | flagged redundant |
| two ops with no dependency | flagged parallelizable |

**Coverage is the north star.** What share of traffic the top-N variants
cover. High coverage with few variants means the abstraction works; needing
thousands of variants for 80% means it is too fine and no human can act on it.
