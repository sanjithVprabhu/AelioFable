// DOM helpers and shared components. Data is only ever inserted as text nodes
// or attribute values; no payload reaches innerHTML.

export function h(tag, attrs, ...kids) {
  const ns = tag.startsWith("svg:") ? "http://www.w3.org/2000/svg" : null;
  const el = ns ? document.createElementNS(ns, tag.slice(4)) : document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === "class") el.setAttribute("class", Array.isArray(v) ? v.filter(Boolean).join(" ") : v);
      else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
      else if (k === "dataset") Object.assign(el.dataset, v);
      else if (k === "value" && !ns) el.value = v;
      else if (k === "checked" || k === "disabled" || k === "selected") { el[k] = !!v; if (v) el.setAttribute(k, ""); }
      else el.setAttribute(k, v === true ? "" : String(v));
    }
  }
  append(el, kids);
  return el;
}

function append(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k === null || k === undefined || k === false) continue;
    el.appendChild(k instanceof Node ? k : document.createTextNode(String(k)));
  }
}

export const svg = (tag, attrs, ...kids) => h("svg:" + tag, attrs, ...kids);
export function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }
export function mount(el, ...kids) { clear(el); append(el, kids); return el; }

export const enc = encodeURIComponent;
export function link(href, text, attrs = {}) { return h("a", { href, "data-link": "", ...attrs }, text); }
export const runHref = (id) => `/app/runs/${enc(id)}`;
export const taskHref = (id) => `/app/tasks/${enc(id)}`;
export const sessionHref = (id) => `/app/sessions/${enc(id)}`;
export const familyHref = (id) => `/app/families/${enc(id)}`;
export const variantHref = (id, fam) => `/app/variants/${enc(id)}${fam ? "?family=" + enc(fam) : ""}`;
export const workflowHref = (id) => `/app/workflows/${enc(id)}`;
export const experimentHref = (id) => `/app/experiments/${enc(id)}`;
export function compareHref(family, variants, extra = {}) {
  const q = new URLSearchParams();
  if (family) q.set("family", family);
  q.set("variants", variants.join(","));
  for (const [k, v] of Object.entries(extra)) if (v !== undefined && v !== null && v !== "") q.set(k, v);
  return `/app/compare?${q.toString()}`;
}

export function shortId(id, n = 10) {
  if (!id) return "—";
  const s = String(id);
  const raw = s.includes(":") ? s.split(":").slice(1).join(":") : s;
  return raw.length > n + 4 ? raw.slice(0, n + 4) + "…" : raw;
}

// --- formatting -------------------------------------------------------------------------
const nf = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });
export function fmtNum(v, digits = 0) {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return digits ? Number(v).toFixed(digits) : nf.format(Math.round(v));
}
export function fmtValue(v, unit) {
  if (v === null || v === undefined) return "—";
  switch (unit) {
    case "ratio": return (v * 100).toFixed(v >= 0.995 || v === 0 ? 0 : 1) + "%";
    case "usd": return v < 0.01 ? "$" + v.toFixed(5) : "$" + v.toFixed(v < 1 ? 4 : 2);
    case "ms": return v >= 10000 ? (v / 1000).toFixed(1) + " s" : (v >= 100 ? fmtNum(v) : v.toFixed(1)) + " ms";
    case "tokens": return fmtNum(v);
    default: return typeof v === "number" ? (Number.isInteger(v) ? fmtNum(v) : v.toFixed(2)) : String(v);
  }
}
export function fmtTime(ns) {
  if (!ns) return "—";
  const d = new Date(Number(ns) / 1e6);
  return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
export function fmtAgo(ns) {
  if (!ns) return "never";
  const s = (Date.now() - Number(ns) / 1e6) / 1000;
  if (s < 60) return `${Math.max(0, Math.round(s))}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

// Metric object: {value, unit, status, reason, measured_n, eligible_n}
export function metricText(m) {
  if (!m || typeof m !== "object") return fmtValue(m);
  return m.value === null || m.value === undefined ? "Unknown" : fmtValue(m.value, m.unit);
}
export function metricTitle(m) {
  if (!m || typeof m !== "object") return "";
  const parts = [];
  if (m.status && m.status !== "known") parts.push(m.status);
  if (m.reason) parts.push(m.reason);
  if (m.measured_n !== null && m.measured_n !== undefined)
    parts.push(`measured ${m.measured_n}${m.eligible_n ? " of " + m.eligible_n : ""}`);
  if (m.method) parts.push(m.method);
  return parts.join(" · ");
}
export function metricCell(m, opts = {}) {
  const unknown = !m || m.value === null || m.value === undefined;
  const el = h("span", { class: unknown ? "unknown" : "", title: metricTitle(m) || null }, metricText(m));
  const extra = [];
  if (m && m.status === "fixture" && !opts.noFixture) extra.push(h("span", { class: "badge fixture", title: "Fixture data: synthetic, not production evidence" }, "fixture"));
  if (m && m.status === "partial") extra.push(h("span", { class: "badge amber", title: m.reason || "" }, "partial"));
  if (m && m.evidence === "limited") extra.push(h("span", { class: "badge amber", title: m.reason || "" }, "limited"));
  return extra.length ? h("span", { class: "row", style: { gap: "4px" } }, el, extra) : el;
}
export function metricCard(label, m, basis) {
  const unknown = !m || m.value === null || m.value === undefined;
  return h("div", { class: "card metric" },
    h("div", { class: "label" }, label),
    h("div", { class: ["value", unknown && "unknown"], title: metricTitle(m) || null }, metricText(m)),
    h("div", { class: "basis" }, basis || metricBasis(m)));
}
export function metricBasis(m) {
  if (!m) return "";
  const bits = [];
  if (m.status === "fixture") bits.push("fixture");
  if (m.reason) bits.push(m.reason);
  else if (m.measured_n !== null && m.measured_n !== undefined) bits.push(`n=${m.measured_n}${m.eligible_n ? " of " + m.eligible_n : ""}`);
  return bits.join(" · ");
}

const STATUS_TONE = {
  completed: "green", pass: "green", succeeded: "green", complete: "green", active: "green", allow: "green", valid: "green", ready: "green", receiving: "green", answered: "green",
  failed: "red", fail: "red", error: "red", block: "red", blocked: "red", invalid: "red", interrupted: "red",
  running: "blue", pending: "blue", waiting_input: "amber", waiting: "amber", partial: "amber", inferred: "amber", would_block: "amber", observe: "amber", paused: "amber", limit_reached: "amber", cancelled: "neutral",
  incomplete: "amber", unknown: "neutral", draft: "neutral", disabled: "neutral", enforce: "dark", fixture: "fixture",
};
export function badge(text, tone) {
  const t = tone || STATUS_TONE[String(text).toLowerCase()] || "neutral";
  return h("span", { class: `badge ${t}` }, String(text ?? "—").replace(/_/g, " "));
}
export function evalBadge(e) { return e ? badge(e) : h("span", { class: "badge neutral", title: "No evaluation recorded" }, "not evaluated"); }

// --- states -----------------------------------------------------------------------------
export const loading = (what = "Loading") => h("div", { class: "loading", role: "status" }, `${what}…`);
export function emptyState(title, body, action) {
  return h("div", { class: "state" }, h("h2", null, title), body ? h("p", null, body) : null, action || null);
}
export function errorState(err, retry) {
  const msg = err && err.message ? err.message : String(err);
  return h("div", { class: "state error", role: "alert" },
    h("h2", null, err && err.status === 404 ? "Not found" : "Something went wrong"),
    h("p", null, msg),
    err && err.requestId ? h("p", { class: "meta" }, `Request ID ${err.requestId}`) : null,
    err && err.status === 404 ? h("a", { class: "btn", href: "/app/overview", "data-link": "" }, "Go to overview")
      : retry ? h("button", { class: "btn", onclick: retry }, "Retry") : null);
}

export function pageHead(title, sub, actions = [], crumbs = null) {
  return h("div", null,
    crumbs ? h("nav", { class: "crumbs", "aria-label": "Breadcrumb" }, crumbs.flatMap((c, i) => [i ? h("span", { "aria-hidden": "true" }, "/") : null, c])) : null,
    h("div", { class: "page-head" },
      h("div", null, h("h1", null, title), sub ? h("div", { class: "sub", title: typeof sub === "string" ? sub : null }, sub) : null),
      actions.length ? h("div", { class: "actions" }, actions) : null));
}

// --- table ------------------------------------------------------------------------------
// cols: [{key, label, num, render(row), sort: true, title}]
export function table(cols, rows, { caption, sortKey, sortDir = "desc", onSort, rowKey, empty = "No rows", stickyFirst } = {}) {
  if (!rows || !rows.length) return emptyState(empty);
  const thead = h("thead", null, h("tr", null, cols.map((c, i) => {
    const sorted = sortKey === c.key;
    const label = c.sort && onSort
      ? h("button", { class: "sort", onclick: () => onSort(c.key, sorted && sortDir === "desc" ? "asc" : "desc") },
          c.label, sorted ? (sortDir === "desc" ? " ↓" : " ↑") : "")
      : c.label;
    return h("th", { class: [c.num && "num", stickyFirst && i === 0 && "sticky-col"], scope: "col", title: c.title || null,
      "aria-sort": sorted ? (sortDir === "desc" ? "descending" : "ascending") : null }, label);
  })));
  const tbody = h("tbody", null, rows.map((r) => h("tr", { "data-key": rowKey ? rowKey(r) : null },
    cols.map((c, i) => h("td", { class: [c.num && "num", stickyFirst && i === 0 && "sticky-col"] },
      c.render ? c.render(r) : (r[c.key] ?? "—"))))));
  return h("div", { class: "table-wrap" }, h("table", null, caption ? h("caption", { class: "sr" }, caption) : null, thead, tbody));
}

export function kv(pairs) {
  return h("dl", { class: "kv" }, pairs.filter(Boolean).flatMap(([k, v]) => [h("dt", null, k), h("dd", null, v ?? "—")]));
}

export function tabs(items, active, onChange) {
  const bar = h("div", { class: "tabs", role: "tablist" });
  for (const it of items) {
    const b = h("button", { role: "tab", "aria-selected": String(it.id === active), tabindex: it.id === active ? "0" : "-1",
      onclick: () => {
        for (const o of bar.querySelectorAll("button")) { o.setAttribute("aria-selected", String(o === b)); o.tabIndex = o === b ? 0 : -1; }
        onChange(it.id);
      } }, it.label);
    b.addEventListener("keydown", (e) => {
      const btns = [...bar.querySelectorAll("button")];
      const i = btns.indexOf(b);
      if (e.key === "ArrowRight") { btns[(i + 1) % btns.length].focus(); e.preventDefault(); }
      if (e.key === "ArrowLeft") { btns[(i - 1 + btns.length) % btns.length].focus(); e.preventDefault(); }
    });
    bar.appendChild(b);
  }
  return bar;
}

export function codeBlock(obj) {
  return h("pre", { class: "code" }, typeof obj === "string" ? obj : JSON.stringify(obj, null, 2));
}

export function fieldErrors(err) {
  if (!err) return null;
  const f = err.fields || {};
  const keys = Object.keys(f);
  return h("div", { class: "err-summary", role: "alert", tabindex: "-1" },
    h("strong", null, err.message || "Request failed"),
    keys.length ? h("ul", null, keys.map((k) => h("li", null, `${k}: ${typeof f[k] === "string" ? f[k] : JSON.stringify(f[k])}`))) : null,
    err.requestId ? h("div", { class: "meta" }, `Request ID ${err.requestId}`) : null);
}

// --- dialog with focus management --------------------------------------------------------
export function dialog(title, body, actions = []) {
  return new Promise((resolve) => {
    const prev = document.activeElement;
    const dlg = h("dialog", { "aria-labelledby": "dlg-title" },
      h("div", { class: "dlg-head" }, h("h2", { id: "dlg-title", style: { margin: 0 } }, title), h("span", { class: "grow" }),
        h("button", { class: "icon-btn", "aria-label": "Close", onclick: () => close(null) }, "×")),
      h("div", { class: "dlg-body" }, body),
      h("div", { class: "dlg-foot" }, actions.map((a) => h("button", { class: ["btn", a.primary && "primary", a.danger && "danger"],
        onclick: async () => { if (a.onClick) { const r = await a.onClick(); if (r === false) return; close(a.value ?? r); } else close(a.value); } }, a.label))));
    function close(v) { dlg.close(); dlg.remove(); if (prev && prev.focus) prev.focus(); resolve(v); }
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); close(null); });
    document.body.appendChild(dlg);
    dlg.showModal();
  });
}

export function toast(msg, kind = "") {
  const t = h("div", { class: `toast ${kind}`, role: kind === "error" ? "alert" : "status" }, msg);
  document.getElementById("toasts").appendChild(t);
  setTimeout(() => t.remove(), kind === "error" ? 8000 : 4000);
}
export function announce(msg) {
  const a = document.getElementById("announcer");
  a.textContent = "";
  setTimeout(() => { a.textContent = msg; }, 30);
}

export function download(name, text, type = "application/octet-stream") {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = h("a", { href: url, download: name });
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function select(options, value, onchange, attrs = {}) {
  return h("select", { class: "select", onchange: (e) => onchange(e.target.value), ...attrs },
    options.map((o) => { const [v, l] = Array.isArray(o) ? o : [o, o]; return h("option", { value: v, selected: String(v) === String(value ?? "") }, l); }));
}

export function progressBar(done, total) {
  const pct = total ? Math.min(100, Math.round((done / total) * 100)) : 0;
  return h("div", { class: "progress", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": String(total || 0), "aria-valuenow": String(done || 0) },
    h("span", { style: { width: pct + "%" } }));
}
