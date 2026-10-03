"""Run evidence graphs and versioned structural fingerprints.

Every observed attempt is its own operation node, so one finite run is a DAG
even when an aggregate map shows a loop. Edges carry a type and provenance:

  type             provenance   may authorise reordering
  contains         declared     no
  dispatches       declared     no (by itself)            inferred when only clocks link them
  consumes         declared     yes: establishes a dependency
  control          declared     yes
  retry_of         declared     establishes ordering
  observed_before  observed     no causal guarantee
  inferred_match   inferred     never

Concurrency inside a dispatch batch is classified from actual intervals:
`concurrent` (strict overlap), `serial` (strictly ordered), or `unknown`
(equal timestamps or missing end times). Overlap never implies independence.

Fingerprints (scoped to the agent's tool vocabulary):
  execution_variant_v3   exact execution identity: model calls, dispatch batches
                         and their overlap class, tools, attempt outcome class,
                         every typed structural edge including observed serial
                         order between tools, retries, terminal shape and
                         evidence class. A->B and B->A executed serially differ;
                         serial, concurrent and unknown scheduling differ.
  tool_strategy_v3       a deliberate abstraction: tools + explicit tool->tool
                         consumes/control/retry + evidence class. Model turns,
                         dispatch batches and observed order are projected out,
                         so a strategy match never means identical execution.

Canonicalisation is exact: colour refinement partitions the graph, then
individualisation-refinement explores tied cells and keeps the lexicographically
smallest serialisation of node labels plus the full typed edge multiset. Ids,
values and timestamps never break a tie. Twin nodes (identical labelled
neighbourhoods) are explored once, which is sound because swapping twins is an
automorphism. The search is bounded by a deterministic state count
(IDENTITY_STATE_LIMIT) and an operational deadline; on exhaustion the run gets
`identity_status=unresolved` and a run-scoped id that is never merged with any
other run. Graphs above SIZE_BOUND nodes are unresolved for the same reason.
"""
from __future__ import annotations

import hashlib
import json
import time

EXEC_VERSION = "execution_variant_v3"
TOOL_VERSION = "tool_strategy_v3"
EXEC_PREFIX = "exv3"
TOOL_PREFIX = "tsv3"
LEGACY_VERSION = "legacy_tool_path_v1"
SIZE_BOUND = 2000
IDENTITY_STATE_LIMIT = 50_000
IDENTITY_DEADLINE_S = 5.0
TOOL_ABSTRACTS = ("model_turns", "dispatch_batches", "scheduling", "observed_order")
OP_KINDS = ("model", "tool", "gate", "routing", "validate", "fallback", "operation",
            "workflow")
STRUCTURAL_EDGES = ("dispatches", "consumes", "control", "retry_of", "observed_before",
                    "contains")


def _h(*parts) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()


def _loads(s):
    if not s:
        return None
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return None


def build(rows: list[dict], now_ns: int | None = None, run_key: str | None = None) -> dict:
    """Evidence graph for one run's canonical rows."""
    rows = sorted(rows, key=lambda r: (r.get("ts_start_ns") or 0, r.get("event_id")))
    root = next((r for r in rows if r["kind"] == "run"), None)
    exc = [r for r in rows if r["kind"] == "exception"]
    ops = [r for r in rows if r["kind"] in OP_KINDS]
    reasons: list[str] = []
    by_span = {(r["trace_id"], r["span_id"]): r for r in rows if r.get("span_id")}
    errors: dict[str, str] = {}
    for e in exc:
        tgt = by_span.get((e["trace_id"], e["span_id"])) if e.get("span_id") else None
        if tgt and tgt["kind"] in OP_KINDS:
            errors[tgt["operation_id"]] = e["error_category"] or "exception"
        elif tgt is None and e.get("span_id"):
            reasons.append("exception_for_unseen_operation")
    nodes, edges = [], []
    for r in ops:
        start, end = r.get("ts_start_ns"), r.get("ts_end_ns")
        status = r.get("status") or "unset"
        if r["operation_id"] in errors:
            status = "error"
        label = _label(r)
        nodes.append({
            "id": r["operation_id"], "kind": r["kind"], "name": r["name"], "label": label,
            "attempt": r.get("attempt") or 1, "status": status,
            "business_error": r.get("business_error"),
            "error": errors.get(r["operation_id"]) or r.get("error_category"),
            "start_ns": start, "end_ns": end,
            "duration_ms": (end - start) / 1e6 if start is not None and end is not None else None,
            "input_tokens": r.get("input_tokens"), "output_tokens": r.get("output_tokens"),
            "cached_tokens": r.get("cached_tokens"), "usage_source": r.get("usage_source"),
            "provider": r.get("provider"), "model": r.get("model"),
            "model_turn_id": r.get("model_turn_id"), "tool_call_id": r.get("tool_call_id"),
            "tool_batch_id": r.get("tool_batch_id"), "workflow_node": r.get("workflow_node"),
            "gate_verdict": r.get("gate_verdict"), "policy_id": r.get("policy_id"),
            "arguments": r.get("arguments"), "content": r.get("content"),
            "content_availability": r.get("content_availability"),
            "span_id": r.get("span_id"), "trace_id": r.get("trace_id"),
            "event_id": r.get("event_id"), "resource": r.get("resource"),
        })
        if r["kind"] == "operation" and r["name"] not in ("aelio.route",):
            reasons.append(f"unknown_operation:{r['name']}")
        if start is None:
            reasons.append("missing_start_time")
        if end is None:
            reasons.append("missing_end_time")
        if r.get("error_category") == "clock_anomaly":
            reasons.append("clock_anomaly")
    node_ids = {n["id"] for n in nodes}
    model_ops = [r for r in ops if r["kind"] == "model"]
    # dispatches
    for r in ops:
        if r["kind"] not in ("tool", "gate"):
            continue
        b = r.get("tool_batch_id")
        if b:
            if b in node_ids:
                edges.append(_edge(b, r["operation_id"], "dispatches", "declared",
                                   "tool_batch_id"))
            else:
                reasons.append("missing_predecessor:dispatch")
        elif model_ops and r.get("ts_start_ns") is not None:
            prior = [m for m in model_ops if (m.get("ts_end_ns") or 0) <= r["ts_start_ns"]]
            if prior:
                m = max(prior, key=lambda x: x.get("ts_end_ns") or 0)
                edges.append(_edge(m["operation_id"], r["operation_id"], "inferred_match",
                                   "inferred", "most recent model call ended before the tool "
                                   "started; no declared batch id"))
                reasons.append("inferred_dispatch")
    # consumes / control / retry / contains
    for r in ops:
        for src in _loads(r.get("consumes")) or []:
            if src in node_ids:
                edges.append(_edge(src, r["operation_id"], "consumes", "declared",
                                   "aelio.consumes"))
            else:
                reasons.append("missing_predecessor:consumes")
        if r.get("retry_of"):
            if r["retry_of"] in node_ids:
                edges.append(_edge(r["retry_of"], r["operation_id"], "retry_of", "declared",
                                   "aelio.retry_of"))
            else:
                reasons.append("missing_predecessor:retry")
        p = r.get("parent_operation_id")
        if p and p in node_ids:
            edges.append(_edge(p, r["operation_id"], "contains", "declared",
                               "parent operation"))
        elif r.get("parent_span_id"):
            parent = by_span.get((r["trace_id"], r["parent_span_id"]))
            if parent is not None and parent["kind"] in OP_KINDS:
                edges.append(_edge(parent["operation_id"], r["operation_id"], "contains",
                                   "declared", "parent span"))
    # model-call sequence: declared if consumes links it, otherwise observed
    seq = sorted(model_ops, key=lambda m: (m.get("ts_start_ns") or 0))
    for a, b in zip(seq, seq[1:]):
        if _reaches(edges, a["operation_id"], b["operation_id"]):
            continue
        if (a.get("ts_end_ns") or 0) <= (b.get("ts_start_ns") or 0) and a.get("ts_end_ns"):
            edges.append(_edge(a["operation_id"], b["operation_id"], "observed_before",
                               "observed", "model call ended before the next began"))
        else:
            reasons.append("uncertain_model_order")
    groups = _batches(nodes, edges)
    for g in groups:
        if g["overlap"] == "serial":
            ts = g["ordered"]
            for x, y in zip(ts, ts[1:]):
                edges.append(_edge(x, y, "observed_before", "observed",
                                   "same dispatch batch executed one after another"))
    if _has_cycle(edges):
        reasons.append("cyclic_evidence")
    run_status = (root or {}).get("run_status")
    if root is None or root.get("ts_end_ns") is None:
        reasons.append("missing_end_marker")
    if not ops:
        reasons.append("no_operations")
    structural = [x for x in reasons if not x.startswith("inferred_dispatch")]
    if structural:
        evidence = "incomplete"
    elif "inferred_dispatch" in reasons:
        evidence = "inferred"
    else:
        evidence = "complete"
    g = {"nodes": nodes, "edges": edges, "groups": groups,
         "completeness": evidence, "reasons": sorted(set(reasons)),
         "run_status": run_status, "truncated": False}
    g.update(fingerprints(g, terminal=_terminal(root), run_key=run_key))
    return g


def _reaches(edges, a, b) -> bool:
    adj: dict[str, list[str]] = {}
    for e in edges:
        if e["type"] in ("dispatches", "consumes", "control", "retry_of"):
            adj.setdefault(e["src"], []).append(e["dst"])
    stack, seen = [a], set()
    while stack:
        x = stack.pop()
        if x == b:
            return True
        if x in seen:
            continue
        seen.add(x)
        stack.extend(adj.get(x, []))
    return False


def _has_cycle(edges) -> bool:
    adj: dict[str, list[str]] = {}
    for e in edges:
        if e["type"] in STRUCTURAL_EDGES:
            adj.setdefault(e["src"], []).append(e["dst"])
    color: dict[str, int] = {}
    for start in list(adj):
        if color.get(start):
            continue
        stack = [(start, iter(adj.get(start, [])))]
        color[start] = 1
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                color[node] = 2
                stack.pop()
            elif color.get(nxt) == 1:
                return True
            elif not color.get(nxt):
                color[nxt] = 1
                stack.append((nxt, iter(adj.get(nxt, []))))
    return False


def _terminal(root) -> str:
    if not root:
        return "unknown"
    return root.get("run_status") or "unknown"


def _label(r: dict) -> str:
    k = r["kind"]
    if k == "model":
        return "model"
    if k == "gate":
        v = r.get("gate_verdict") or "decision"
        return f"gate:{v}:{r['name']}"
    if k == "tool":
        return f"tool:{r['name']}"
    return f"{k}:{r['name']}"


def _edge(src, dst, etype, provenance, reason) -> dict:
    return {"src": src, "dst": dst, "type": etype, "provenance": provenance, "reason": reason}


def _batches(nodes, edges) -> list[dict]:
    by_id = {n["id"]: n for n in nodes}
    groups: dict[str, list[str]] = {}
    for e in edges:
        if e["type"] == "dispatches":
            groups.setdefault(e["src"], []).append(e["dst"])
    out = []
    for src, members in groups.items():
        tools = [by_id[m] for m in members if by_id[m]["kind"] == "tool"]
        out.append({"batch_id": src, "members": members,
                    "overlap": overlap([(t["start_ns"], t["end_ns"]) for t in tools]),
                    "ordered": [t["id"] for t in sorted(
                        tools, key=lambda t: (t["start_ns"] or 0, t["label"]))]})
    return out


def overlap(intervals) -> str:
    """Classify a batch's execution from intervals: single/serial/concurrent/unknown."""
    if len(intervals) < 2:
        return "single"
    if any(s is None or e is None for s, e in intervals):
        return "unknown"
    iv = sorted(intervals)
    starts = [s for s, _ in iv]
    if len(set(starts)) < len(starts):
        return "unknown"
    concurrent = any(iv[i + 1][0] < iv[i][1] for i in range(len(iv) - 1))
    if concurrent:
        return "concurrent"
    if all(iv[i][1] <= iv[i + 1][0] for i in range(len(iv) - 1)):
        return "serial"
    return "unknown"


class Unresolved(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def canonical_form(labels: dict[str, str], edges: list[tuple[str, str, str]],
                   state_limit: int = IDENTITY_STATE_LIMIT,
                   deadline_s: float = IDENTITY_DEADLINE_S) -> dict:
    """Exact canonical serialisation of a labelled, typed, directed multigraph.

    Returns {status: resolved, form, digest, order, states} or
    {status: unresolved, reason, states}. Two graphs are isomorphic (respecting
    labels and edge types and multiplicity) iff their resolved forms are equal.
    """
    nodes = sorted(labels)
    outs: dict[str, list] = {n: [] for n in nodes}
    ins: dict[str, list] = {n: [] for n in nodes}
    for s, d, t in edges:
        outs[s].append((t, d))
        ins[d].append((t, s))
    twin_sig = {n: (tuple(sorted(outs[n])), tuple(sorted(ins[n]))) for n in nodes}
    stop_at = time.monotonic() + deadline_s
    st = {"states": 0, "best": None}

    def refine(colors):
        k = len(set(colors.values()))
        while True:
            nxt = {n: _h(colors[n], "|".join(sorted(f"{t}>{colors[d]}" for t, d in outs[n])),
                         "|".join(sorted(f"{t}<{colors[s]}" for t, s in ins[n])))[:32]
                   for n in nodes}
            k2 = len(set(nxt.values()))
            if k2 == k:
                return colors
            colors, k = nxt, k2

    def serialise(order):
        idx = {n: i for i, n in enumerate(order)}
        return json.dumps([[labels[n] for n in order],
                           sorted([idx[s], t, idx[d]] for s, d, t in edges)],
                          separators=(",", ":"))

    def search(colors, depth):
        st["states"] += 1
        if st["states"] > state_limit:
            raise Unresolved(f"canonical search exceeded {state_limit} states")
        if time.monotonic() > stop_at:
            raise Unresolved(f"canonical search exceeded the {deadline_s}s deadline")
        colors = refine(colors)
        cells: dict[str, list[str]] = {}
        for n in nodes:
            cells.setdefault(colors[n], []).append(n)
        tied = [(len(m), c, m) for c, m in cells.items() if len(m) > 1]
        if not tied:
            order = sorted(nodes, key=colors.get)
            form = serialise(order)
            if st["best"] is None or form < st["best"][0]:
                st["best"] = (form, order)
            return
        _, colour, members = min(tied)
        seen_twins = set()
        for v in members:
            if twin_sig[v] in seen_twins:
                continue
            seen_twins.add(twin_sig[v])
            c2 = dict(colors)
            c2[v] = _h(colour, "individualised", depth)[:32]
            search(c2, depth + 1)

    try:
        search({n: _h("label", labels[n])[:32] for n in nodes}, 0)
    except Unresolved as e:
        return {"status": "unresolved", "reason": e.reason, "states": st["states"]}
    form, order = st["best"]
    return {"status": "resolved", "form": form, "digest": _h(form), "order": order,
            "states": st["states"]}


def _outcome(n: dict) -> str:
    if n["status"] == "error":
        return "error"
    if n.get("business_error"):
        return "business_error"
    return "ok" if n["status"] in ("ok", "unset") else n["status"]


def fingerprints(g: dict, terminal: str = "unknown", run_key: str | None = None,
                 state_limit: int = IDENTITY_STATE_LIMIT) -> dict:
    """Execution variant (exact) and tool strategy (declared abstraction) for one graph.

    `run_key` scopes the id given to an unresolved graph, so unresolved runs are
    never merged with each other.
    """
    nodes, edges = g["nodes"], g["edges"]
    run_scope = run_key or _h(*sorted(n["id"] for n in nodes))
    term = terminal if terminal in ("completed", "waiting_input", "failed", "cancelled",
                                    "limit_reached", "interrupted") else "unknown"
    base = {"preview": preview(g, term), "legacy_fingerprint": legacy(nodes)}
    if len(nodes) > SIZE_BOUND:
        reason = f"more than {SIZE_BOUND} operations"
        return {**base, **_unresolved(run_scope, g, term, reason)}
    overlap_of = {grp["batch_id"]: grp["overlap"] for grp in g["groups"]}
    labels = {}
    for n in nodes:
        lab = f"{n['label']}|{_outcome(n)}"
        if n["kind"] == "model" or n["id"] in overlap_of:
            lab = f"{lab}|fan={overlap_of.get(n['id'], 'none')}"
        labels[n["id"]] = lab
    labels["__end__"] = f"end:{term}"
    ex_edges = [(e["src"], e["dst"], e["type"]) for e in edges
                if e["type"] in STRUCTURAL_EDGES + ("inferred_match",)
                and e["src"] in labels and e["dst"] in labels]
    sinks = {n["id"] for n in nodes} - {s for s, _, _ in ex_edges}
    for s in sorted(sinks):
        ex_edges.append((s, "__end__", "terminal"))
    ex = canonical_form(labels, ex_edges, state_limit=state_limit)
    tool_nodes = {n["id"]: n["label"] for n in nodes if n["kind"] in ("tool", "gate")}
    t_edges = [(e["src"], e["dst"], e["type"]) for e in edges
               if e["type"] in ("consumes", "control", "retry_of")
               and e["src"] in tool_nodes and e["dst"] in tool_nodes]
    tl = canonical_form(tool_nodes, t_edges, state_limit=state_limit) if tool_nodes else \
        {"status": "resolved", "digest": _h("empty"), "form": "[]"}
    if ex["status"] != "resolved" or tl["status"] != "resolved":
        reason = ex.get("reason") or tl.get("reason")
        return {**base, **_unresolved(run_scope, g, term, reason)}
    exec_id = f"{EXEC_PREFIX}_{_h(EXEC_VERSION, g['completeness'], ex['digest'])[:16]}"
    tool_id = f"{TOOL_PREFIX}_{_h(TOOL_VERSION, g['completeness'], tl['digest'])[:16]}"
    return {**base, "exec_variant": exec_id, "tool_variant": tool_id,
            "identity_status": "resolved", "identity_reason": None,
            "fingerprint_status": "ok",
            "exec_canonical": ex["form"], "tool_canonical": tl["form"],
            "exec_structure": {"version": EXEC_VERSION, "evidence": g["completeness"],
                               "terminal": term, "nodes": sorted(labels.values()),
                               "edges": sorted(f"{labels[s]} -{t}-> {labels[d]}"
                                               for s, d, t in ex_edges),
                               "search_states": ex["states"]},
            "tool_structure": {"version": TOOL_VERSION, "evidence": g["completeness"],
                               "nodes": sorted(tool_nodes.values()),
                               "edges": sorted(f"{tool_nodes[s]} -{t}-> {tool_nodes[d]}"
                                               for s, d, t in t_edges),
                               "abstracts": list(TOOL_ABSTRACTS),
                               "explanation": "tools and their declared data/control/retry "
                               "relations only; model turns, batching and observed order are "
                               "projected out, so equal strategies may execute differently"}}


def _unresolved(run_scope: str, g: dict, term: str, reason: str) -> dict:
    rid = _h("unresolved", EXEC_VERSION, run_scope)[:16]
    return {"exec_variant": f"{EXEC_PREFIX}u_{rid}", "tool_variant": f"{TOOL_PREFIX}u_{rid}",
            "identity_status": "unresolved", "identity_reason": reason,
            "fingerprint_status": f"unresolved:{reason}",
            "exec_canonical": None, "tool_canonical": None,
            "exec_structure": {"version": EXEC_VERSION, "evidence": g["completeness"],
                               "terminal": term, "unresolved": reason,
                               "nodes": sorted(n["label"] for n in g["nodes"])[:400],
                               "edges": []},
            "tool_structure": {"version": TOOL_VERSION, "evidence": g["completeness"],
                               "unresolved": reason, "abstracts": list(TOOL_ABSTRACTS),
                               "nodes": sorted(n["label"] for n in g["nodes"]
                                               if n["kind"] in ("tool", "gate"))[:400],
                               "edges": []}}


def legacy(nodes) -> str:
    """The pre-v2 LLM-neutral identity: tool names in time order (compatibility only)."""
    path = [n["name"] for n in sorted(nodes, key=lambda n: (n["start_ns"] or 0))
            if n["kind"] == "tool"]
    return f"{LEGACY_VERSION}:{_h('|'.join(path))[:16]}"


def preview(g: dict, terminal: str) -> str:
    nodes = sorted(g["nodes"], key=lambda n: (n["start_ns"] or 0, n["label"]))
    batch_of = {}
    over = {}
    for grp in g["groups"]:
        for m in grp["members"]:
            batch_of[m] = grp["batch_id"]
        over[grp["batch_id"]] = grp["overlap"]
    parts, seen_batches = [], set()
    sym = {"concurrent": " ∥ ", "serial": " ; ", "unknown": " ? ", "single": ""}
    retry = {}
    for n in nodes:
        if n["kind"] == "tool" and n["attempt"] and n["attempt"] > 1:
            retry[n["id"]] = n["attempt"]
    for n in nodes:
        if n["id"] in batch_of and batch_of[n["id"]] in seen_batches:
            continue
        if n["kind"] == "model" or n["id"] in over:
            if n["kind"] == "model":
                parts.append("LLM")
            members = [m for m in nodes if batch_of.get(m["id"]) == n["id"]]
            if members:
                seen_batches.add(n["id"])
                names = [_short(m, retry) for m in members]
                parts.append(names[0] if len(names) == 1 else
                             "[" + sym[over[n["id"]]].join(names) + "]")
        elif n["kind"] in ("tool", "gate", "validate", "routing", "fallback"):
            parts.append(_short(n, retry))
    parts.append({"completed": "done", "waiting_input": "wait"}.get(terminal, terminal))
    return " → ".join(parts)


def _short(n, retry) -> str:
    if n["kind"] == "gate":
        return f"⛔{n['name']}"
    s = n["name"]
    if n["kind"] in ("validate", "routing", "fallback"):
        s = n["kind"]
    if n["id"] in retry:
        s += f"#{retry[n['id']]}"
    if n["status"] == "error" or n.get("business_error"):
        s += "!"
    return s
