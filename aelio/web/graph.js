// Evidence/transition graph: layered layout, typed edges, batch groups,
// pan/zoom/fit/fullscreen, search, keyboard navigation, table fallback, SVG export.
import { h, svg, clear, mount, download, announce, fmtValue, badge } from "./dom.js";

const NODE_W = 150, NODE_H = 46, X_GAP = 200, Y_GAP = 70, PAD = 40, LIMIT = 200;
const LAYOUT_EDGES = new Set(["dispatches", "consumes", "control", "retry_of", "observed_before", "inferred_match", "terminal", "transition"]);

// Normalise a run evidence graph or an aggregate transition map into {nodes, edges, groups}.
export function fromRunGraph(g) {
  const nodes = (g.nodes || []).map((n, i) => ({
    id: n.id, index: i, kind: n.kind, raw: n,
    label: n.kind === "model" ? "LLM" : n.kind === "tool" ? n.name : (n.label || n.name || n.kind),
    sub: subFor(n),
    error: n.status === "error" || !!n.error || !!n.business_error,
    blocked: n.gate_verdict === "block",
    unknown: !(n.status === "error" || n.error || n.business_error)
      && (n.status === "uncertain" || n.status === "unknown" || (n.status === "unset" && n.end_ns == null)),
    search: [n.name, n.label, n.kind, n.status, n.error, n.workflow_node, n.model].filter(Boolean).join(" ").toLowerCase(),
  }));
  const edges = (g.edges || []).filter((e) => e.type !== "contains").map((e, i) => ({ ...e, id: `e${i}` }));
  return { nodes, edges, groups: g.groups || [] };
}

export function fromMap(m) {
  const nodes = (m.nodes || []).map((n, i) => ({
    id: n.label, index: i, kind: n.kind, raw: n,
    label: n.kind === "model" ? "LLM" : n.label.replace(/^tool:/, "").replace(/^routing:/, "routing "),
    sub: `${n.supporting_runs} runs · ${n.occurrences}×`,
    error: false, blocked: false, search: n.label.toLowerCase(),
  }));
  const max = Math.max(1, ...(m.edges || []).map((e) => e.supporting_runs));
  const edges = (m.edges || []).map((e, i) => ({ ...e, id: `e${i}`, weight: 1 + 4 * (e.supporting_runs / max) }));
  return { nodes, edges, groups: [] };
}

function subFor(n) {
  const bits = [];
  if (n.kind === "tool" && n.attempt > 1) bits.push(`attempt ${n.attempt}`);
  if (n.kind === "model" && (n.input_tokens || n.output_tokens)) bits.push(`${(n.input_tokens || 0) + (n.output_tokens || 0)} tok`);
  if (n.duration_ms !== null && n.duration_ms !== undefined) bits.push(fmtValue(n.duration_ms, "ms"));
  if (n.gate_verdict && n.gate_verdict !== "allow") bits.push(n.gate_verdict.replace("_", " "));
  if (n.business_error) bits.push(String(n.business_error).slice(0, 18));
  else if (n.error) bits.push(String(n.error).slice(0, 18));
  return bits.join(" · ");
}

function layout(nodes, edges) {
  const idx = new Map(nodes.map((n, i) => [n.id, i]));
  const out = nodes.map(() => []);
  const seen = new Set();
  for (const e of edges) {
    if (!LAYOUT_EDGES.has(e.type)) continue;
    const a = idx.get(e.src), b = idx.get(e.dst);
    if (a === undefined || b === undefined || a === b) continue;
    const k = a + ">" + b;
    if (!seen.has(k)) { seen.add(k); out[a].push(b); }
  }
  // Remove back edges (cycle-safe) with iterative DFS in input order.
  const state = new Uint8Array(nodes.length), keep = nodes.map(() => []);
  for (let s = 0; s < nodes.length; s++) {
    if (state[s]) continue;
    const stack = [[s, 0]]; state[s] = 1;
    while (stack.length) {
      const top = stack[stack.length - 1];
      const [v, i] = top;
      if (i < out[v].length) {
        top[1]++;
        const w = out[v][i];
        if (state[w] === 0) { keep[v].push(w); state[w] = 1; stack.push([w, 0]); }
        else if (state[w] === 2) keep[v].push(w);
      } else { state[v] = 2; stack.pop(); }
    }
  }
  const indeg = nodes.map(() => 0);
  keep.forEach((ws) => ws.forEach((w) => indeg[w]++));
  const layer = nodes.map(() => 0);
  const q = [];
  indeg.forEach((d, i) => { if (!d) q.push(i); });
  const deg = indeg.slice();
  while (q.length) {
    const v = q.shift();
    for (const w of keep[v]) { layer[w] = Math.max(layer[w], layer[v] + 1); if (--deg[w] === 0) q.push(w); }
  }
  const layers = [];
  layer.forEach((l, i) => (layers[l] = layers[l] || []).push(i));
  const preds = nodes.map(() => []);
  keep.forEach((ws, v) => ws.forEach((w) => preds[w].push(v)));
  const pos = new Float64Array(nodes.length);
  layers.forEach((L) => L.forEach((v, i) => (pos[v] = i)));
  for (let pass = 0; pass < 3; pass++) {
    for (const L of layers) {
      if (!L) continue;
      L.sort((a, b) => bary(a) - bary(b) || a - b);
      L.forEach((v, i) => (pos[v] = i));
    }
  }
  function bary(v) { const p = preds[v]; return p.length ? p.reduce((s, u) => s + pos[u], 0) / p.length : pos[v]; }
  const maxRows = Math.max(1, ...layers.map((L) => (L ? L.length : 0)));
  const coords = new Map();
  layers.forEach((L, li) => {
    if (!L) return;
    const off = ((maxRows - L.length) * Y_GAP) / 2;
    L.forEach((v, i) => coords.set(nodes[v].id, { x: PAD + li * X_GAP, y: PAD + off + i * Y_GAP, layer: li }));
  });
  return { coords, width: PAD * 2 + (layers.length - 1) * X_GAP + NODE_W, height: PAD * 2 + (maxRows - 1) * Y_GAP + NODE_H };
}

// Deterministic projection of a large graph into at most `limit` visible units:
// repeated consecutive steps, then model turns, then bounded step ranges. Members
// keep their exact ids; edges are remapped to the owning unit and internal edges are
// dropped. Storage, fingerprints and metrics are never touched.
const projCache = new Map();
export function collapse(data, limit = LIMIT, key = null) {
  if (data.nodes.length <= limit) return null;
  const ck = key ? `${key}|${limit}` : null;
  if (ck && projCache.has(ck)) return projCache.get(ck);
  const nodes = [...data.nodes].sort((a, b) => a.index - b.index);
  let units = [];
  for (const n of nodes) {
    const last = units[units.length - 1];
    const sig = `${n.kind}|${n.label}`;
    if (last && last.sig === sig) last.members.push(n);
    else units.push({ sig, members: [n], how: "repeat" });
  }
  if (units.length > limit) {
    const turns = [];
    for (const u of units) {
      if (!turns.length || u.members[0].kind === "model") turns.push({ members: [], how: "turn" });
      turns[turns.length - 1].members.push(...u.members);
    }
    units = turns;
  }
  if (units.length > limit) {
    const per = Math.ceil(units.length / limit), out = [];
    for (let i = 0; i < units.length; i += per) out.push({ members: units.slice(i, i + per).flatMap((u) => u.members), how: "range" });
    units = out;
  }
  const groups = [], owner = new Map();
  let turnNo = 0;
  for (const u of units) {
    if (u.how === "turn") turnNo++;
    if (u.members.length === 1) { owner.set(u.members[0].id, u.members[0].id); continue; }
    const m = u.members, first = m[0], lastM = m[m.length - 1];
    const gid = `group:${first.id}`;
    const errors = m.filter((x) => x.error).length, blocked = m.filter((x) => x.blocked).length;
    const retries = m.filter((x) => x.raw && x.raw.attempt > 1).length;
    const unknown = m.filter((x) => x.unknown).length;
    const starts = m.map((x) => x.raw && x.raw.start_ns).filter((v) => v != null), ends = m.map((x) => x.raw && x.raw.end_ns).filter((v) => v != null);
    const wall = starts.length && ends.length ? (Math.max(...ends) - Math.min(...starts)) / 1e6 : null;
    const label = u.how === "repeat" ? `${first.label} ×${m.length}` : u.how === "turn" ? `Turn ${turnNo} · ${m.length} ops` : `Steps ${first.index + 1}–${lastM.index + 1}`;
    const bits = [`${m.length} ops`];
    if (errors) bits.push(`${errors} error${errors > 1 ? "s" : ""}`);
    if (blocked) bits.push(`${blocked} blocked`);
    if (unknown) bits.push(`${unknown} unknown`);
    if (retries) bits.push(`${retries} retr${retries > 1 ? "ies" : "y"}`);
    if (wall != null) bits.push(`wall ${fmtValue(wall, "ms")}`);
    const g = { id: gid, index: first.index, kind: "group", label, sub: bits.join(" · "), error: errors > 0, blocked: blocked > 0, unknown: unknown > 0, group: true,
      members: m.map((x) => x.id), how: u.how, search: "", raw: { id: gid, kind: "group", how: u.how, members: m.map((x) => x.id), errors, blocked, unknown, retries, wall_ms: wall } };
    groups.push(g);
    for (const x of m) owner.set(x.id, gid);
  }
  const res = { groups, owner, byId: new Map(groups.map((g) => [g.id, g])) };
  if (ck) { projCache.set(ck, res); if (projCache.size > 20) projCache.delete(projCache.keys().next().value); }
  return res;
}

export function graphView(data, { onSelectNode, onSelectEdge, title = "Execution graph", mapMode = false, cacheKey = null, focus = null } = {}) {
  const proj = collapse(data, LIMIT, cacheKey);
  const open = [];
  let drawer = null, tablePage = 0;
  const nodeById = new Map(data.nodes.map((n) => [n.id, n]));
  let view = "graph";
  let selected = null;
  let k = 1, tx = 0, ty = 0;
  const root = h("div", { class: "graph" });
  const toolbar = h("div", { class: "graph-tools", role: "toolbar", "aria-label": `${title} controls` });
  const body = h("div");
  const legend = h("div", { class: "legend" },
    h("span", null, "declared"), h("span", { class: "l-obs" }, "observed order"), h("span", { class: "l-inf" }, "inferred"),
    mapMode ? null : h("span", { class: "l-retry" }, "retry"),
    h("em", null, mapMode ? "Edge width = supporting runs. Aggregate transitions, not one execution path." : "Shaded box = tool batch (overlap class shown)."));
  root.append(toolbar, body, legend);

  const search = h("input", { class: "input", type: "search", placeholder: "Find node…", "aria-label": "Find node in graph" });
  const btn = (label, fn, aria) => h("button", { class: "btn small", onclick: fn, "aria-label": aria || label, title: aria || label }, label);
  toolbar.append(
    btn("Graph", () => { view = "graph"; draw(); }, "Show graph"), btn("Table", () => { view = "table"; draw(); }, "Show accessible table"),
    h("span", { class: "grow" }), search,
    btn("−", () => zoom(1 / 1.25), "Zoom out"), btn("+", () => zoom(1.25), "Zoom in"),
    btn("Fit", () => fit(), "Fit to view"), btn("Reset", () => { k = 1; tx = 0; ty = 0; apply(); }, "Reset zoom"),
    btn("⛶", () => (document.fullscreenElement ? document.exitFullscreen() : root.requestFullscreen && root.requestFullscreen()), "Toggle fullscreen"),
    btn("SVG", () => exportSvg(), "Export the visible view as SVG"), btn("JSON", () => download("graph.json", JSON.stringify(data.raw || { nodes: data.nodes.map((n) => n.raw), edges: data.edges }, null, 2), "application/json"), "Export the complete graph data as JSON"));
  search.addEventListener("input", () => highlight(search.value.trim().toLowerCase()));
  search.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter") return;
    ev.preventDefault();
    const q = search.value.trim().toLowerCase();
    const hit = q && data.nodes.find((n) => n.search.includes(q));
    if (hit) reveal(hit.id);
  });

  let svgEl = null, gRoot = null, nodeEls = new Map(), edgeEls = new Map();

  function ownerOf(id) {
    if (!proj) return id;
    const g = proj.owner.get(id);
    return g && g !== id && !open.includes(g) ? g : id;
  }
  function visibleCount() {
    if (!proj) return data.nodes.length;
    return new Set(data.nodes.map((n) => ownerOf(n.id))).size;
  }
  function visible() {
    if (!proj) return data;
    const seen = new Set(), nodes = [];
    for (const n of data.nodes) {
      const o = ownerOf(n.id);
      if (seen.has(o)) continue;
      seen.add(o);
      nodes.push(o === n.id ? n : proj.byId.get(o));
    }
    const edges = [];
    for (const e of data.edges) {
      const a = ownerOf(e.src), b = ownerOf(e.dst);
      if (a === b) continue;
      edges.push(a === e.src && b === e.dst ? e : { ...e, src: a, dst: b, id: `${e.id}~` });
    }
    const groups = (data.groups || []).filter((g) => g.members.every((m) => seen.has(m)));
    return { nodes, edges, groups };
  }
  function expandGroup(gid) {
    const g = proj.byId.get(gid);
    if (!g) return false;
    if (g.members.length > LIMIT) { showMembers(g, 0); return false; }
    open.push(gid);
    while (visibleCount() > LIMIT && open.length > 1) open.shift();
    if (visibleCount() > LIMIT) { open.pop(); showMembers(g, 0); return false; }
    drawer = null;
    return true;
  }
  function collapseAll() { open.length = 0; drawer = null; draw(); }
  function showMembers(g, page, mark) {
    drawer = { g, page, mark };
    draw();
  }

  function draw() {
    clear(body);
    if (!data.nodes.length) { body.append(h("div", { class: "state" }, "No operations recorded for this graph.")); return; }
    if (proj) body.append(h("div", { class: "notice graph-collapse", role: "status", "data-visible": String(visibleCount()), "data-total": String(data.nodes.length) },
      h("strong", null, `Large graph: ${data.nodes.length} operations, ${visibleCount()} visible`),
      h("span", null, `Collapsed into ${proj.groups.length} groups (repeated steps, model turns, step ranges) so at most ${LIMIT} nodes render. Select a group to expand it; search finds hidden operations. Stored graph, fingerprint and metrics are unchanged.`),
      open.length ? h("button", { class: "btn small", onclick: collapseAll }, "Collapse all") : null));
    if (drawer) body.append(membersDrawer());
    if (view === "table") return body.append(tableView());
    const d = visible();
    const lay = layout(d.nodes, d.edges);
    nodeEls = new Map(); edgeEls = new Map();
    gRoot = svg("g");
    const defs = svg("defs", null, ["declared", "observed", "inferred", "sel"].map((c) =>
      svg("marker", { id: `arr-${c}`, viewBox: "0 0 10 10", refX: "9", refY: "5", markerWidth: "9", markerHeight: "9", markerUnits: "userSpaceOnUse", orient: "auto-start-reverse" },
        svg("path", { d: "M0,0 L10,5 L0,10 z", class: `arrow-${c}`, fill: c === "inferred" ? "var(--amber)" : c === "sel" ? "var(--focus)" : "var(--muted)" }))));
    // batch groups
    for (const gr of d.groups || []) {
      const pts = gr.members.map((m) => lay.coords.get(m)).filter(Boolean);
      if (pts.length < 2) continue;
      const x0 = Math.min(...pts.map((p) => p.x)) - 10, y0 = Math.min(...pts.map((p) => p.y)) - 22;
      const x1 = Math.max(...pts.map((p) => p.x)) + NODE_W + 10, y1 = Math.max(...pts.map((p) => p.y)) + NODE_H + 10;
      gRoot.append(svg("rect", { class: "g-group", x: x0, y: y0, width: x1 - x0, height: y1 - y0, rx: 10 }),
        svg("text", { class: "g-group-label", x: x0 + 8, y: y0 + 14 }, `batch · ${gr.overlap}`));
    }
    // edges (one path per ordered pair; types merged)
    const pairs = new Map();
    for (const e of d.edges) {
      if (!lay.coords.has(e.src) || !lay.coords.has(e.dst)) continue;
      const key = e.src + "→" + e.dst;
      const p = pairs.get(key);
      if (p) { p.types.push(e.type); p.items.push(e); if (rank(e.provenance) < rank(p.provenance)) p.provenance = e.provenance; }
      else pairs.set(key, { ...e, types: [e.type], items: [e] });
    }
    for (const e of pairs.values()) {
      const a = lay.coords.get(e.src), b = lay.coords.get(e.dst);
      let dpath;
      if (b.layer > a.layer) {
        const x1 = a.x + NODE_W, y1 = a.y + NODE_H / 2, x2 = b.x, y2 = b.y + NODE_H / 2, mx = (x1 + x2) / 2;
        dpath = `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
      } else {
        const x1 = a.x + NODE_W / 2, y1 = a.y + NODE_H, x2 = b.x + NODE_W / 2, y2 = b.y + NODE_H, dy = 40 + Math.abs(a.x - b.x) / 8;
        dpath = `M${x1},${y1} C${x1},${y1 + dy} ${x2},${y2 + dy} ${x2},${y2}`;
      }
      const cls = ["g-edge", e.provenance, e.types.includes("retry_of") && "retry_of", e.errPath && "err-path"].filter(Boolean).join(" ");
      const path = svg("path", { d: dpath, class: cls, "marker-end": `url(#arr-${e.provenance === "inferred" ? "inferred" : e.provenance === "observed" ? "observed" : "declared"})`,
        style: e.weight ? `stroke-width:${e.weight}` : null });
      const hit = svg("path", { d: dpath, class: "g-edge-hit" },
        svg("title", null, `${e.types.join(", ")} · ${e.provenance}${e.supporting_runs ? ` · ${e.supporting_runs} runs` : ""}${e.reason ? ` · ${e.reason}` : ""}`));
      hit.addEventListener("click", (ev) => { ev.stopPropagation(); selectEdge(e); });
      edgeEls.set(e.src + "→" + e.dst, path);
      gRoot.append(path, hit);
    }
    // nodes
    const order = [...d.nodes].sort((x, y) => lay.coords.get(x.id).layer - lay.coords.get(y.id).layer || lay.coords.get(x.id).y - lay.coords.get(y.id).y);
    for (const n of order) {
      const c = lay.coords.get(n.id);
      const aux = n.kind !== "model" && n.kind !== "tool";
      const shape = aux
        ? svg("polygon", { points: hexagon(c.x, c.y) })
        : svg("rect", { x: c.x, y: c.y, width: NODE_W, height: NODE_H, rx: n.kind === "model" ? 23 : 8 });
      const g = svg("g", { class: ["g-node", n.kind === "model" ? "model" : n.kind === "tool" ? "tool" : "aux", n.group && "group", n.error && "error", n.unknown && "unknown", n.raw && n.raw.retries && "retried"].filter(Boolean).join(" "),
        tabindex: "0", role: "button", "data-id": n.id,
        "aria-label": `${n.group ? "collapsed group" : n.kind} ${n.label}${n.sub ? ", " + n.sub : ""}${n.error ? ", error" : ""}${n.unknown && !n.group ? ", outcome unknown" : ""}`, "aria-expanded": n.group ? "false" : null },
        shape,
        svg("text", { x: c.x + NODE_W / 2, y: c.y + (n.sub ? 19 : 28), "text-anchor": "middle", "font-weight": "600" }, trunc(n.label, 20)),
        n.sub ? svg("text", { class: "sub", x: c.x + NODE_W / 2, y: c.y + 35, "text-anchor": "middle" }, trunc(n.sub, 24)) : null,
        n.error || n.blocked || n.unknown ? [svg("circle", { class: "g-badge", cx: c.x + NODE_W - 4, cy: c.y + 4, r: 8 }), svg("text", { class: "g-badge-t", x: c.x + NODE_W - 4, y: c.y + 8, "text-anchor": "middle" }, n.blocked ? "⛔" : n.error ? "!" : "?")] : null,
        svg("title", null, `${n.kind}: ${n.raw && n.raw.label ? n.raw.label : n.label}${n.sub ? "\n" + n.sub : ""}`));
      g.addEventListener("click", (ev) => { ev.stopPropagation(); selectNode(n.id); });
      g.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); selectNode(n.id); }
      });
      nodeEls.set(n.id, g);
      gRoot.append(g);
    }
    svgEl = svg("svg", { role: "img", tabindex: "0", "aria-label": `${title}: ${d.nodes.length} operations, ${pairs.size} connections. Use Table view for a list.`,
      "data-w": lay.width, "data-h": lay.height }, defs, gRoot);
    body.append(svgEl);
    bindPanZoom();
    requestAnimationFrame(() => { fit(); if (selected) mark(selected); if (search.value) highlight(search.value.trim().toLowerCase()); });
  }

  function rank(p) { return { declared: 0, observed: 1, inferred: 2 }[p] ?? 3; }
  function hexagon(x, y) {
    const w = NODE_W, hh = NODE_H, i = 12;
    return [[x + i, y], [x + w - i, y], [x + w, y + hh / 2], [x + w - i, y + hh], [x + i, y + hh], [x, y + hh / 2]].map((p) => p.join(",")).join(" ");
  }
  function trunc(s, n) { s = String(s || ""); return s.length > n ? s.slice(0, n - 1) + "…" : s; }

  function apply() { if (gRoot) gRoot.setAttribute("transform", `translate(${tx},${ty}) scale(${k})`); }
  function zoom(f, cx, cy) {
    if (!svgEl) return;
    const r = svgEl.getBoundingClientRect();
    cx = cx ?? r.width / 2; cy = cy ?? r.height / 2;
    const nk = Math.min(3, Math.max(0.2, k * f));
    tx = cx - ((cx - tx) * nk) / k; ty = cy - ((cy - ty) * nk) / k; k = nk; apply();
  }
  function fit() {
    if (!svgEl) return;
    const r = svgEl.getBoundingClientRect();
    const w = +svgEl.dataset.w, hh = +svgEl.dataset.h;
    if (!r.width || !w) return;
    k = Math.min(1.4, Math.max(0.2, Math.min(r.width / w, r.height / hh)));
    tx = w * k > r.width ? 16 : (r.width - w * k) / 2;
    ty = hh * k > r.height ? 16 : (r.height - hh * k) / 2; apply();
  }
  function bindPanZoom() {
    let drag = null;
    svgEl.addEventListener("wheel", (e) => {
      e.preventDefault();
      const r = svgEl.getBoundingClientRect();
      zoom(e.deltaY < 0 ? 1.12 : 1 / 1.12, e.clientX - r.left, e.clientY - r.top);
    }, { passive: false });
    svgEl.addEventListener("pointerdown", (e) => { if (e.target.closest(".g-node") || e.target.classList.contains("g-edge-hit")) return; drag = { x: e.clientX, y: e.clientY, tx, ty }; svgEl.setPointerCapture(e.pointerId); });
    svgEl.addEventListener("pointermove", (e) => { if (!drag) return; tx = drag.tx + e.clientX - drag.x; ty = drag.ty + e.clientY - drag.y; apply(); });
    svgEl.addEventListener("pointerup", () => { drag = null; });
    svgEl.addEventListener("keydown", (e) => {
      if (e.target !== svgEl) return;
      const step = 40;
      const map = { ArrowLeft: [step, 0], ArrowRight: [-step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] };
      if (map[e.key]) { tx += map[e.key][0]; ty += map[e.key][1]; apply(); e.preventDefault(); }
      else if (e.key === "+" || e.key === "=") { zoom(1.25); e.preventDefault(); }
      else if (e.key === "-") { zoom(1 / 1.25); e.preventDefault(); }
      else if (e.key === "0") { fit(); e.preventDefault(); }
    });
  }

  function mark(id) {
    for (const [nid, el] of nodeEls) el.classList.toggle("selected", nid === id);
  }
  function selectNode(id) {
    if (proj && proj.byId.has(id) && !open.includes(id)) {
      if (expandGroup(id)) { draw(); requestAnimationFrame(() => focusNode(proj.byId.get(id).members[0])); }
      return;
    }
    selected = id; mark(id);
    for (const el of edgeEls.values()) el.classList.remove("selected");
    const n = nodeById.get(id);
    if (n && onSelectNode) onSelectNode(n.raw, n);
  }
  function focusNode(id) { const el = nodeEls.get(id); if (el) el.focus(); }
  // Reveal an operation even when it is inside a collapsed group.
  function reveal(id) {
    if (!nodeById.has(id)) return false;
    const o = ownerOf(id);
    if (o !== id) {
      const g = proj.byId.get(o);
      if (g.members.length > LIMIT || !expandGroup(o)) { showMembers(g, Math.floor(g.members.indexOf(id) / 50), id); return true; }
      if (view !== "graph") view = "graph";
      draw();
    }
    requestAnimationFrame(() => { selectNode(id); focusNode(id); });
    return true;
  }
  function selectEdge(e) {
    for (const el of edgeEls.values()) el.classList.remove("selected");
    const el = edgeEls.get(e.src + "→" + e.dst);
    if (el) el.classList.add("selected");
    if (onSelectEdge) onSelectEdge(e);
  }
  function highlight(q) {
    let hits = 0, hidden = 0;
    const hitOwners = new Set();
    for (const n of data.nodes) {
      if (q && n.search.includes(q)) { hits++; const o = ownerOf(n.id); hitOwners.add(o); if (o !== n.id) hidden++; }
    }
    for (const [id, el] of nodeEls) {
      el.classList.toggle("hit", hitOwners.has(id));
      el.classList.toggle("dim", !!q && !hitOwners.has(id));
    }
    if (q) announce(`${hits} matching operation${hits === 1 ? "" : "s"}${hidden ? `, ${hidden} inside collapsed groups (press Enter to reveal the first)` : ""}`);
  }

  function tableView() {
    const PAGE = 100;
    const inc = new Map(), outg = new Map();
    for (const e of data.edges) {
      (outg.get(e.src) || outg.set(e.src, []).get(e.src)).push(e);
      (inc.get(e.dst) || inc.set(e.dst, []).get(e.dst)).push(e);
    }
    const name = (id) => { const n = nodeById.get(id); return n ? n.label : id; };
    const pages = Math.max(1, Math.ceil(data.nodes.length / PAGE));
    tablePage = Math.min(tablePage, pages - 1);
    const rows = data.nodes.slice(tablePage * PAGE, (tablePage + 1) * PAGE);
    const pager = pages > 1 ? h("div", { class: "row", style: { margin: "8px" } },
      h("button", { class: "btn small", disabled: tablePage === 0, onclick: () => { tablePage--; draw(); } }, "Previous"),
      h("span", { class: "meta" }, `Operations ${tablePage * PAGE + 1}–${Math.min(data.nodes.length, (tablePage + 1) * PAGE)} of ${data.nodes.length} · page ${tablePage + 1} of ${pages}`),
      h("button", { class: "btn small", disabled: tablePage >= pages - 1, onclick: () => { tablePage++; draw(); } }, "Next")) : null;
    return h("div", null, pager, h("div", { class: "table-wrap", style: { maxHeight: "440px" } }, h("table", null,
      h("caption", { class: "sr" }, `${title} as a table`),
      h("thead", null, h("tr", null, ["#", "Kind", "Operation", "Group", "Detail", "From", "To"].map((c) => h("th", { scope: "col" }, c)))),
      h("tbody", null, rows.map((n) => h("tr", null,
        h("td", { class: "num" }, String(n.index + 1)), h("td", null, n.kind),
        h("td", null, h("button", { class: "btn small", onclick: () => { view = "graph"; reveal(n.id); } }, n.label), n.error ? " " : null, n.error ? badge("error") : null),
        h("td", null, proj && proj.owner.get(n.id) !== n.id ? proj.byId.get(proj.owner.get(n.id)).label : "—"),
        h("td", null, n.sub || "—"),
        h("td", null, (inc.get(n.id) || []).slice(0, 6).map((e) => `${name(e.src)} (${e.type}, ${e.provenance})`).join("; ") || "—"),
        h("td", null, (outg.get(n.id) || []).slice(0, 6).map((e) => `${name(e.dst)} (${e.type}, ${e.provenance})`).join("; ") || "—")))))), pager);
  }

  function membersDrawer() {
    const PAGE = 50, { g, page, mark: markId } = drawer;
    const pages = Math.ceil(g.members.length / PAGE);
    const ids = g.members.slice(page * PAGE, (page + 1) * PAGE);
    return h("section", { class: "card", style: { margin: "8px" }, role: "region", "aria-label": `Members of ${g.label}` },
      h("div", { class: "row" }, h("strong", null, `${g.label}: ${g.members.length} operations`), h("span", { class: "meta" }, `${g.sub}. Too many to draw at once; listed ${PAGE} per page.`),
        h("span", { class: "grow" }), h("button", { class: "btn small", onclick: () => { drawer = null; draw(); } }, "Close")),
      h("ol", { start: String(page * PAGE + 1), class: "mono" }, ids.map((id) => { const n = nodeById.get(id); return h("li", { class: id === markId ? "hit" : null }, `${n.kind} ${n.label}${n.sub ? " · " + n.sub : ""}${n.error ? " · error" : ""}`); })),
      pages > 1 ? h("div", { class: "row" },
        h("button", { class: "btn small", disabled: page === 0, onclick: () => showMembers(g, page - 1) }, "Previous"),
        h("span", { class: "meta" }, `page ${page + 1} of ${pages}`),
        h("button", { class: "btn small", disabled: page >= pages - 1, onclick: () => showMembers(g, page + 1) }, "Next")) : null);
  }

  function exportSvg() {
    if (!svgEl) return;
    const cs = getComputedStyle(document.documentElement);
    const v = (n) => cs.getPropertyValue(n).trim();
    const clone = svgEl.cloneNode(true);
    clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
    clone.setAttribute("width", svgEl.dataset.w); clone.setAttribute("height", svgEl.dataset.h);
    const content = clone.querySelector("defs + g");
    if (content) content.removeAttribute("transform");
    const style = document.createElementNS("http://www.w3.org/2000/svg", "style");
    style.textContent = `text{font:12px sans-serif;fill:${v("--node-tool-ink")}} .sub{font-size:10.5px;fill:${v("--muted")}}
      .g-node.model rect{fill:${v("--node-model")}} .g-node.model text{fill:${v("--node-model-ink")}}
      .g-node.tool rect,.g-node.aux polygon{fill:${v("--node-tool")};stroke:${v("--line-2")}} .g-node.error rect{stroke:${v("--red")};stroke-width:2}
      .g-edge{fill:none;stroke:${v("--muted")};stroke-width:1.4} .g-edge.inferred{stroke-dasharray:6 4;stroke:${v("--amber")}} .g-edge.observed{stroke-dasharray:2 4}
      .g-edge-hit{fill:none;stroke:none} .g-group{fill:${v("--blue-bg")};stroke:${v("--blue")};stroke-dasharray:4 3} .g-group-label{fill:${v("--blue")};font-size:11px}`;
    clone.insertBefore(style, clone.firstChild);
    const bg = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    bg.setAttribute("width", "100%"); bg.setAttribute("height", "100%"); bg.setAttribute("fill", v("--surface-2"));
    clone.insertBefore(bg, style.nextSibling);
    download("aelio-graph.svg", new XMLSerializer().serializeToString(clone), "image/svg+xml");
  }

  draw();
  if (focus) requestAnimationFrame(() => reveal(focus));
  return { el: root, select: (id) => (nodeById.has(id) && ownerOf(id) !== id ? reveal(id) : selectNode(id)), reveal, redraw: draw };
}

export function graphPanel(title, data, opts) {
  const view = graphView(data, { ...opts, title });
  return { el: mount(h("section", { class: "card flush", "aria-label": title }), view.el), view };
}
