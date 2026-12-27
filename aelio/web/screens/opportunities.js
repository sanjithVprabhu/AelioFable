// Advisory analysis only. The server never exports captured request bodies.
import { h, mount, table, pageHead, emptyState } from "../dom.js";
import { scopeQuery } from "./common.js";

const LIMIT = 50;

function money(value) {
  return value == null ? "unknown" : `$${Number(value).toFixed(2)}`;
}

function rowsFor(asks) {
  const rows = [];
  for (const ask of asks.slice(0, LIMIT)) {
    for (const path of ask.paths.slice(0, 3)) rows.push({
      ask: ask.ask_id, basis: ask.basis, label: ask.operator_label,
      runs: path.observed_runs, path: path.path.join(" → ") || "(no tool calls)",
      status: path.status, blockers: path.blockers.join("; "),
      spend: path.gross_model_spend_upper_bound_usd,
    });
  }
  return rows;
}

export async function render(ctx) {
  const body = h("div", { class: "stack" });
  async function load() {
    const result = await ctx.api.get("/opportunities", {
      query: scopeQuery(ctx), signal: ctx.signal,
    });
    if (!ctx.isCurrent()) return;
    const { available, selection, report, reason } = result.data;
    const scope = h("p", { class: "meta" },
      `${selection.selected_recent_runs} of ${selection.eligible_runs_in_scope} finalized runs selected`,
      selection.truncated ? " · recent window, not all history" : " · all runs in scope",
      selection.event_rows == null ? "" : ` · ${selection.event_rows} canonical events`);
    if (!available) {
      mount(body, scope, emptyState("Analysis window is too large", reason));
      return;
    }
    const asks = report.asks || [];
    const rows = rowsFor(asks);
    const count = h("p", { class: "sub" },
      `${asks.length} request groups in this window. A0 means the request is unavailable or ambiguous. `,
      "Exact captured repeats are identity evidence, not semantic intent.");
    const grid = rows.length ? table([
      { key: "ask", label: "Ask", render: (x) => h("div", null,
        h("strong", null, x.ask), x.label ? h("div", { class: "meta" }, x.label) : null,
        h("div", { class: "meta" }, x.basis)) },
      { key: "path", label: "Observed path" },
      { key: "runs", label: "Runs", num: true },
      { key: "spend", label: "Gross model spend ceiling", num: true,
        render: (x) => money(x.spend) },
      { key: "status", label: "Evidence", render: (x) => h("div", null,
        h("strong", null, x.status),
        h("div", { class: "meta" }, x.blockers || "Review evidence only")) },
    ], rows, { caption: "Observed request paths; none are approved flows",
              rowKey: (x) => `${x.ask}:${x.path}` })
      : emptyState("No request paths yet", "Record runs to see advisory path evidence.");
    mount(body, scope, count,
      h("div", { class: "card" },
        h("p", null, "No path here is verified or approved for execution. The gross spend " +
          "figure is historical model spend before retained model steps, tools and routing costs."),
        h("p", { class: "meta" }, selection.note)),
      h("div", { class: "card flush" }, grid),
      asks.length > LIMIT ? h("p", { class: "meta" },
        `Showing the first ${LIMIT} request groups. Run the CLI analysis for a larger report.`) : null);
  }
  mount(ctx.root,
    pageHead("Opportunities", "Which requests recur, which paths serve them, and what evidence is missing?", [
      h("button", { class: "btn", type: "button", onclick: load }, "Refresh"),
    ]), body);
  await load();
}
