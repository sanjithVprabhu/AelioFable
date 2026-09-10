"""Directly-follows graph: edge counts, layered layout, SVG rendering.

The process map. Nodes are activities, edges are observed transitions with
counts; layout ranks activities by their median position across cases, which
for a bounded process reproduces the order a human would draw.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from html import escape

from .events import LOOP_MARK, Case

START = "▶ start"
END = "■ end"


@dataclass
class DFG:
    #: counts are sampling-weighted population estimates, not row counts
    nodes: dict[str, float] = field(default_factory=dict)
    edges: dict[tuple[str, str], float] = field(default_factory=dict)
    self_loops: dict[str, float] = field(default_factory=dict)
    positions: dict[str, float] = field(default_factory=dict)    # activity -> median rank

    @property
    def max_edge(self) -> float:
        return max(self.edges.values(), default=1)


def build_dfg(cases: list[Case]) -> DFG:
    g = DFG()
    ranks: dict[str, list[float]] = {}
    for c in cases:
        path = [a.removesuffix(LOOP_MARK) for a in c.path]
        looped = {a.removesuffix(LOOP_MARK) for a in c.path if a.endswith(LOOP_MARK)}
        w = getattr(c, "weight", 1.0)
        for a in looped:
            g.self_loops[a] = g.self_loops.get(a, 0) + w
        if not path:
            continue
        n = len(path)
        for i, a in enumerate(path):
            g.nodes[a] = g.nodes.get(a, 0) + w
            ranks.setdefault(a, []).append(i / max(n - 1, 1))
        seq = [START] + path + [END]
        for a, b in zip(seq, seq[1:]):
            g.edges[(a, b)] = g.edges.get((a, b), 0) + w
    g.positions = {a: statistics.median(v) for a, v in ranks.items()}
    return g


def _layers(g: DFG) -> list[list[str]]:
    """Group activities into columns by median position, then by frequency."""
    acts = sorted(g.nodes, key=lambda a: (g.positions.get(a, 0), -g.nodes[a]))
    if not acts:
        return []
    n_layers = min(6, max(2, len(acts) // 2))
    layers: list[list[str]] = [[] for _ in range(n_layers)]
    for a in acts:
        idx = min(n_layers - 1, int(g.positions.get(a, 0) * n_layers))
        layers[idx].append(a)
    layers = [ln for ln in layers if ln]
    for ln in layers:
        ln.sort(key=lambda a: -g.nodes[a])
    return layers


def render_svg(g: DFG, width: int = 1180, node_w: int = 168, node_h: int = 46,
               gap_y: int = 30, pad: int = 60) -> str:
    """Self-contained SVG process map; edge width scales with case count."""
    layers = _layers(g)
    if not layers:
        return "<p class='muted'>No tool activity to draw.</p>"
    rows = max(len(ln) for ln in layers)
    height = pad * 2 + rows * (node_h + gap_y)
    col_gap = (width - pad * 2 - node_w) / max(len(layers) - 1, 1)

    pos: dict[str, tuple[float, float]] = {}
    for li, layer in enumerate(layers):
        x = pad + li * col_gap
        span = len(layer) * (node_h + gap_y) - gap_y
        y0 = (height - span) / 2
        for ni, a in enumerate(layer):
            pos[a] = (x, y0 + ni * (node_h + gap_y))
    pos[START] = (pad - 46, height / 2 - node_h / 2)
    pos[END] = (width - pad + 14, height / 2 - node_h / 2)

    def w_for(count: float) -> float:
        return round(1.1 + 4.6 * (count / g.max_edge) ** 0.55, 2)

    out = [f"<svg viewBox='0 0 {width} {height}' class='dfg' "
           "xmlns='http://www.w3.org/2000/svg' role='img'>",
           "<defs><marker id='ar' viewBox='0 0 8 8' refX='7' refY='4' markerWidth='7' "
           "markerHeight='7' orient='auto'><path d='M0 0 8 4 0 8Z' class='arrow'/></marker>"
           "<marker id='arl' viewBox='0 0 8 8' refX='7' refY='4' markerWidth='6' "
           "markerHeight='6' orient='auto'><path d='M0 0 8 4 0 8Z' class='arrow-loop'/></marker>"
           "</defs>"]

    for (a, b), count in sorted(g.edges.items(), key=lambda kv: kv[1]):
        if a not in pos or b not in pos:
            continue
        ax, ay = pos[a]
        bx, by = pos[b]
        x1 = ax + (node_w if a != START else 30)
        y1 = ay + node_h / 2
        x2 = bx - 6
        y2 = by + node_h / 2
        if x2 < x1:                       # backward edge: arc under the row
            mid = (y1 + y2) / 2 + 120
            d = f"M{x1:.0f} {y1:.0f} C{x1 + 60:.0f} {mid:.0f} {x2 - 60:.0f} {mid:.0f} {x2:.0f} {y2:.0f}"
        else:
            dx = max(40, (x2 - x1) * 0.45)
            d = f"M{x1:.0f} {y1:.0f} C{x1 + dx:.0f} {y1:.0f} {x2 - dx:.0f} {y2:.0f} {x2:.0f} {y2:.0f}"
        out.append(f"<path d='{d}' class='edge' stroke-width='{w_for(count)}' "
                   "fill='none' marker-end='url(#ar)'/>")
        lx, ly = (x1 + x2) / 2, (y1 + y2) / 2 - 5
        out.append(f"<text x='{lx:.0f}' y='{ly:.0f}' class='edge-label' "
                   f"text-anchor='middle'>{count:,.0f}</text>")

    for a, (x, y) in pos.items():
        if a in (START, END):
            cx = x + (30 if a == START else 6)
            out.append(f"<circle cx='{cx:.0f}' cy='{y + node_h / 2:.0f}' r='9' "
                       f"class='terminal {'start' if a == START else 'end'}'/>")
            continue
        loops = g.self_loops.get(a, 0)
        out.append(f"<g class='node'><rect x='{x:.0f}' y='{y:.0f}' width='{node_w}' "
                   f"height='{node_h}' rx='9'/>"
                   f"<text x='{x + node_w / 2:.0f}' y='{y + 19:.0f}' text-anchor='middle' "
                   f"class='node-name'>{escape(a)}</text>"
                   f"<text x='{x + node_w / 2:.0f}' y='{y + 34:.0f}' text-anchor='middle' "
                   f"class='node-count'>{g.nodes[a]:,.0f} cases</text></g>")
        if loops:
            lx, ly = x + node_w / 2, y - 4
            out.append(f"<path d='M{lx - 26:.0f} {ly:.0f} C{lx - 20:.0f} {ly - 26:.0f} "
                       f"{lx + 20:.0f} {ly - 26:.0f} {lx + 24:.0f} {ly:.0f}' class='loop-edge' "
                       "fill='none' marker-end='url(#arl)'/>")
            out.append(f"<text x='{lx:.0f}' y='{ly - 26:.0f}' text-anchor='middle' "
                       f"class='loop-label'>&#8635; {loops:,.0f}</text>")
    out.append("</svg>")
    return "".join(out)
