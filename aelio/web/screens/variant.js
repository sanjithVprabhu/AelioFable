import { h, mount, table, link, metricCard, metricCell, badge, evalBadge, kv, runHref, taskHref, familyHref, variantHref, workflowHref, shortId, fmtTime, pageHead, toast, fieldErrors, enc } from "../dom.js";
import { graphView, fromRunGraph } from "../graph.js";
import { scopeQuery } from "./common.js";

export async function render(ctx) {
  const { api } = ctx;
  const vid = ctx.params[0];
  const fam = ctx.query.get("family");
  const q = scopeQuery(ctx);
  if (fam) q.family = fam;
  if (ctx.query.get("condition")) q.condition = ctx.query.get("condition");
  const r = await api.get(`/variants/${enc(vid)}`, { query: q, signal: ctx.signal });
  if (!ctx.isCurrent()) return;
  const d = r.data, m = d.metrics || {};
  if (d.superseded) return renderSplit(ctx, d, fam);
  const famId = fam || Object.keys(d.families || {})[0];
  ctx.setTitle(`Variant ${m.label || shortId(vid)}`);
  const err = h("div");
  const draftBtn = d.kind === "execution" && famId === "product_recommendation" ? h("button", { class: "btn", onclick: async () => {
    try {
      const w = await api.post("/workflows", { variant_id: vid }, { idempotencyKey: api.newKey() });
      toast("Workflow draft created from this variant"); ctx.navigate(workflowHref(w.data.workflow_id) + `?version=${w.data.version}`);
    } catch (e) { mount(err, fieldErrors(e)); }
  } }, "Draft workflow from variant") : null;
  const side = h("div", { class: "card drawer" }, h("p", { class: "muted" }, "Select an operation in the graph to inspect it."));
  const topo = d.topology && d.topology.nodes ? graphView(fromRunGraph(d.topology), {
    title: "Representative run graph",
    onSelectNode: (n) => mount(side, h("h3", null, n.label || n.name), kv([["Kind", n.kind], ["Status", n.status], ["Attempt", n.attempt], ["Duration", n.duration_ms != null ? `${n.duration_ms.toFixed(1)} ms` : "—"], ["Batch", n.tool_batch_id ? shortId(n.tool_batch_id) : "—"]]),
      h("p", { class: "meta" }, "From the representative run. ", link(runHref(d.representative_run), "Open that run"))),
  }).el : h("div", { class: "state" }, "No representative run available.");

  mount(ctx.root,
    pageHead(m.label ? `Variant ${m.label}` : "Variant", d.preview,
      [draftBtn, famId ? h("a", { class: "btn", href: `/app/runs?family=${enc(famId)}&${d.kind === "execution" ? "variant" : "tool_variant"}=${enc(vid)}`, "data-link": "" }, "All member runs") : null].filter(Boolean),
      [link("/app/families", "Families"), famId ? link(familyHref(famId), famId) : null, h("span", null, m.label || shortId(vid))].filter(Boolean)),
    err,
    h("div", { class: "row meta", style: { marginBottom: "12px" } }, badge(d.kind === "execution" ? "execution strategy" : "tool strategy", "neutral"), badge(d.evidence_class),
      h("span", { class: "id" }, vid), h("span", null, `fingerprint ${d.fingerprint_version}`), h("span", null, `first seen ${fmtTime(d.first_seen_ns)}`)),
    (r.meta.warnings || []).map((w) => h("div", { class: "notice" }, w)),
    h("div", { class: "grid cols-4" },
      metricCard("Member runs", { value: d.member_total, unit: "count" }, `${m.associated_tasks ?? "—"} associated tasks`),
      metricCard("Associated pass", m.associated_pass, m.associated_pass && m.associated_pass.reason ? m.associated_pass.reason : `${m.passed ?? 0} pass · ${m.failed ?? 0} fail`),
      metricCard("Median model calls", { value: m.median_model_calls, unit: "count" }, `median tool attempts ${m.median_tool_attempts ?? "—"}`),
      metricCard("Latency p95", m.latency ? m.latency.p95 : null)),
    h("div", { class: "split section" },
      h("div", { class: "stack" }, topo, h("p", { class: "meta" }, d.topology_note || "")),
      side),
    h("div", { class: "grid cols-2 section" },
      h("section", { class: "card" }, h("h2", null, "Canonical structure"),
        h("p", { class: "meta" }, "This is exactly what the fingerprint hashes. Runs with the same structure share this variant regardless of operation IDs or timing."),
        h("h3", null, "Nodes"), h("div", { class: "pill-list" }, (d.structure.nodes || []).map((n) => h("code", { class: "badge" }, n))),
        h("h3", { style: { marginTop: "12px" } }, "Typed edges"), h("ul", { class: "mono" }, (d.structure.edges || []).map((e) => h("li", null, e)))),
      h("section", { class: "card" }, h("h2", null, "Context"),
        kv([["Tool strategy group", d.strategy_group ? h("span", null, link(variantHref(d.strategy_group.tool_variant, famId), shortId(d.strategy_group.tool_variant, 12)), ` · ${d.strategy_group.execution_variants.length} execution variants`) : "—"],
          ["Deployments", Object.entries(d.deployments || {}).map(([k, v]) => `${k} (${v})`).join(", ")],
          ["Families", Object.entries(d.families || {}).map(([k, v]) => `${k} (${v})`).join(", ")],
          ["Representative run", d.representative_run ? link(runHref(d.representative_run), shortId(d.representative_run), { class: "id" }) : "—"],
          ["Slowest run", d.outlier_run ? link(runHref(d.outlier_run), shortId(d.outlier_run), { class: "id" }) : "—"],
          ["Tokens (median)", metricCell(m.tokens)], ["Cost (sum)", metricCell(m.cost)], ["Fallback rate", metricCell(m.fallback_rate)]]))),
    h("section", { class: "card flush section" }, h("div", { style: { padding: "16px 16px 0" } }, h("h2", null, `Member runs (${d.member_total})`)),
      table([
        { key: "run", label: "Run", render: (x) => link(runHref(x.run_id), shortId(x.run_id), { class: "id" }) },
        { key: "task", label: "Task", render: (x) => link(taskHref(x.task_id), shortId(x.task_id), { class: "id" }) },
        { key: "status", label: "Status", render: (x) => badge(x.status) },
        { key: "evaluation", label: "Outcome", render: (x) => evalBadge(x.evaluation) },
        { key: "model_calls", label: "Model calls", num: true }, { key: "tool_attempts", label: "Tool attempts", num: true },
        { key: "tokens", label: "Tokens", num: true, render: (x) => metricCell(x.tokens) },
        { key: "latency", label: "Latency", num: true, render: (x) => metricCell(x.latency, { noFixture: true }) },
        { key: "start_ns", label: "Started", render: (x) => fmtTime(x.start_ns) },
      ], d.members, { caption: "Member runs", rowKey: (x) => x.run_id })));
}

function renderSplit(ctx, d, fam) {
  ctx.setTitle(`Superseded variant ${shortId(d.variant_id)}`);
  mount(ctx.root,
    pageHead("Superseded variant", d.preview || "", [],
      [link("/app/families", "Families"), h("span", null, shortId(d.variant_id))]),
    h("div", { class: "notice", "data-testid": "variant-split" }, d.explanation),
    h("div", { class: "row meta", style: { marginBottom: "12px" } }, badge(d.split ? "split" : "renamed", "warn"),
      h("span", { class: "id" }, d.variant_id), d.fingerprint_version ? h("span", null, `old fingerprint ${d.fingerprint_version}`) : null,
      h("span", null, `identity generation ${d.generation}`)),
    h("section", { class: "card flush section" }, h("div", { style: { padding: "16px 16px 0" } }, h("h2", null, `Current variants (${d.candidates.length})`)),
      table([
        { key: "variant_id", label: "Variant", render: (x) => link(variantHref(x.variant_id, fam), shortId(x.variant_id, 14), { class: "id" }) },
        { key: "preview", label: "Path", render: (x) => x.preview || "—" },
        { key: "runs", label: "Member runs", num: true },
        { key: "identity_status", label: "Identity", render: (x) => badge(x.identity_status || "unknown") },
        { key: "sample_run", label: "Example run", render: (x) => x.sample_run ? link(runHref(x.sample_run), shortId(x.sample_run), { class: "id" }) : "—" },
      ], d.candidates, { caption: "Current variants", rowKey: (x) => x.variant_id })));
}
