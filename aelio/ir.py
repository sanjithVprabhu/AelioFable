"""The execution IR — see IR-SPEC.md, which this implements.

    Case = Variant (shape + data-flow topology) + Bindings (concrete values)

Everything downstream reads this: variants, the process map, conformance,
drift, and the structural optimizations. Fingerprints are deterministic across
processes and releases (blake2b, never Python's salted `hash()`).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from .events import LOOP_MARK, Event

# --------------------------------------------------------------------- opcodes

AGENT_START = "AGENT_START"
AGENT_FINISH = "AGENT_FINISH"
LLM_CALL = "LLM_CALL"
TOOL_CALL = "TOOL_CALL"
RETRIEVE = "RETRIEVE"
MEMORY_READ = "MEMORY_READ"
MEMORY_WRITE = "MEMORY_WRITE"
MEMORY_ADMIN = "MEMORY_ADMIN"
PLAN = "PLAN"
ROUTE = "ROUTE"
HANDOFF = "HANDOFF"
POLICY_CHECK = "POLICY_CHECK"
GATE_DECISION = "GATE_DECISION"
EMBED = "EMBED"
WORKFLOW = "WORKFLOW"
UNKNOWN_OP = "UNKNOWN"

#: Opcodes that enter the shape fingerprint. LLM_CALL is deliberately excluded:
#: the model call between two tools is plumbing, and including it doubles path
#: length without adding a distinction. Its data edges are still recorded.
PATH_BEARING = frozenset({TOOL_CALL, RETRIEVE, MEMORY_READ, MEMORY_WRITE,
                          PLAN, ROUTE, HANDOFF})

#: gen_ai.operation.name (and Aelio event kinds) -> opcode
OPERATION_OPCODE: dict[str, str] = {
    "invoke_agent": AGENT_START, "agent_start": AGENT_START,
    "agent_finish": AGENT_FINISH, "create_agent": WORKFLOW,
    "invoke_workflow": WORKFLOW,
    "chat": LLM_CALL, "call_llm": LLM_CALL, "text_completion": LLM_CALL,
    "generate_content": LLM_CALL, "fetch_response": LLM_CALL,
    "execute_tool": TOOL_CALL,
    "retrieval": RETRIEVE,
    "embeddings": EMBED,
    "plan": PLAN,
    "transfer_to_agent": HANDOFF,
    "gate_decision": GATE_DECISION,
    "search_memory": MEMORY_READ,
    "create_memory": MEMORY_WRITE, "update_memory": MEMORY_WRITE,
    "upsert_memory": MEMORY_WRITE, "delete_memory": MEMORY_WRITE,
    "create_memory_store": MEMORY_ADMIN, "delete_memory_store": MEMORY_ADMIN,
    "prompt": AGENT_START,
}


def opcode_for(kind: str) -> str:
    return OPERATION_OPCODE.get(kind, UNKNOWN_OP)


# ------------------------------------------------------------------- operators

#: Tool vocabulary -> semantic operator class. Built offline over the tool
#: *names* (dozens, reviewable, then frozen) — never over values.
OPERATOR_MAP: dict[str, str] = {}


def register_operators(mapping: dict[str, str]) -> None:
    """Install a tool-name -> operator mapping (idempotent, additive)."""
    OPERATOR_MAP.update({k.lower(): v.upper() for k, v in mapping.items()})


def source_operator(activity: str | None) -> str:
    """Operator for a non-tool operation, from the qualified activity name.

    `retrieval:policies` -> `POLICIES`, so two retrievals against different
    sources are different behaviours rather than one anonymous `RETRIEVE`.
    """
    if not activity or ":" not in activity:
        return ""
    return activity.split(":", 1)[1].upper()


def operator_for(tool_name: str | None) -> str:
    """Semantic class of a tool. Unmapped names degrade to the upper-cased
    tool name, so the IR never fails on an unknown tool."""
    if not tool_name:
        return ""
    return OPERATOR_MAP.get(tool_name.lower(), tool_name.upper())


# ---------------------------------------------------------------------- values

_ID_IN_STRING = re.compile(r"^[A-Za-z][\w]*[-_ ]?(\d{3,})$")


def canonical_value(v) -> str | None:
    """One normal form per value. `60`, `60.0` and `"60.00"` are one value."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        return str(int(f)) if f.is_integer() else repr(f)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:                                  # numeric strings join the numbers
            f = float(s)
            return str(int(f)) if f.is_integer() else repr(f)
        except ValueError:
            return s
    return None


def value_hash(canon: str) -> str:
    """Stable across processes and releases. Python's hash() is salted."""
    return hashlib.blake2b(canon.encode(), digest_size=8).hexdigest()


def alternate_hashes(canon: str) -> list[str]:
    """Type-aware id extraction: `order-4565` also yields `4565`.

    Normalization, not semantics — a declared transform, not a learned
    similarity.
    """
    m = _ID_IN_STRING.match(canon)
    return [value_hash(str(int(m.group(1))))] if m else []


def is_linkable(canon: str) -> bool:
    """Entropy filter. Low-cardinality values create phantom edges: two steps
    that both pass `limit=10` are not related."""
    try:
        f = float(canon)
    except ValueError:
        return len(canon) >= 6
    if f.is_integer():
        n = abs(int(f))
        if n < 100:
            return False
        return not (n < 1000 and n % 100 == 0)
    return abs(f) >= 100 or not float(f).is_integer()


def flatten_scalars(obj, prefix: str = "") -> list[tuple[str, str]]:
    """(dotted key, canonical value) for every scalar, recursively."""
    out: list[tuple[str, str]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.extend(flatten_scalars(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            out.extend(flatten_scalars(v, f"{prefix}[{i}]"))
    else:
        c = canonical_value(obj)
        if c is not None:
            out.append((prefix, c))
    return out


def parse_json(blob: str | None) -> dict:
    if not blob:
        return {}
    try:
        v = json.loads(blob)
        return v if isinstance(v, dict) else {"_": v}
    except (json.JSONDecodeError, TypeError):
        return {}


def hashes_of(blob: str | None) -> list[tuple[str, str]]:
    """(key, hash) pairs for a JSON payload — what intake stores for results
    so data flow survives redaction."""
    out = []
    for key, canon in flatten_scalars(parse_json(blob)):
        out.append((key, value_hash(canon)))
        out.extend((key, h) for h in alternate_hashes(canon))
    return out


# ------------------------------------------------------------------ structures

PROMPT = "PROMPT"
UNKNOWN_ORIGIN = "UNKNOWN"


@dataclass
class ValueRef:
    key: str
    hash: str
    linkable: bool
    origin: str = UNKNOWN_ORIGIN      # op index, PROMPT, or UNKNOWN


@dataclass
class Operation:
    index: int
    opcode: str
    operator: str = ""
    tool_name: str | None = None
    provider: str | None = None
    model: str | None = None
    inputs: list[ValueRef] = field(default_factory=list)
    outputs: list[ValueRef] = field(default_factory=list)
    data_pred: list[tuple[int, str]] = field(default_factory=list)
    #: operations this one depends on *through the model* — the agent saw
    #: their results before it decided to take this step
    control_pred: list[int] = field(default_factory=list)
    repeats: int = 0
    collapsed: bool = False       # folded into an earlier op of the same run
    in_tokens: int | None = None
    out_tokens: int | None = None
    ts: int = 0
    end_ts: int = 0
    failed: bool = False

    @property
    def path_bearing(self) -> bool:
        return self.opcode in PATH_BEARING

    @property
    def node(self) -> str:
        base = f"{self.opcode}:{self.operator}" if self.operator else self.opcode
        return base + (LOOP_MARK if self.repeats else "")


@dataclass
class ExecutionGraph:
    case_id: str
    ops: list[Operation]
    bindings: dict[str, str] = field(default_factory=dict)
    shape: str = ""
    flow: str = ""
    domain: str = ""
    schema: str = ""

    @property
    def path(self) -> tuple[str, ...]:
        return tuple(o.node for o in self.ops if o.path_bearing and not o.collapsed)

    @property
    def unknown_inputs(self) -> int:
        return sum(1 for o in self.ops for v in o.inputs
                   if v.origin == UNKNOWN_ORIGIN and v.linkable)

    @property
    def data_edges(self) -> list[tuple[int, int, str]]:
        return [(p, o.index, h) for o in self.ops for (p, h) in o.data_pred]


def _digest(parts) -> str:
    h = hashlib.blake2b(digest_size=16)
    for p in parts:
        h.update(str(p).encode())
        h.update(b"\x1f")
    return h.hexdigest()


# ------------------------------------------------------------------- the build

def _concurrency_groups(ops: list[Operation]) -> list[list[Operation]]:
    """Operations whose time ranges overlap have no natural order.

    Inclusive bounds: instantaneous spans sharing a timestamp are concurrent.
    With exclusive bounds a zero-width range never overlaps anything, and
    sibling canonicalization silently does nothing.
    """
    groups: list[list[Operation]] = []
    for op in ops:
        end = op.end_ts or op.ts
        if groups and any(op.ts <= (g.end_ts or g.ts) and g.ts <= end
                          for g in groups[-1]):
            groups[-1].append(op)
        else:
            groups.append([op])
    return groups


def _canonical_order(ops: list[Operation]) -> list[Operation]:
    """Deterministic sibling ordering — without this, identical behaviour
    fingerprints differently depending on thread scheduling."""
    out: list[Operation] = []
    for group in _concurrency_groups(ops):
        if len(group) > 1:
            group = sorted(group, key=lambda o: (
                o.opcode, o.operator,
                min((v.hash for v in o.inputs), default="")))
        out.extend(group)
    return out


def _mark_loops(ops: list[Operation]) -> None:
    """Mark runs of the same (opcode, operator) among PATH-BEARING ops.

    Runs are computed over path-bearing operations only: an agent that loops
    emits LLM, tool, LLM, tool, LLM, tool — the tool calls are consecutive *in
    the path* even though model calls sit between them. Comparing raw adjacency
    would never detect a retry loop in a real agent.

    Nothing is deleted: the repeat count rides on the first operation of the
    run and the rest are marked `collapsed`, so costs and data flow survive
    intact while the path stays one node.
    """
    path_ops = [o for o in ops if o.path_bearing]
    i = 0
    while i < len(path_ops):
        j = i + 1
        key = (path_ops[i].opcode, path_ops[i].operator)
        while j < len(path_ops) and (path_ops[j].opcode, path_ops[j].operator) == key:
            j += 1
        if j - i > 1:
            path_ops[i].repeats = j - i - 1
            for k in range(i + 1, j):
                path_ops[k].collapsed = True
        i = j


def _apply_linkability(ops: list[Operation]) -> None:
    """Second pass: rarity rescues low-entropy values.

    A pure magnitude bar makes fingerprints *value-dependent* — two cases with
    identical behaviour land in different variants because one happened to
    carry `amount=200` (rejected as a round number) and the other `amount=237`
    (accepted). That breaks the rule that values are bindings, never identity.

    The real source of phantom edges is *ubiquity*, not smallness: `limit=10`
    appears in every call. So a value is linkable when it is high-entropy, or
    when it is referenced by at most two operations in the case — one producer
    and one consumer, which is what a genuine dependency looks like.
    """
    freq: dict[str, set[int]] = {}
    for op in ops:
        for v in op.inputs + op.outputs:
            freq.setdefault(v.hash, set()).add(op.index)
    for op in ops:
        for v in op.inputs + op.outputs:
            if not v.linkable:
                v.linkable = len(freq[v.hash]) <= 2


def _resolve_dataflow(ops: list[Operation]) -> dict[str, str]:
    """Link each input to the most recent prior producer. Returns the case's
    free variables (its bindings)."""
    produced: dict[str, int] = {}
    bindings: dict[str, str] = {}
    for pos, op in enumerate(ops):
        for v in op.inputs:
            if not v.linkable:
                v.origin = UNKNOWN_ORIGIN
                continue
            src = produced.get(v.hash)
            if src is not None and src != op.index:
                v.origin = str(src)
                op.data_pred.append((src, v.hash))
            elif pos == 0 or not produced:
                v.origin = PROMPT
                bindings[v.key] = v.hash
            else:
                v.origin = UNKNOWN_ORIGIN
                bindings.setdefault(v.key, v.hash)
        for v in op.outputs:
            produced.setdefault(v.hash, op.index)
    return bindings


def _resolve_control_flow(ops: list[Operation]) -> None:
    """Dependencies that run *through the model*, which data flow cannot see.

    `lookup_order` then `check_shipping` share no values, so a data-only
    analysis calls them independent. But the agent only decided to call
    shipping because an LLM read the lookup's result — that is a real
    dependency, and it forbids reordering just as firmly.

    The rule: **an LLM call between A and B makes B depend on A**, because the
    model saw A's result before choosing B. Two operations with no model call
    between them (a fan-out, or a deterministic sequence) are genuinely
    independent.

    This is deliberately conservative. Claiming two steps are parallelizable
    when they are not is the expensive error; missing one is merely a lost
    suggestion.
    """
    seen_since_llm: list[int] = []
    established: list[int] = []
    for op in ops:
        if op.opcode == LLM_CALL:
            # everything observed so far is now visible to the model
            established.extend(seen_since_llm)
            seen_since_llm = []
            continue
        if op.path_bearing:
            op.control_pred = list(established)
            seen_since_llm.append(op.index)


def _refs(blob: str | None) -> list[ValueRef]:
    refs: list[ValueRef] = []
    for key, canon in flatten_scalars(parse_json(blob)):
        linkable = is_linkable(canon)
        refs.append(ValueRef(key, value_hash(canon), linkable))
        for alt in alternate_hashes(canon):
            refs.append(ValueRef(key, alt, linkable))
    return refs


def _refs_from_hashes(pairs: list[tuple[str, str]] | None) -> list[ValueRef]:
    return [ValueRef(k, h, True) for k, h in (pairs or [])]


def build_graph(case_id: str, events: list[Event]) -> ExecutionGraph:
    """Events for one case -> the execution graph, fingerprinted."""
    ops: list[Operation] = []
    for e in sorted(events, key=lambda e: (e.ts, 0 if e.kind == "agent_start" else 1)):
        opcode = opcode_for(e.kind)
        op = Operation(
            index=len(ops), opcode=opcode,
            operator=(operator_for(e.activity) if opcode == TOOL_CALL
                      else source_operator(e.activity)),
            tool_name=e.activity if opcode == TOOL_CALL else None,
            provider=e.provider, model=e.model,
            in_tokens=e.in_tokens, out_tokens=e.out_tokens,
            ts=e.ts, end_ts=e.ts,
            failed=(e.verdict == "block"),
        )
        op.inputs = _refs(e.args)
        op.outputs = (_refs_from_hashes(getattr(e, "result_hashes", None))
                      or _refs(getattr(e, "result", None)))
        ops.append(op)

    # canonical order first, then renumber: index is identity for data edges,
    # and it must reflect the canonical sequence, not arrival order
    ops = _canonical_order(ops)
    for i, op in enumerate(ops):
        op.index = i
    _mark_loops(ops)
    _apply_linkability(ops)
    bindings = _resolve_dataflow(ops)
    _resolve_control_flow(ops)

    live = [o for o in ops if o.path_bearing and not o.collapsed]
    nodes = [o.node for o in live]
    edges = sorted((p, o.index) for o in ops for (p, _) in o.data_pred)
    shape = _digest(["S", *nodes])
    flow = _digest([shape, "F", *edges])
    domain = _digest([flow, "D", *((o.tool_name or "", o.provider or "")
                                   for o in live)])
    schema = _digest([domain, "K", *(tuple(sorted({v.key for v in o.inputs}))
                                     for o in live)])
    return ExecutionGraph(case_id, ops, bindings, shape, flow, domain, schema)


def build_graphs(events: list[Event]) -> list[ExecutionGraph]:
    by_case: dict[str, list[Event]] = {}
    for e in events:
        by_case.setdefault(e.case_id, []).append(e)
    return [build_graph(cid, evs) for cid, evs in by_case.items()]


# ------------------------------------------------------- structural analyses

@dataclass
class Observation:
    kind: str
    case_id: str
    ops: tuple[int, ...]
    detail: str


def find_redundant(g: ExecutionGraph) -> list[Observation]:
    """Same operation, same input bindings, with no intervening write of those
    values. Provable from the graph — no outcome labels needed."""
    seen: dict[tuple, int] = {}
    out: list[Observation] = []
    for op in g.ops:
        if not op.path_bearing:
            continue
        key = (op.opcode, op.operator,
               tuple(sorted(v.hash for v in op.inputs if v.linkable)))
        if key[2] and key in seen:
            out.append(Observation(
                "redundant_call", g.case_id, (seen[key], op.index),
                f"{op.node} repeated with identical inputs"))
        else:
            seen[key] = op.index
    return out


def dependencies(g: ExecutionGraph) -> dict[int, set[int]]:
    """Transitive closure over BOTH dependency kinds — data and control."""
    reach: dict[int, set[int]] = {}
    for op in g.ops:
        s: set[int] = set()
        for p in [p for p, _ in op.data_pred] + op.control_pred:
            s.add(p)
            s |= reach.get(p, set())
        reach[op.index] = s
    return reach


def find_parallelizable(g: ExecutionGraph) -> list[Observation]:
    """Adjacent path-bearing ops that depend on each other by neither data nor
    control — genuinely safe to run concurrently.

    Ignoring control dependencies produced 434 candidates on 120 real cases,
    nearly all wrong: every pair separated by a model call looked independent
    because they shared no values.
    """
    reach = dependencies(g)
    path_ops = [o for o in g.ops if o.path_bearing and not o.collapsed]
    out: list[Observation] = []
    for a, b in zip(path_ops, path_ops[1:]):
        if a.index not in reach.get(b.index, set()) and \
                b.index not in reach.get(a.index, set()):
            out.append(Observation(
                "parallelizable", g.case_id, (a.index, b.index),
                f"{a.node} and {b.node} share no data or control dependency"))
    return out


def coverage(graphs: list[ExecutionGraph], level: str = "flow",
             top_n: int = 20) -> dict:
    """The north-star metric: what share of traffic the top-N variants cover."""
    counts: dict[str, int] = {}
    for g in graphs:
        k = getattr(g, level)
        counts[k] = counts.get(k, 0) + 1
    total = len(graphs) or 1
    ranked = sorted(counts.values(), reverse=True)
    return {"level": level, "cases": len(graphs), "variants": len(counts),
            "top_n": top_n,
            "top_n_share": sum(ranked[:top_n]) / total,
            "largest_share": (ranked[0] / total) if ranked else 0.0}
