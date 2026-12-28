// Safe summary: the API never sends retained arguments, results or rule text.
import { h, mount, pageHead, link, kv, table, emptyState, fmtTime } from "../dom.js";

function digest(value) { return h("span", { class: "id" }, value || "unknown"); }
function percent(value) { return value == null ? "unknown" : `${(value * 100).toFixed(1)}%`; }

export async function render(ctx) {
  const reviewId = ctx.params[0];
  const response = await ctx.api.get(`/flow-reviews/${reviewId}`, { signal: ctx.signal });
  if (!ctx.isCurrent()) return;
  const item = response.data;
  const content = !item.artifact_integrity
    ? emptyState("Review artifact unavailable", item.reason)
    : h("div", { class: "stack" },
      h("div", { class: "card" },
        h("h2", null, "Historical verdict"),
        kv([
          ["Ask", item.ask], ["Flow", `${item.flow_id} v${item.flow_version}`],
          ["Owner", item.owner], ["Recorded", fmtTime(item.created_ns)],
          ["Offline review at recording", item.review_passed_at_recording ? "passed" : "blocked"],
          ["Current evidence", "unknown"], ["Real shadow runs", "0"],
          ["Promotion", "unavailable"],
        ]), h("p", { class: "meta" }, item.reason)),
      h("div", { class: "card" }, h("h2", null, "Evidence identity"), kv([
        ["Artifact digest", digest(item.review_id)], ["Flow digest", digest(item.flow_digest)],
        ["Rule digest", digest(item.rule_digest)], ["Registry digest", digest(item.registry_digest)],
        ["Outcome evaluator", item.outcome_version],
        ["Training runs", item.training_run_ids.join(", ")],
        ["Held-out runs", item.held_out_run_ids.join(", ")],
        ["Source traces", item.source_trace_ids.join(", ")],
      ])),
      h("div", { class: "card" }, h("h2", null, "Static proof at recording"),
        kv([["Verified", item.static_proof.verified_at_recording ? "yes" : "no"],
            ["Paths checked", item.static_proof.paths_checked],
            ["Violations", item.static_proof.violations.length],
            ["Unproven", item.static_proof.unproven.length]])),
      h("div", { class: "card" }, h("h2", null, "Held-out replay at recording"),
        kv([["Result", item.replay.passed_at_recording ? "passed" : "blocked"],
            ["Executed", `${item.replay.executed} of ${item.replay.held_out}`],
            ["Outcome agreement", percent(item.replay.outcome_agreement)],
            ["Exact result agreement", percent(item.replay.result_agreement)]]),
        ...item.replay.blockers.map((reason) => h("p", { class: "meta" }, reason))),
      h("div", { class: "card flush" }, table([
        { key: "id", label: "Node" }, { key: "type", label: "Type" },
        { key: "tool", label: "Tool / exit", render: (node) => node.tool || node.route || "—" },
      ], item.graph.nodes, { caption: "Flow graph nodes", rowKey: (node) => node.id })),
      h("div", { class: "card" }, h("h2", null, "Remaining gates"),
        h("ul", null, item.remaining_gates.map((gate) => h("li", null, gate))),
        ...item.blockers_at_recording.map((reason) => h("p", { class: "meta" }, reason))));
  mount(ctx.root, pageHead("Flow review", "Read-only Flow IR v2 evidence; no traffic is routed from this screen", [],
    [link("/app/flow-reviews", "Flow reviews"), "Review"]), content);
}
