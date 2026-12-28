// Historical offline Flow IR evidence only. This screen has no promotion action.
import { h, mount, table, link, pageHead, emptyState, fmtTime } from "../dom.js";

export async function render(ctx) {
  const body = h("div", { class: "stack" });
  async function load() {
    const response = await ctx.api.get("/flow-reviews", { signal: ctx.signal });
    if (!ctx.isCurrent()) return;
    const { items, total, truncated } = response.data;
    const rows = items.length ? table([
      { key: "flow_id", label: "Flow", render: (item) => item.artifact_integrity
        ? link(`/app/flow-reviews/${item.review_id}`, `${item.flow_id} v${item.flow_version}`)
        : "Unavailable artifact" },
      { key: "ask", label: "Ask" },
      { key: "review_passed_at_recording", label: "Offline verdict", render: (item) =>
        !item.artifact_integrity ? "unknown" : item.review_passed_at_recording ? "passed then" : "blocked then" },
      { key: "held_out_count", label: "Held-out", num: true },
      { key: "created_ns", label: "Recorded", render: (item) => fmtTime(item.created_ns) },
    ], items, { caption: "Historical offline Flow IR reviews", rowKey: (item) => item.review_id })
      : emptyState("No Flow IR reviews yet", "Record an offline read-only review from committed runs to inspect it here.");
    mount(body,
      h("div", { class: "card" },
        h("p", null, "These are historical, local fixture reviews. Current evidence is unknown in the console. " +
          "No review here approves a flow for traffic."),
        h("p", { class: "meta" }, "Live promotion still requires authenticated held-out evidence, " +
          "at least 200 real shadow runs with at least 99% agreement, runtime gate enforcement and canary controls.")),
      h("p", { class: "meta" }, `${items.length} of ${total} reviews shown`,
        truncated ? " · newest reviews only" : ""),
      h("div", { class: "card flush" }, rows));
  }
  mount(ctx.root, pageHead("Flow reviews", "Offline read-only candidate and replay evidence", [
    h("button", { class: "btn", type: "button", onclick: load }, "Refresh"),
  ]), body);
  await load();
}
