import { h, mount, table, link, metricCell, badge, evalBadge, runHref, taskHref, familyHref, shortId, fmtTime, pageHead, emptyState, select, enc } from "../dom.js";
import { liveRefresh, scopeQuery } from "./common.js";

const KEYS = ["family", "status", "completeness", "evaluation", "mode", "q", "variant", "tool_variant", "fixture", "task", "session", "experiment", "include_sandbox", "sort", "order"];

export async function render(ctx) {
  const { api } = ctx;
  const out = h("div");
  const families = (await api.get("/families", { signal: ctx.signal })).data;
  const cursors = [null];
  let page = 0;

  const val = (k) => ctx.query.get(k) || "";
  const set = (k) => (v) => { ctx.setQuery({ [k]: v }); ctx.query = new URLSearchParams(location.search); cursors.length = 1; page = 0; load(); };
  const qbox = h("input", { class: "input", type: "search", placeholder: "Search runs (tool, family, id, text)", value: val("q"), "aria-label": "Search runs" });
  let t;
  qbox.addEventListener("input", () => { clearTimeout(t); t = setTimeout(() => set("q")(qbox.value), 300); });
  const field = (label, el) => h("div", { class: "field" }, h("label", null, label), el);
  const filters = h("div", { class: "filters" },
    field("Search", qbox),
    field("Family", select([["", "All families"], ...families.map((f) => [f.family_id, f.name])], val("family"), set("family"), { "aria-label": "Family" })),
    field("Status", select(["", "completed", "waiting_input", "failed", "running", "cancelled", "limit_reached", "interrupted", "unknown"].map((s) => [s, s ? s.replace("_", " ") : "Any status"]), val("status"), set("status"), { "aria-label": "Status" })),
    field("Outcome", select([["", "Any outcome"], ["pass", "pass"], ["fail", "fail"], ["partial", "partial"], ["unknown", "unknown"], ["none", "not evaluated"]], val("evaluation"), set("evaluation"), { "aria-label": "Outcome" })),
    field("Evidence", select([["", "Any evidence"], ["complete", "complete"], ["inferred", "inferred"], ["incomplete", "incomplete"]], val("completeness"), set("completeness"), { "aria-label": "Evidence" })),
    field("Mode", select([["", "Any mode"], ["agent", "agent"], ["workflow", "workflow"], ["fallback", "fallback"]], val("mode"), set("mode"), { "aria-label": "Mode" })),
    field("Source", select([["", "Production + demo"], ["true", "Include sandbox (eval)"]], val("include_sandbox"), set("include_sandbox"), { "aria-label": "Include sandbox runs" })),
    field("Sort", select([["", "Newest first"], ["latency", "Slowest first"], ["model_calls", "Most model calls"], ["tokens", "Most tokens"]], val("sort"), set("sort"), { "aria-label": "Sort" })));

  async function load() {
    const q = scopeQuery(ctx, { limit: 50 });
    for (const k of KEYS) if (val(k)) q[k] = val(k);
    if (cursors[page]) q.cursor = cursors[page];
    const r = await api.get("/runs", { query: q, signal: ctx.signal });
    if (!ctx.isCurrent()) return;
    cursors[page + 1] = r.meta.next_cursor;
    const exportQ = new URLSearchParams(Object.entries(q).filter(([k]) => k !== "cursor" && k !== "limit"));
    const chips = KEYS.filter((k) => val(k) && !["sort", "order", "q"].includes(k)).map((k) => h("button", { class: "chip", onclick: () => set(k)(""), "aria-label": `Remove filter ${k}` }, `${k}: ${val(k)} ×`));
    mount(out,
      chips.length ? h("div", { class: "chips", style: { marginBottom: "8px" } }, chips, h("button", { class: "chip", onclick: () => { ctx.setQuery(Object.fromEntries(KEYS.map((k) => [k, null]))); ctx.query = new URLSearchParams(location.search); qbox.value = ""; load(); } }, "Clear all")) : null,
      (r.meta.warnings || []).map((w) => h("div", { class: "notice" }, w)),
      r.data.length ? h("div", { class: "card flush" }, table([
        { key: "run", label: "Run", render: (x) => h("div", null, link(runHref(x.run_id), shortId(x.run_id), { class: "id" }), x.run_seq > 1 ? h("div", { class: "sub" }, `run ${x.run_seq} of task`) : null) },
        { key: "task", label: "Task", render: (x) => link(taskHref(x.task_id), shortId(x.task_id), { class: "id" }) },
        { key: "family", label: "Family", render: (x) => (x.family_id ? link(familyHref(x.family_id), x.family_id) : h("span", { class: "muted" }, "unclassified")) },
        { key: "status", label: "Status", render: (x) => badge(x.status) },
        { key: "evaluation", label: "Outcome", render: (x) => evalBadge(x.evaluation) },
        { key: "mode", label: "Mode", render: (x) => h("span", null, x.mode || "—", x.fallback_reason ? h("div", { class: "sub" }, x.fallback_reason) : null) },
        { key: "mc", label: "Model calls", num: true, render: (x) => String(x.model_calls ?? "—") },
        { key: "ta", label: "Tool attempts", num: true, render: (x) => h("span", null, String(x.tool_attempts ?? "—"), x.blocked_calls ? h("div", { class: "sub" }, `${x.blocked_calls} blocked`) : null) },
        { key: "tokens", label: "Tokens", num: true, render: (x) => metricCell(x.tokens) },
        { key: "latency", label: "Latency", num: true, render: (x) => metricCell(x.latency, { noFixture: true }) },
        { key: "evidence", label: "Evidence", render: (x) => h("span", { title: (x.completeness_reasons || []).join(", ") }, badge(x.completeness)) },
        { key: "start", label: "Started", render: (x) => fmtTime(x.start_ns) },
      ], r.data, { caption: "Runs", rowKey: (x) => x.run_id }),
        h("div", { class: "pager" },
          h("span", { class: "meta" }, `Page ${page + 1} · ${r.data.length} runs${r.meta.total !== null && r.meta.total !== undefined ? ` of ${r.meta.total}` : ""} · snapshot ${r.meta.snapshot_id}`),
          h("div", { class: "row" },
            h("a", { class: "btn small", href: `/api/v1/exports?format=csv&${exportQ}`, download: "" }, "Export CSV"),
            h("a", { class: "btn small", href: `/api/v1/exports?format=json&${exportQ}`, download: "" }, "Export JSON"),
            h("button", { class: "btn small", disabled: page === 0, onclick: () => { page--; load(); } }, "Previous"),
            h("button", { class: "btn small", disabled: !r.meta.next_cursor, onclick: () => { page++; load(); } }, "Next"))))
        : emptyState("No runs match these filters", "Try removing a filter, widening the time range, or running the demo from the Overview."));
  }

  mount(ctx.root, pageHead("Runs", "Every agent or workflow execution, with its evidence completeness. Filters stay in the URL so views can be shared."), filters, out);
  await load();
  liveRefresh(ctx, load);
}
