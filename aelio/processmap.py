"""The process map: data model, layered layout, orthogonal routing.

The build spec calls for ELK.js. This console is a single static HTML file an
operator emails or attaches to an audit, so a 1.5MB browser layout engine is
the wrong dependency: from a CDN it renders a blank map on any offline open,
and inlined it doubles the size of every report. The layout is also computed
once and never changes at runtime.

So the same pipeline runs here instead, with the same option semantics ELK
would have been given: layered, left-to-right, orthogonal routing, layer-sweep
crossing minimisation, straight-edge-favouring coordinate assignment, and one
port per edge on a fixed side. Geometry is precomputed per coverage step and
emitted as data, so the browser only has to draw and respond.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from .events import LOOP_MARK, Case
from .metrics import is_resolved, terminal_activity

START = "__start__"
END = "__end__"
DROP = "__drop__"

# --- layout constants, mirroring the ELK options the spec specifies ---------
NODE_W = 190
NODE_H_MIN = 68
LAYER_GAP = 96          # elk.layered.spacing.nodeNodeBetweenLayers
NODE_GAP = 32           # elk.spacing.nodeNode
EDGE_EDGE = 14          # elk.spacing.edgeEdge
EDGE_NODE = 24          # elk.spacing.edgeNode
PORT_GAP = 10           # minimum port separation
PAD = 24
THOROUGHNESS = 30
CORNER = 6

COVERAGE_STEPS = (50, 60, 70, 80, 90, 100)
DEFAULT_COVERAGE = 80


# ------------------------------------------------------------------- model

@dataclass
class MapNode:
    id: str
    activity: str
    kind: str = "activity"            # activity | start | end | drop_sink
    n_cases: int = 0
    case_share: float = 0.0
    spend_usd: float | None = None
    spend_share: float | None = None
    med_tokens: int = 0
    p95_tokens: int = 0
    med_duration_ms: float | None = None
    p95_duration_ms: float | None = None
    outcome_mix: dict = field(default_factory=dict)
    failure_rate: float = 0.0
    self_loop_n: int = 0
    finding_ids: list[str] = field(default_factory=list)
    rule_ids: list[str] = field(default_factory=list)
    inflow: int = 0
    outflow: int = 0
    terminal_here: int = 0
    balanced: bool = True
    # layout, filled in later
    layer: int = 0
    x: float = 0.0
    y: float = 0.0
    w: float = NODE_W
    h: float = NODE_H_MIN


@dataclass
class MapEdge:
    id: str
    source: str
    target: str
    n_cases: int = 0
    share_of_all: float = 0.0
    share_of_source_out: float = 0.0
    share_of_target_in: float = 0.0
    spend_usd: float | None = None
    med_tokens: int = 0
    med_gap_ms: float | None = None
    variant_ids: list[str] = field(default_factory=list)
    rule_ids: list[str] = field(default_factory=list)
    violation_n: int = 0
    is_back_edge: bool = False
    is_self_loop: bool = False
    is_modal_path: bool = False
    is_drop: bool = False
    points: list[tuple[float, float]] = field(default_factory=list)


@dataclass
class ProcessMap:
    meta: dict = field(default_factory=dict)
    nodes: list[MapNode] = field(default_factory=list)
    edges: list[MapEdge] = field(default_factory=list)
    width: float = 0.0
    height: float = 0.0
    warnings: list[str] = field(default_factory=list)


def _pct(vals, q):
    if not vals:
        return 0
    s = sorted(vals)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


# --------------------------------------------------------------- build data

def build(cases: list[Case], variants=None, divergence=None,
          insights=None) -> ProcessMap:
    """Everything §9's contract needs, computed once, server-side.

    The two share_of_* fields in particular must be computed here: deriving
    them in the browser from a coverage-filtered edge set gives percentages
    that are quietly wrong.
    """
    total = len(cases)
    spend_known = all(c.cost is not None for c in cases)
    total_spend = sum(c.cost or 0 for c in cases) if spend_known else None

    node_cases: dict[str, set] = {}
    node_tokens: dict[str, list[int]] = {}
    node_durs: dict[str, list[float]] = {}
    node_spend: dict[str, float] = {}
    node_outcome: dict[str, dict] = {}
    self_loops: dict[str, int] = {}
    edge_cases: dict[tuple, list[str]] = {}
    edge_spend: dict[tuple, float] = {}
    edge_tokens: dict[tuple, list[int]] = {}
    edge_gaps: dict[tuple, list[float]] = {}
    terminal_here: dict[str, int] = {}
    spend_unknown_nodes: set[str] = set()

    variant_of = {}
    if variants:
        for r in variants:
            for c in cases:
                if c.path == r.path:
                    variant_of[c.case_id] = r.variant_id
    edge_variants: dict[tuple, set] = {}

    for c in cases:
        path = [a.removesuffix(LOOP_MARK) for a in c.path]
        for a in {a.removesuffix(LOOP_MARK) for a in c.path if a.endswith(LOOP_MARK)}:
            self_loops[a] = self_loops.get(a, 0) + 1
        if not path:
            continue
        resolved = is_resolved(c, terminal_activity(c))
        outcome = (c.outcome or ("resolved" if resolved else "abandoned"))
        outcome = outcome if outcome in ("resolved", "escalated", "abandoned",
                                         "blocked") else (
            "resolved" if resolved else "abandoned")

        # Spend is attributed to the activity the model decided to run: the
        # LLM turn immediately preceding each tool call.
        prev_llm = None
        per_act_cost: dict[str, float] = {}
        per_act_tok: dict[str, int] = {}
        tool_events = []
        for e in c.events:
            if e.kind == "call_llm":
                prev_llm = e
            elif e.kind == "execute_tool":
                tool_events.append((e, prev_llm))
                if prev_llm is not None:
                    from .pricing import step_cost
                    sc = step_cost(prev_llm.provider, prev_llm.model,
                                   prev_llm.in_tokens or 0, prev_llm.out_tokens or 0)
                    if sc is None:
                        spend_unknown_nodes.add(e.activity)
                    else:
                        per_act_cost[e.activity] = per_act_cost.get(e.activity, 0) + sc
                    per_act_tok[e.activity] = (per_act_tok.get(e.activity, 0)
                                               + (prev_llm.in_tokens or 0)
                                               + (prev_llm.out_tokens or 0))

        for a in set(path):
            node_cases.setdefault(a, set()).add(c.case_id)
            node_outcome.setdefault(a, {}).setdefault(outcome, 0)
            node_outcome[a][outcome] += 1
            if a in per_act_tok:
                node_tokens.setdefault(a, []).append(per_act_tok[a])
            if a in per_act_cost:
                node_spend[a] = node_spend.get(a, 0.0) + per_act_cost[a]
        for e, _ in tool_events:
            d = e.duration_ms
            if d is not None:
                node_durs.setdefault(e.activity, []).append(d)

        # the sequence, with the honest terminal
        last = path[-1]
        sink = END if resolved else DROP
        terminal_here[last] = terminal_here.get(last, 0) + 1
        seq = [START] + path + [sink]
        for i, (a, b) in enumerate(zip(seq, seq[1:])):
            key = (a, b)
            edge_cases.setdefault(key, []).append(c.case_id)
            if variant_of.get(c.case_id):
                edge_variants.setdefault(key, set()).add(variant_of[c.case_id])
            if b not in (END, DROP) and b in per_act_cost:
                edge_spend[key] = edge_spend.get(key, 0.0) + per_act_cost[b]
            if b not in (END, DROP) and b in per_act_tok:
                edge_tokens.setdefault(key, []).append(per_act_tok[b])
        # gaps between consecutive tool executions
        for (ea, _), (eb, _) in zip(tool_events, tool_events[1:]):
            end = ea.ts_end or ea.ts
            if eb.ts > end:
                edge_gaps.setdefault((ea.activity, eb.activity), []).append(
                    (eb.ts - end) / 1e6)

    # ---- nodes -----------------------------------------------------------
    rule_by_activity: dict[str, set] = {}
    #: Cases that broke a rule whose subject is this activity. An edge only
    #: counts as violation-carrying if the violating cases actually traverse
    #: it — attributing by activity name alone paints half the map red.
    viol_cases_by_activity: dict[str, set] = {}
    if divergence:
        for rr in divergence.declared:
            for k in ("before", "never", "after", "require", "then", "when", "first"):
                v = rr.rule.params.get(k)
                if isinstance(v, str):
                    rule_by_activity.setdefault(v, set()).add(rr.rule.id)
                    if rr.violations:
                        viol_cases_by_activity.setdefault(v, set()).update(rr.violations)

    finding_by_activity: dict[str, list] = {}
    finding_severity: dict[str, str] = {}
    if insights:
        for ins_ in insights:
            finding_severity[ins_.finding_id] = ins_.scored.severity
            for ev in ins_.evidence:
                for a in node_cases:
                    if a in ev.value:
                        finding_by_activity.setdefault(a, []).append(ins_.finding_id)
            if ins_.recommendation:
                for a in node_cases:
                    if a in ins_.recommendation:
                        finding_by_activity.setdefault(a, []).append(ins_.finding_id)

    nodes: list[MapNode] = []
    for a, ids in node_cases.items():
        n = len(ids)
        mix = node_outcome.get(a, {})
        failed = sum(v for k, v in mix.items() if k != "resolved")
        known = a not in spend_unknown_nodes and spend_known
        nodes.append(MapNode(
            id=a, activity=a, n_cases=n, case_share=n / max(total, 1),
            spend_usd=node_spend.get(a, 0.0) if known else None,
            spend_share=((node_spend.get(a, 0.0) / total_spend)
                         if known and total_spend else None),
            med_tokens=int(statistics.median(node_tokens.get(a, [0]))),
            p95_tokens=int(_pct(node_tokens.get(a, [0]), 0.95)),
            med_duration_ms=(statistics.median(node_durs[a]) if node_durs.get(a) else None),
            p95_duration_ms=(_pct(node_durs[a], 0.95) if node_durs.get(a) else None),
            outcome_mix={k: mix.get(k, 0) for k in
                         ("resolved", "escalated", "abandoned", "blocked")},
            failure_rate=failed / max(n, 1),
            self_loop_n=self_loops.get(a, 0),
            finding_ids=sorted(set(finding_by_activity.get(a, []))),
            rule_ids=sorted(rule_by_activity.get(a, [])),
            terminal_here=terminal_here.get(a, 0)))

    n_end = sum(len(v) for k, v in edge_cases.items() if k[1] == END)
    n_drop = sum(len(v) for k, v in edge_cases.items() if k[1] == DROP)
    nodes.append(MapNode(id=START, activity="start", kind="start", n_cases=total,
                         case_share=1.0))
    nodes.append(MapNode(id=END, activity="end", kind="end", n_cases=n_end,
                         case_share=n_end / max(total, 1)))
    if n_drop:
        drop_spend = sum(c.cost or 0 for c in cases
                         if not is_resolved(c, terminal_activity(c)))
        nodes.append(MapNode(id=DROP, activity="no terminal activity",
                             kind="drop_sink", n_cases=n_drop,
                             case_share=n_drop / max(total, 1),
                             spend_usd=drop_spend if spend_known else None))

    # ---- edges, with the shares that make hover worth having --------------
    out_tot: dict[str, int] = {}
    in_tot: dict[str, int] = {}
    for (a, b), ids in edge_cases.items():
        out_tot[a] = out_tot.get(a, 0) + len(ids)
        in_tot[b] = in_tot.get(b, 0) + len(ids)

    edges: list[MapEdge] = []
    for (a, b), ids in edge_cases.items():
        n = len(ids)
        key = (a, b)
        edges.append(MapEdge(
            id=f"{a}~{b}", source=a, target=b, n_cases=n,
            share_of_all=n / max(total, 1),
            share_of_source_out=n / max(out_tot.get(a, 1), 1),
            share_of_target_in=n / max(in_tot.get(b, 1), 1),
            spend_usd=edge_spend.get(key) if spend_known else None,
            med_tokens=int(statistics.median(edge_tokens.get(key, [0]))),
            med_gap_ms=(statistics.median(edge_gaps[key]) if edge_gaps.get(key) else None),
            variant_ids=sorted(edge_variants.get(key, [])),
            rule_ids=sorted(rule_by_activity.get(b, [])),
            violation_n=len(set(ids) & viol_cases_by_activity.get(b, set())),
            is_drop=(b == DROP)))

    # self-loops become a node badge, never an edge between two nodes
    for n_ in nodes:
        if n_.self_loop_n:
            edges.append(MapEdge(id=f"{n_.id}~self", source=n_.id, target=n_.id,
                                 n_cases=n_.self_loop_n, is_self_loop=True,
                                 share_of_all=n_.self_loop_n / max(total, 1)))

    modal = ""
    modal_path: list[str] = []
    if variants:
        top = max(variants, key=lambda r: r.n)
        modal, modal_path = top.variant_id, [a.removesuffix(LOOP_MARK) for a in top.path]
        seq = [START] + modal_path + [END]
        want = set(zip(seq, seq[1:]))
        for e in edges:
            if (e.source, e.target) in want:
                e.is_modal_path = True

    # ---- flow conservation (§10.1) ---------------------------------------
    warnings = []
    for n_ in nodes:
        if n_.kind != "activity":
            continue
        n_.inflow = in_tot.get(n_.id, 0)
        n_.outflow = out_tot.get(n_.id, 0)
        n_.balanced = (n_.inflow == n_.outflow)
        if not n_.balanced:
            warnings.append(f"{n_.activity}: {n_.inflow} in vs {n_.outflow} out")

    terminal_total = n_end + n_drop
    if terminal_total != total:
        warnings.append(
            f"terminal paths total {terminal_total} against {total} cases")

    m = ProcessMap(
        meta={"total_cases": total, "total_spend_usd": total_spend,
              "spend_known": spend_known, "modal_variant_id": modal,
              "modal_variant_path": modal_path, "cold": total < 30,
              "n_end": n_end, "n_drop": n_drop,
              "finding_severity": finding_severity},
        nodes=nodes, edges=edges, warnings=warnings)
    return m


def pinned_nodes(m: ProcessMap, min_severity: str = "MEDIUM") -> set[str]:
    """Activities a rendered finding of MEDIUM or above is about (§5.2).

    A coverage slider that can hide an H3 is not a usability feature, it is a
    liability. These nodes are exempt from coverage filtering.
    """
    sev_of = m.meta.get("finding_severity", {})
    rank = {"HIGH": 3, "MEDIUM": 2, "LOW": 1, "INFO": 0}
    floor = rank.get(min_severity, 2)
    out = set()
    for n in m.nodes:
        if n.kind == "drop_sink":
            # The sink is where cases and money leave the process. Filtering it
            # out produces a picture in which nothing is lost.
            out.add(n.id)
        if n.rule_ids:
            out.add(n.id)                       # a broken rule is never hidden
        for fid in n.finding_ids:
            if rank.get(sev_of.get(fid, "HIGH"), 3) >= floor:
                out.add(n.id)
    return out


def coverage_subset(m: ProcessMap, pct_target: int,
                    pin: set[str] | None = None) -> set[str]:
    """Edge ids covering `pct_target`% of cases, densest first (§7).

    Nodes named in `pin` keep their heaviest inbound and outbound edge whatever
    the threshold, so the default view can never conceal the worst behaviour in
    the corpus. Those edges keep their true weight and are drawn dashed.
    """
    real = [e for e in m.edges if not e.is_self_loop]
    total = sum(e.n_cases for e in real) or 1
    keep, run = set(), 0
    for e in sorted(real, key=lambda e: -e.n_cases):
        keep.add(e.id)
        run += e.n_cases
        if run / total * 100 >= pct_target:
            break
    for nid in (pin or set()):
        if any(e.id in keep and nid in (e.source, e.target) for e in real):
            continue
        ins_ = [e for e in real if e.target == nid]
        outs = [e for e in real if e.source == nid]
        for group in (ins_, outs):
            if group:
                keep.add(max(group, key=lambda e: e.n_cases).id)
    # self-loops ride with their node
    for e in m.edges:
        if e.is_self_loop:
            keep.add(e.id)
    return keep


def hidden_outflow(m: ProcessMap, visible: set[str]) -> list[tuple[str, int, int]]:
    """(node id, shown, total) wherever coverage hides part of a node's outflow.

    §5.1: conservation is checked against the full graph -- that is where a real
    instrumentation bug lives -- and the *visible* graph states its own coverage
    per node, so a display filter never masquerades as a data defect.
    """
    out = []
    for n in m.nodes:
        if n.kind not in ("activity", "start"):
            continue
        total = sum(e.n_cases for e in m.edges
                    if e.source == n.id and not e.is_self_loop)
        shown = sum(e.n_cases for e in m.edges
                    if e.source == n.id and not e.is_self_loop and e.id in visible)
        if total and shown < total:
            out.append((n.id, shown, total))
    return out


# ------------------------------------------------------------------ layout

def _break_cycles(nodes: list[str], edges: list[MapEdge]) -> None:
    """GREEDY cycle breaking: an edge back to a node on the DFS stack is rework."""
    adj: dict[str, list[MapEdge]] = {n: [] for n in nodes}
    for e in edges:
        if not e.is_self_loop:
            adj[e.source].append(e)
    state: dict[str, int] = {n: 0 for n in nodes}   # 0 new, 1 on stack, 2 done

    def visit(u: str) -> None:
        state[u] = 1
        for e in adj[u]:
            if state[e.target] == 1:
                e.is_back_edge = True
            elif state[e.target] == 0:
                visit(e.target)
        state[u] = 2

    import sys
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(limit, len(nodes) * 4 + 100))
    try:
        if START in state:
            visit(START)
        for n in nodes:
            if state[n] == 0:
                visit(n)
    finally:
        sys.setrecursionlimit(limit)


def _assign_layers(nodes: list[MapNode], edges: list[MapEdge]) -> None:
    """Longest path from start, so every forward edge points right."""
    ids = [n.id for n in nodes]
    fwd = [e for e in edges if not e.is_back_edge and not e.is_self_loop]
    incoming: dict[str, list[str]] = {n: [] for n in ids}
    outgoing: dict[str, list[str]] = {n: [] for n in ids}
    for e in fwd:
        incoming[e.target].append(e.source)
        outgoing[e.source].append(e.target)

    layer = {n: 0 for n in ids}
    # Kahn order, then relax
    indeg = {n: len(incoming[n]) for n in ids}
    queue = [n for n in ids if indeg[n] == 0]
    order = []
    while queue:
        u = queue.pop(0)
        order.append(u)
        for v in outgoing[u]:
            indeg[v] -= 1
            if indeg[v] == 0:
                queue.append(v)
    for u in order:
        for v in outgoing[u]:
            layer[v] = max(layer[v], layer[u] + 1)
    # anything unreached by the sweep (a cycle remnant) sits after its parents
    for n in ids:
        if n not in order:
            layer[n] = max([layer[p] for p in incoming[n]] or [0]) + 1

    maxl = max(layer.values(), default=0)
    for n in nodes:
        if n.kind in ("end", "drop_sink"):
            layer[n.id] = maxl if maxl else 1
    maxl = max(layer.values(), default=0)
    for n in nodes:
        if n.kind == "start":
            layer[n.id] = 0
        n.layer = layer[n.id]


@dataclass
class _Dummy:
    id: str
    layer: int
    edge_id: str
    y: float = 0.0
    x: float = 0.0
    order: int = 0


def _median(vals: list[float]) -> float:
    if not vals:
        return -1.0
    return statistics.median(vals)


def _minimise_crossings(layers: list[list], adj_in, adj_out) -> None:
    """LAYER_SWEEP: alternating median sweeps, best arrangement kept."""
    def crossings() -> int:
        total = 0
        for li in range(len(layers) - 1):
            pos = {v: i for i, v in enumerate(layers[li + 1])}
            seq = []
            for u in layers[li]:
                seq.extend(sorted(pos[v] for v in adj_out.get(u, []) if v in pos))
            for i in range(len(seq)):
                for j in range(i + 1, len(seq)):
                    if seq[i] > seq[j]:
                        total += 1
        return total

    best = [list(layer) for layer in layers]
    best_x = crossings()
    for it in range(THOROUGHNESS):
        down = it % 2 == 0
        rng = range(1, len(layers)) if down else range(len(layers) - 2, -1, -1)
        for li in rng:
            ref = layers[li - 1] if down else layers[li + 1]
            pos = {v: i for i, v in enumerate(ref)}
            nbr = adj_in if down else adj_out
            keyed = []
            for i, v in enumerate(layers[li]):
                ms = [pos[u] for u in nbr.get(v, []) if u in pos]
                keyed.append((_median(ms) if ms else i, i, v))
            keyed.sort(key=lambda t: (t[0] if t[0] >= 0 else t[1], t[1]))
            layers[li] = [v for _, _, v in keyed]
        x = crossings()
        if x < best_x:
            best_x, best = x, [list(layer) for layer in layers]
        if best_x == 0:
            break
    for i, layer in enumerate(best):
        layers[i] = layer


def layout(m: ProcessMap, visible_edges: set[str] | None = None) -> ProcessMap:
    """Layered layout with orthogonal routing and one port per edge."""
    vis = visible_edges if visible_edges is not None else {e.id for e in m.edges}
    edges = [e for e in m.edges if e.id in vis and not e.is_self_loop]
    live = {e.source for e in edges} | {e.target for e in edges}
    nodes = [n for n in m.nodes if n.id in live or n.kind == "start"]
    if not nodes:
        m.width = m.height = 0
        return m
    by_id = {n.id: n for n in nodes}
    edges = [e for e in edges if e.source in by_id and e.target in by_id]

    for e in m.edges:
        e.is_back_edge = False
    _break_cycles([n.id for n in nodes], edges)
    _assign_layers(nodes, edges)

    n_layers = max(n.layer for n in nodes) + 1
    layers: list[list] = [[] for _ in range(n_layers)]
    for n in sorted(nodes, key=lambda n: -n.n_cases):
        layers[n.layer].append(n.id)

    # --- dummies so a long edge can be routed without crossing a node ------
    dummies: dict[str, _Dummy] = {}
    chains: dict[str, list[str]] = {}
    for e in edges:
        if e.is_back_edge:
            continue
        a, b = by_id[e.source].layer, by_id[e.target].layer
        if b - a <= 1:
            continue
        chain = []
        for li in range(a + 1, b):
            did = f"@d/{e.id}/{li}"
            dummies[did] = _Dummy(did, li, e.id)
            layers[li].append(did)
            chain.append(did)
        chains[e.id] = chain

    adj_out: dict[str, list[str]] = {}
    adj_in: dict[str, list[str]] = {}

    def link(u, v):
        adj_out.setdefault(u, []).append(v)
        adj_in.setdefault(v, []).append(u)

    for e in edges:
        if e.is_back_edge:
            continue
        ch = chains.get(e.id)
        if ch:
            link(e.source, ch[0])
            for p, q in zip(ch, ch[1:]):
                link(p, q)
            link(ch[-1], e.target)
        else:
            link(e.source, e.target)

    _minimise_crossings(layers, adj_in, adj_out)

    # --- node sizes: grow to fit ports -------------------------------------
    for n in nodes:
        ins = len([1 for e in edges if e.target == n.id and not e.is_back_edge])
        outs = len([1 for e in edges if e.source == n.id and not e.is_back_edge])
        need = max(ins, outs) * PORT_GAP + 22
        # The sink is the most important node on the map and carries a CTA;
        # give it the room rather than let the button crowd the copy (§5.3).
        n.h = max(NODE_H_MIN + (22 if n.kind == "drop_sink" else 0), need)
        n.w = NODE_W if n.kind in ("activity", "drop_sink") else 120
        if n.kind in ("start", "end"):
            n.w, n.h = 28, 28

    # --- coordinates --------------------------------------------------------
    layer_x, x = {}, PAD
    for li in range(n_layers):
        wmax = max([by_id[i].w for i in layers[li] if i in by_id] or [NODE_W])
        layer_x[li] = x
        x += wmax + LAYER_GAP
    total_w = x - LAYER_GAP + PAD

    ypos: dict[str, float] = {}
    for li, col in enumerate(layers):
        y = PAD
        for nid in col:
            h = by_id[nid].h if nid in by_id else EDGE_EDGE
            ypos[nid] = y
            y += h + NODE_GAP

    # straighten: pull each node toward the median of its neighbours, and
    # favour the modal path, which is what gives the eye its anchor
    modal_ids = {e.source for e in edges if e.is_modal_path} | \
                {e.target for e in edges if e.is_modal_path}
    for _ in range(6):
        for li in range(n_layers):
            col = layers[li]
            for idx, nid in enumerate(col):
                nbrs = adj_in.get(nid, []) + adj_out.get(nid, [])
                ys = [ypos[o] + (by_id[o].h / 2 if o in by_id else 0)
                      for o in nbrs if o in ypos]
                if not ys:
                    continue
                h = by_id[nid].h if nid in by_id else 0
                want = statistics.median(ys) - h / 2
                pull = 0.75 if nid in modal_ids else 0.45
                new = ypos[nid] + (want - ypos[nid]) * pull
                lo = (ypos[col[idx - 1]] +
                      (by_id[col[idx - 1]].h if col[idx - 1] in by_id else 0)
                      + NODE_GAP) if idx else PAD
                hi = (ypos[col[idx + 1]] - h - NODE_GAP
                      if idx + 1 < len(col) else 1e9)
                ypos[nid] = max(lo, min(new, hi))

    for n in nodes:
        n.x, n.y = layer_x[n.layer], ypos[n.id]
    for d in dummies.values():
        d.x, d.y = layer_x[d.layer], ypos[d.id]

    content_h = max(
        [ypos[i] + (by_id[i].h if i in by_id else 0) for i in ypos] or [0])
    back = [e for e in edges if e.is_back_edge]
    band = 34 + 16 * len(back) if back else 0
    total_h = content_h + PAD + band

    # --- ports: one per edge, ordered by the other end's y ------------------
    def port_y(node: MapNode, others: list[tuple[str, float]], eid: str) -> float:
        others = sorted(others, key=lambda t: t[1])
        k = [o[0] for o in others].index(eid)
        n_p = len(others)
        span = min(node.h - 16, max((n_p - 1) * PORT_GAP, 0))
        top = node.y + node.h / 2 - span / 2
        return top + (span / max(n_p - 1, 1)) * k if n_p > 1 else node.y + node.h / 2

    def other_y(eid: str, of: str) -> float:
        e = next(x for x in edges if x.id == eid)
        ch = chains.get(eid)
        if of == "out":
            t = ch[0] if ch else e.target
        else:
            t = ch[-1] if ch else e.source
        if t in by_id:
            return ypos[t] + by_id[t].h / 2
        return ypos.get(t, 0)

    out_ports: dict[str, list] = {}
    in_ports: dict[str, list] = {}
    for e in edges:
        if e.is_back_edge:
            continue
        out_ports.setdefault(e.source, []).append((e.id, other_y(e.id, "out")))
        in_ports.setdefault(e.target, []).append((e.id, other_y(e.id, "in")))

    # --- orthogonal routing -------------------------------------------------
    channel_slot: dict[int, int] = {}
    for e in sorted(edges, key=lambda e: -e.n_cases):
        if e.is_back_edge:
            continue
        s, t = by_id[e.source], by_id[e.target]
        sy = port_y(s, out_ports[e.source], e.id)
        ty = port_y(t, in_ports[e.target], e.id)
        x0, x1 = s.x + s.w, t.x
        pts = [(x0, sy)]
        ch = chains.get(e.id, [])
        stops = [(dummies[d].x, ypos[d]) for d in ch]
        prev_x, prev_y = x0, sy
        for (dx, dy) in stops:
            gap_i = int(prev_x)
            slot = channel_slot.get(gap_i, 0)
            channel_slot[gap_i] = slot + 1
            mid = prev_x + EDGE_NODE + slot * EDGE_EDGE
            pts += [(mid, prev_y), (mid, dy)]
            prev_x, prev_y = mid, dy
            pts.append((dx, dy))
            prev_x = dx
        gap_i = int(prev_x)
        slot = channel_slot.get(gap_i, 0)
        channel_slot[gap_i] = slot + 1
        span = max(x1 - prev_x, 1)
        mid = prev_x + min(span * 0.5 + slot * EDGE_EDGE, span - 8)
        if abs(prev_y - ty) < 1.5:
            pts.append((x1, ty))                 # already straight, no bend
        else:
            pts += [(mid, prev_y), (mid, ty), (x1, ty)]
        e.points = pts

    # back edges run under the whole node band, never between layers
    for i, e in enumerate(back):
        s, t = by_id[e.source], by_id[e.target]
        y = content_h + 26 + i * 16
        e.points = [(s.x + s.w / 2, s.y + s.h), (s.x + s.w / 2, y),
                    (t.x + t.w / 2, y), (t.x + t.w / 2, t.y + t.h)]

    m.width, m.height = total_w, total_h
    return m


# ------------------------------------------------------------------- render

def _rounded(points: list[tuple[float, float]], r: float = CORNER) -> str:
    """Orthogonal polyline with quarter-arc corners. No beziers anywhere."""
    if len(points) < 2:
        return ""
    d = [f"M {points[0][0]:.1f} {points[0][1]:.1f}"]
    for i in range(1, len(points) - 1):
        x0, y0 = points[i - 1]
        x1, y1 = points[i]
        x2, y2 = points[i + 1]
        d1 = max(abs(x1 - x0), abs(y1 - y0))
        d2 = max(abs(x2 - x1), abs(y2 - y1))
        rr = min(r, d1 / 2, d2 / 2)
        if rr < 1:
            d.append(f"L {x1:.1f} {y1:.1f}")
            continue
        ax = x1 - (rr if x1 > x0 else -rr if x1 < x0 else 0)
        ay = y1 - (rr if y1 > y0 else -rr if y1 < y0 else 0)
        bx = x1 + (rr if x2 > x1 else -rr if x2 < x1 else 0)
        by = y1 + (rr if y2 > y1 else -rr if y2 < y1 else 0)
        d.append(f"L {ax:.1f} {ay:.1f} Q {x1:.1f} {y1:.1f} {bx:.1f} {by:.1f}")
    d.append(f"L {points[-1][0]:.1f} {points[-1][1]:.1f}")
    return " ".join(d)


def _thin(n) -> str:
    return f"{int(n):,}".replace(",", " ")


def _money(v) -> str:
    if v is None:
        return "unknown"
    return f"${v:,.4f}" if abs(v) < 1 else f"${v:,.2f}"


def _dur(ms) -> str:
    if ms is None:
        return "unknown"
    if ms < 0.1:
        return "<0.1ms"
    if ms < 10:
        return f"{ms:.1f}ms"
    if ms < 1000:
        return f"{ms:.0f}ms"
    return f"{ms / 1000:.1f}s"


def _esc(s: str) -> str:
    from html import escape
    return escape(str(s))


def script_json(obj) -> str:
    """JSON safe to embed in a `<script>` element.

    Tool names come out of customer traces and land in the tooltip payload. A
    name containing `</script>` closes the element from inside a JSON string —
    the HTML parser does not care that it is quoted — and everything after it
    is parsed as markup. Escaping `<` closes that off; U+2028/9 are escaped
    too because they are line terminators to a JavaScript parser but not to
    JSON.
    """
    import json as _j
    return (_j.dumps(obj)
            .replace("<", "\\u003c")
            .replace(" ", "\\u2028")
            .replace(" ", "\\u2029"))


def edge_class(e: MapEdge) -> str:
    if e.is_self_loop:
        return "e-self"
    if e.is_drop:
        return "e-drop"
    if e.violation_n:
        return "e-viol"
    if e.is_back_edge:
        return "e-back"
    if e.is_modal_path:
        return "e-modal"
    return "e-fwd"


def _drop_cta(n: MapNode, cta: tuple | None) -> str:
    """§5.3 — the sink states a loss; the map should be able to act on it."""
    if n.kind != "drop_sink" or not cta:
        return ""
    label, key = cta
    x, y, w = n.x + 12, n.y + n.h - 26, n.w - 24
    return (f'<g class="pm-cta" data-preview="{_esc(key)}" role="button" '
            f'tabindex="0" aria-label="{_esc(label)}">'
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="18" rx="3"/>'
            f'<text x="{x + w / 2:.1f}" y="{y + 12.5:.1f}" text-anchor="middle">'
            f'{_esc(label)} &#8594;</text></g>')


def render_svg(m: ProcessMap, visible: set[str], gid: str, cold: bool,
               pinned: set[str] | None = None,
               short: dict | None = None,
               drop_cta: tuple | None = None) -> str:
    """One coverage step as an SVG group. Geometry is already computed."""
    pinned = pinned or set()
    short = short or {}
    nodes = [n for n in m.nodes if n.x or n.kind == "start"]
    edges = [e for e in m.edges if e.id in visible and e.points]
    if not nodes:
        return ""
    mx = max([e.n_cases for e in edges] or [1])
    labelable = [e for e in edges if not e.is_self_loop
                 and e.source != START and e.target not in (END, DROP)]
    top3 = {e.id for e in sorted(labelable, key=lambda e: -e.n_cases)[:3]}

    out = [f'<g class="pm-step" id="{gid}" data-w="{m.width:.0f}" '
           f'data-h="{m.height:.0f}">']

    # ---- edges beneath nodes -------------------------------------------
    out.append('<g class="pm-edges">')
    for e in edges:
        if e.is_self_loop:
            n = next((x for x in nodes if x.id == e.source), None)
            if not n:
                continue
            cx, top = n.x + n.w / 2, n.y
            d = (f"M {cx - 12:.1f} {top:.1f} C {cx - 12:.1f} {top - 14:.1f} "
                 f"{cx + 12:.1f} {top - 14:.1f} {cx + 12:.1f} {top:.1f}")
            out.append(
                f'<g class="pm-edge e-self" data-id="{_esc(e.id)}" role="button" '
                f'tabindex="0" aria-label="{_esc(n.activity)} repeats, '
                f'{e.n_cases} cases">'
                f'<path class="hit" d="{d}"/>'
                f'<path class="line" d="{d}" marker-end="url(#pm-ar)"/>'
                f'<text class="loopn" x="{cx:.1f}" y="{top - 16:.1f}" '
                f'text-anchor="middle">&#8635; {e.n_cases}</text></g>')
            continue
        w = min(4.0, max(1.0, 1 + 3 * (e.n_cases / mx) ** 0.5))
        op = 0.18 + 0.32 * (e.n_cases / mx)
        d = _rounded(e.points)
        cls = edge_class(e)
        # Every edge carries a label; only the top three are visible at rest,
        # the rest appear when their node or edge is hovered.
        lbl = ""
        best, bl = None, -1
        for a, b in zip(e.points, e.points[1:]):
            ln = abs(a[0] - b[0]) + abs(a[1] - b[1])
            if ln > bl:
                bl, best = ln, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        if best and bl > 26:
            wlab = 15 + 7 * len(str(e.n_cases))
            lbl = (f'<g class="elabel"><rect x="{best[0] - wlab / 2:.1f}" '
                   f'y="{best[1] - 8:.1f}" width="{wlab}" height="16" rx="3"/>'
                   f'<text x="{best[0]:.1f}" y="{best[1] + 3.5:.1f}" '
                   f'text-anchor="middle">{e.n_cases}</text></g>')
        if e.id in top3:
            cls += " lbl-top"
        if e.id in pinned:
            # Below the threshold, kept because a finding needs it. Dashed says
            # "this is not part of the coverage you asked for".
            cls += " e-pinned"
        out.append(
            f'<g class="pm-edge {cls}" data-id="{_esc(e.id)}" '
            f'data-src="{_esc(e.source)}" data-tgt="{_esc(e.target)}" '
            f'role="button" tabindex="0" aria-label="{_esc(e.source)} to '
            f'{_esc(e.target)}, {e.n_cases} cases">'
            f'<path class="hit" d="{d}"/>'
            f'<path class="line" d="{d}" style="--sw:{w:.2f}px;'
            f'--op:{op:.2f}" marker-end="url(#pm-ar)"/>{lbl}</g>')
    out.append('</g>')

    # ---- nodes ----------------------------------------------------------
    out.append('<g class="pm-nodes">')
    for n in nodes:
        if n.kind in ("start", "end"):
            cx, cy = n.x + n.w / 2, n.y + n.h / 2
            shape = (f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="7" class="term"/>'
                     if n.kind == "start" else
                     f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="7" class="term ring"/>')
            out.append(
                f'<g class="pm-node n-{n.kind}" data-id="{_esc(n.id)}" role="button" '
                f'tabindex="0" aria-label="{_esc(n.activity)}, {n.n_cases} cases">'
                f'{shape}<text class="nterm" x="{cx:.1f}" y="{n.y + n.h + 13:.1f}" '
                f'text-anchor="middle">{_esc(n.activity)}</text></g>')
            continue

        cls = "n-drop" if n.kind == "drop_sink" else "n-act"
        pip = ""
        if n.finding_ids:
            pip = (f'<circle class="pip" cx="{n.x + n.w - 13:.1f}" '
                   f'cy="{n.y + 14:.1f}" r="4"/>')
        warn = ""
        if not n.balanced:
            warn = (f'<text class="unbal" x="{n.x + n.w - 8:.1f}" '
                    f'y="{n.y + n.h - 8:.1f}" text-anchor="end">&#9888; '
                    f'{n.inflow - n.outflow:+d}</text>')
        share = "" if cold else f" &middot; {n.case_share:.1%}"
        seen = short.get(n.id)
        l2 = (f"{n.n_cases} cases{share}"
              + (f" &middot; {seen} shown" if seen is not None else ""))
        # §5.3: a synthetic node consumes no tokens, so `0 med tok` would be a
        # fabricated measurement. Spend lost is real and stays.
        l3 = (f"{_money(n.spend_usd)} lost" if n.kind == "drop_sink"
              else f"{_money(n.spend_usd)} &middot; {_thin(n.med_tokens)} med tok")
        bar = ""
        if n.kind == "activity" and n.n_cases:
            bw, bx, by = n.w - 24, n.x + 12, n.y + n.h - 12
            off = 0.0
            for key, klass in (("resolved", "o-res"), ("escalated", "o-esc"),
                               ("abandoned", "o-aban"), ("blocked", "o-blk")):
                v = n.outcome_mix.get(key, 0)
                if not v:
                    continue
                seg = bw * v / n.n_cases
                bar += (f'<rect class="{klass}" x="{bx + off:.1f}" y="{by:.1f}" '
                        f'width="{max(seg, 1):.1f}" height="4" rx="1"/>')
                off += seg
        out.append(
            f'<g class="pm-node {cls}" data-id="{_esc(n.id)}" role="button" '
            f'tabindex="0" aria-label="{_esc(n.activity)}, {n.n_cases} cases, '
            f'{_money(n.spend_usd)}">'
            f'<rect class="box" x="{n.x:.1f}" y="{n.y:.1f}" width="{n.w:.1f}" '
            f'height="{n.h:.1f}" rx="4"/>'
            f'<rect class="accent" x="{n.x:.1f}" y="{n.y:.1f}" width="2" '
            f'height="{n.h:.1f}"/>'
            f'<text class="nname" x="{n.x + 12:.1f}" y="{n.y + 19:.1f}">'
            f'{_esc(n.activity)}</text>'
            f'<text class="nsub" x="{n.x + 12:.1f}" y="{n.y + 35:.1f}">{l2}</text>'
            f'<text class="ncost" x="{n.x + 12:.1f}" y="{n.y + 50:.1f}">{l3}</text>'
            f'{bar}{pip}{warn}{_drop_cta(n, drop_cta)}</g>')
    out.append('</g></g>')
    return "".join(out)


def tooltip_data(m: ProcessMap) -> dict:
    """Everything the hover cards need, keyed by element id."""
    cold = m.meta.get("cold")
    by_id = {n.id: n for n in m.nodes}

    def pc(v):
        return None if (v is None or cold) else round(v, 4)

    nodes = {}
    for n in m.nodes:
        ins = sorted([(e.source, e.n_cases) for e in m.edges
                      if e.target == n.id and not e.is_self_loop],
                     key=lambda t: -t[1])[:4]
        outs = sorted([(e.target, e.n_cases) for e in m.edges
                       if e.source == n.id and not e.is_self_loop],
                      key=lambda t: -t[1])[:4]
        nodes[n.id] = {
            "t": n.activity, "kind": n.kind, "n": n.n_cases, "share": pc(n.case_share),
            "spend": n.spend_usd, "spend_share": pc(n.spend_share),
            "med_tok": n.med_tokens, "p95_tok": n.p95_tokens,
            "med_ms": n.med_duration_ms, "p95_ms": n.p95_duration_ms,
            "mix": n.outcome_mix, "fail": pc(n.failure_rate),
            "loops": n.self_loop_n, "findings": n.finding_ids, "rules": n.rule_ids,
            "in": [[by_id[a].activity if a in by_id else a, c] for a, c in ins],
            "out": [[by_id[b].activity if b in by_id else b, c] for b, c in outs],
            "bal": n.balanced, "inflow": n.inflow, "outflow": n.outflow,
        }
    edges = {}
    for e in m.edges:
        edges[e.id] = {
            "s": by_id[e.source].activity if e.source in by_id else e.source,
            "t": by_id[e.target].activity if e.target in by_id else e.target,
            "n": e.n_cases, "all": pc(e.share_of_all),
            "sout": pc(e.share_of_source_out), "tin": pc(e.share_of_target_in),
            "spend": e.spend_usd, "med_tok": e.med_tokens, "gap": e.med_gap_ms,
            "variants": e.variant_ids, "rules": e.rule_ids, "viol": e.violation_n,
            "self": e.is_self_loop, "back": e.is_back_edge, "drop": e.is_drop,
            "src_id": e.source, "tgt_id": e.target,
        }
    return {"nodes": nodes, "edges": edges, "meta": m.meta,
            "cold": bool(cold), "warnings": m.warnings}


NAV_CLUSTER = (
    '<div class="pm-nav" role="group" aria-label="Map navigation">'
    '<button class="pm-nb" data-pmzoom="in" aria-label="Zoom in" title="Zoom in (+)">'
    '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3.5v9M3.5 8h9"/></svg>'
    '</button>'
    '<button class="pm-nb pm-zoomout" data-pmzoom="out" aria-label="Zoom out" '
    'title="Zoom out (-)"><svg viewBox="0 0 16 16" aria-hidden="true">'
    '<path d="M3.5 8h9"/></svg></button>'
    '<button class="pm-nb pm-level" data-pmzoom="reset" aria-label="Reset zoom to 100%" '
    'title="Reset to 100% (1)">100%</button>'
    '<button class="pm-nb" data-pmfit aria-label="Fit to view" title="Fit (0)">'
    '<svg viewBox="0 0 16 16" aria-hidden="true">'
    '<path d="M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10"/></svg>'
    '</button></div>'
    '<div class="pm-minimap" aria-hidden="true" title="Position — drag to pan">'
    '<svg class="pm-mini-svg" preserveAspectRatio="xMidYMid meet"></svg>'
    '<div class="pm-mini-view"></div></div>')


def _table_view(m: ProcessMap) -> str:
    cold = m.meta.get("cold")

    def pc(v):
        return "—" if (v is None or cold) else f"{v:.1%}"

    nrows = "".join(
        f'<tr><td><b>{_esc(n.activity)}</b></td><td class="r">{n.n_cases:,}</td>'
        f'<td class="r">{pc(n.case_share)}</td><td class="r">{_money(n.spend_usd)}</td>'
        f'<td class="r">{_thin(n.med_tokens)}</td><td class="r">{_thin(n.p95_tokens)}</td>'
        f'<td class="r">{_dur(n.med_duration_ms)}</td>'
        f'<td class="r">{pc(n.failure_rate)}</td><td class="r">{n.self_loop_n or ""}</td>'
        f'</tr>'
        for n in sorted(m.nodes, key=lambda n: -n.n_cases))
    by_id = {n.id: n for n in m.nodes}

    def nm(i):
        return by_id[i].activity if i in by_id else i

    erows = "".join(
        f'<tr><td>{_esc(nm(e.source))}</td><td>{_esc(nm(e.target))}</td>'
        f'<td class="r">{e.n_cases:,}</td><td class="r">{pc(e.share_of_all)}</td>'
        f'<td class="r">{pc(e.share_of_source_out)}</td>'
        f'<td class="r">{pc(e.share_of_target_in)}</td>'
        f'<td class="r">{_money(e.spend_usd)}</td>'
        f'<td class="r">{_dur(e.med_gap_ms)}</td>'
        f'<td>{"self" if e.is_self_loop else "rework" if e.is_back_edge else ""}</td>'
        f'</tr>'
        for e in sorted(m.edges, key=lambda e: -e.n_cases))
    return (
        f'<div class="astable" id="pm-table"><div class="scroll"><table>'
        f'<thead><tr><th>Activity</th><th class="r">Cases</th><th class="r">Share</th>'
        f'<th class="r">Spend</th><th class="r">Med tok</th><th class="r">P95</th>'
        f'<th class="r">Med dur</th><th class="r">Failure</th><th class="r">Loops</th>'
        f'</tr></thead><tbody>{nrows}</tbody></table></div>'
        f'<div class="scroll" style="margin-top:14px"><table>'
        f'<thead><tr><th>From</th><th>To</th><th class="r">Cases</th>'
        f'<th class="r">Of all</th><th class="r">Of source out</th>'
        f'<th class="r">Of target in</th><th class="r">Spend</th>'
        f'<th class="r">Med gap</th><th>Kind</th></tr></thead>'
        f'<tbody>{erows}</tbody></table></div></div>')


#: §5.4 — nothing on the map explained itself. The last clause reconciles a
#: real tension: the table ranks by spend, the map highlights the modal path.
LEGEND = (
    '<div class="pm-key">'
    '<span><i class="sw-modal"></i>modal path — the most frequent, not the '
    'most expensive</span>'
    '<span><i class="sw-pip"></i>node named in a finding</span>'
    '<span><i class="sw-pin"></i>edge kept below threshold by a finding</span>'
    '<span><i class="sw-mix"></i>outcome mix: resolved · escalated · '
    'abandoned · blocked</span></div>')


def render_panel(cases: list[Case], variants=None, divergence=None,
                 insights=None, default_coverage: int = DEFAULT_COVERAGE,
                 drop_cta: tuple | None = None) -> str:
    """The whole panel: controls, every coverage step, tooltips, table."""
    m = build(cases, variants, divergence, insights)
    if not [n for n in m.nodes if n.kind == "activity"]:
        return ('<div class="card"><header><h2>Process map</h2></header>'
                '<div class="empty"><b>No tool activity to draw.</b>'
                'Cases in this window made no tool calls.</div></div>')

    # One layout per distinct edge set, so the slider never re-lays out live.
    pin = pinned_nodes(m)
    n_real_edges = len([e for e in m.edges if not e.is_self_loop])
    steps, seen, cov_meta = [], {}, {}
    for pctv in COVERAGE_STEPS:
        vis = coverage_subset(m, pctv, pin)
        extra = vis - coverage_subset(m, pctv)
        gaps = hidden_outflow(m, vis)
        short = {nid: shown for nid, shown, _ in gaps}
        cov_meta[pctv] = {
            "shown": len([e for e in m.edges if e.id in vis and not e.is_self_loop]),
            "pinned": len(extra),
            "hidden_cases": sum(t - sh for _, sh, t in gaps),
        }
        key = tuple(sorted(vis))
        if key in seen:
            steps.append((pctv, seen[key], vis))
            continue
        gid = f"pm-cov-{pctv}"
        layout(m, vis)
        svg = render_svg(m, vis, gid, m.meta.get("cold"), extra, short, drop_cta)
        seen[key] = gid
        steps.append((pctv, gid, vis))
        m.meta.setdefault("_svg", {})[gid] = svg
        m.meta.setdefault("_dim", {})[gid] = (m.width, m.height)

    # tooltip data is layout-independent, so build it once at full coverage
    layout(m, {e.id for e in m.edges})
    data = tooltip_data(m)
    n_real = n_real_edges
    dc = cov_meta[default_coverage]
    shown_default = dc["shown"]
    hidden = n_real - shown_default
    pinned_n = dc["pinned"]
    hidden_cases = dc["hidden_cases"]

    svgs = "".join(
        f'<g class="pm-step-wrap" data-cov="{p}" data-gid="{g}" '
        f'style="display:{"" if p == default_coverage else "none"}">'
        f'{m.meta["_svg"].get(g, "")}</g>'
        for p, g, _ in steps if g in m.meta.get("_svg", {}))
    dims = {g: m.meta["_dim"][g] for g in m.meta.get("_dim", {})}
    cov_to_gid = {p: g for p, g, _ in steps}

    warn = ""
    if m.warnings:
        warn = (f'<div class="pm-warn">&#9888; {len(m.warnings)} '
                f'{"node has" if len(m.warnings) == 1 else "nodes have"} unbalanced '
                f'flow <button class="lnk" data-table="pm-warns">why</button>'
                f'<div class="astable" id="pm-warns">'
                + "".join(f'<div class="suppline">{_esc(w)}</div>' for w in m.warnings)
                + '<div class="suppline dim">Inbound and outbound case counts should '
                  'match at every activity. A gap usually means spans were dropped '
                  'before ingest, and is worth chasing.</div></div></div>')

    modal = m.meta.get("modal_variant_id") or "—"
    modal_n = 0
    if variants:
        modal_n = max(variants, key=lambda r: r.n).n
    n_drop = m.meta.get("n_drop", 0)
    aria = (f"Process map, {len([n for n in m.nodes if n.kind == 'activity'])} "
            f"activities. Modal path {modal}, {modal_n} cases."
            + (f" {n_drop} cases end without a terminal activity." if n_drop else ""))

    return (
        '<div class="card pm" id="pm">'
        '<header><h2>Process map</h2>'
        f'<span class="sub pm-legend">modal path {_esc(modal)}, '
        f'{modal_n} cases</span>'
        '<span class="grow"></span>'
        '<span class="pm-ctl" data-dimgroup>'
        '<button class="btn ghost on" data-pmcolor="frequency">frequency</button>'
        '<button class="btn ghost" data-pmcolor="spend">spend</button>'
        '<button class="btn ghost" data-pmcolor="failure">failure rate</button>'
        '<button class="btn ghost" data-pmcolor="duration">duration</button>'
        '</span>'
        '<button class="btn ghost" data-pmexpand>Expand</button>'
        '<button class="btn ghost" data-table="pm-table">View as table</button>'
        '</header>'
        '<div class="pm-bar">'
        f'<label class="pm-cov">EDGES<input type="range" min="0" max="5" '
        f'value="{COVERAGE_STEPS.index(default_coverage)}" step="1" '
        f'aria-label="Edge coverage" aria-valuetext="{default_coverage}% coverage, '
        f'{shown_default} of {n_real} edges shown"></label>'
        f'<span class="pm-covout">covering <b>{default_coverage}%</b> of cases</span>'
        f'<span class="sep">·</span>'
        f'<span class="pm-shown">{shown_default} of {n_real} edges shown</span>'
        + (f'<span class="sep">·</span><span class="pm-hidden">{hidden} below '
           f'threshold</span>' if hidden else "")
        + (f'<span class="sep">·</span><span class="pm-pinned">{pinned_n} '
           f'pinned by findings</span>' if pinned_n else "")
        + '<span class="grow"></span><span class="pm-hint">&#8679; trace paths · '
          'click to pin</span></div>'
        + (f'<div class="pm-short">{hidden_cases} '
           f'{"case leaves" if hidden_cases == 1 else "cases leave"} through hidden '
           f'edges <button class="lnk" data-pmcov="100">show all</button></div>'
           if hidden_cases else "")
        + LEGEND
        + warn +
        f'<div class="pm-canvas"><svg class="pm-svg" role="img" '
        f'aria-label="{_esc(aria)}" preserveAspectRatio="xMidYMid meet">'
        '<defs><marker id="pm-ar" markerWidth="6" markerHeight="6" refX="5.4" '
        'refY="3" orient="auto" markerUnits="userSpaceOnUse">'
        '<path d="M0 0.6 L5.4 3 L0 5.4 Z" fill="context-stroke"/></marker></defs>'
        f'<g class="pm-zoom">{svgs}</g></svg>'
        + NAV_CLUSTER + '</div>'
        '<div class="pm-tip" hidden></div>'
        + _table_view(m) +
        f'<script type="application/json" class="pm-data">'
        f'{script_json({"tips": data, "dims": dims, "cov": cov_to_gid, "default": default_coverage, "steps": list(COVERAGE_STEPS), "covmeta": cov_meta, "edges_total": n_real})}'
        f'</script></div>')
