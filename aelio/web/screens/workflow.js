import { h, mount, table, link, badge, kv, tabs, codeBlock, experimentHref, fmtTime, pageHead, toast, fieldErrors, select, enc, dialog, emptyState } from "../dom.js";
import { graphView } from "../graph.js";
import { newExperiment } from "./experiments.js";
import { liveRefresh } from "./common.js";
import { editor } from "./wfeditor.js";

const TARGETS = ["next", "on_error", "on_pass", "on_fail", "on_true", "on_false", "on_unknown", "resume", "join"];

export function fromWorkflow(defn, errors = []) {
  const errNodes = new Set(errors.map((e) => e.node));
  const ids = Object.keys(defn.nodes || {});
  const nodes = ids.map((id, i) => {
    const n = defn.nodes[id];
    const kind = n.type === "model" ? "model" : n.type === "tool" ? "tool" : n.type;
    const sub = n.type === "tool" ? n.tool : n.type === "model" ? (n.prompt_version || "model") : n.type;
    return { id, index: i, kind, raw: { id, ...n }, label: id, sub: id === defn.start ? `${sub} · start` : sub, error: errNodes.has(id), blocked: false, search: `${id} ${n.type} ${n.tool || ""}`.toLowerCase() };
  });
  const edges = [];
  for (const id of ids) {
    const n = defn.nodes[id];
    for (const f of TARGETS) if (n[f] && defn.nodes[n[f]]) edges.push({ id: `${id}-${f}`, src: id, dst: n[f], type: "control", provenance: "declared", reason: f, errPath: f === "on_error" || f === "on_fail" });
    for (const b of n.branches || []) edges.push({ id: `${id}-b-${b}`, src: id, dst: b, type: "control", provenance: "declared", reason: "branch" });
    if (n.type === "parallel" && n.join) for (const b of n.branches || []) edges.push({ id: `${b}-join`, src: b, dst: n.join, type: "control", provenance: "declared", reason: "join" });
  }
  const groups = ids.filter((id) => defn.nodes[id].type === "parallel").map((id) => ({ batch_id: id, members: defn.nodes[id].branches || [], overlap: "parallel" }));
  return { nodes, edges, groups };
}

export async function render(ctx) {
  const { api } = ctx;
  const wid = ctx.params[0];
  const ver = ctx.query.get("version");
  const tab = ctx.query.get("tab") || "definition";
  const r = await api.get(`/workflows/${enc(wid)}`, { query: { version: ver }, signal: ctx.signal });
  if (!ctx.isCurrent()) return;
  const w = r.data, defn = w.definition;
  ctx.setTitle(defn.name || wid);
  const latest = w.versions[0].version;
  const activeAct = (w.activations || []).find((a) => a.status === "active" || a.status === "paused");
  const body = h("div");
  const verSel = select(w.versions.map((v) => [v.version, `v${v.version} · ${v.status}${v.valid === false ? " · invalid" : ""}`]), w.version,
    (v) => ctx.navigate(`/app/workflows/${enc(wid)}?version=${v}&tab=${tab}`, { replace: true }), { "aria-label": "Workflow version" });
  const go = (t) => ctx.navigate(`/app/workflows/${enc(wid)}?version=${w.version}&tab=${t}`, { replace: true });
  mount(ctx.root,
    pageHead(defn.name || wid, `Family ${defn.family ? defn.family.id + " v" + defn.family.version : "—"} · tool schema ${(defn.compatibility || {}).tool_schema_version || "—"}`, [verSel],
      [link("/app/workflows", "Workflows"), h("span", null, wid)]),
    h("div", { class: "row meta", style: { marginBottom: "12px" } }, badge(w.status), w.validation ? badge(w.validation.valid ? "valid" : "invalid") : badge("not validated", "neutral"),
      activeAct ? badge(`${activeAct.status} · ${activeAct.percentage}%`, activeAct.status === "active" ? "green" : "amber") : null,
      h("span", { class: "id" }, `hash ${w.content_hash}`), w.source.variant_id ? h("span", null, "drafted from variant ", link(`/app/variants/${enc(w.source.variant_id)}`, w.source.variant_id.slice(0, 14))) : null,
      w.version !== latest ? badge(`older version (latest v${latest})`, "amber") : null),
    tabs([{ id: "definition", label: "Definition" }, { id: "edit", label: "Edit" }, { id: "evaluate", label: `Evaluation (${(w.evaluations || []).length})` }, { id: "activation", label: "Activation" }, { id: "audit", label: "History" }], tab, go),
    body);
  const views = { definition, edit, evaluate, activation, audit };
  await views[tab]();

  async function definition() {
    const errs = (w.validation && w.validation.errors) || [];
    const side = h("div", { class: "card drawer" }, h("p", { class: "muted" }, "Select a node to see its configuration."));
    const gv = graphView(fromWorkflow(defn, errs), { title: "Workflow graph", onSelectNode: (n) => mount(side, h("h3", null, n.id), badge(n.type),
      errs.filter((e) => e.node === n.id).map((e) => h("div", { class: "err-summary", style: { marginTop: "8px" } }, `${e.field}: ${e.message}`)), codeBlock(n)) });
    const validate = h("button", { class: "btn primary", onclick: async () => {
      validate.disabled = true;
      try {
        const v = (await api.post(`/workflows/${enc(wid)}/validate?version=${w.version}`, {})).data;
        toast(v.valid ? "Workflow is valid" : `${v.errors.length} validation errors`, v.valid ? "" : "error");
        ctx.navigate(location.pathname + location.search, { replace: true });
      } catch (e) { toast(e.message, "error"); validate.disabled = false; }
    } }, "Validate");
    mount(body,
      h("div", { class: "row", style: { marginBottom: "12px" } }, validate, h("span", { class: "meta" }, "Validation checks references, cycles, exits, tool compatibility and parallel writers.")),
      errs.length ? h("div", { class: "err-summary", role: "alert", style: { marginBottom: "12px" } }, h("strong", null, `${errs.length} problems`),
        h("ul", null, errs.map((e) => h("li", null, h("strong", null, e.node || "workflow"), ` · ${e.field}: ${e.message}`)))) : null,
      defn.unresolved && defn.unresolved.length ? h("div", { class: "notice", style: { marginBottom: "12px" } }, h("strong", null, "Unresolved requirements from the variant draft: "),
        h("ul", null, defn.unresolved.map((u) => h("li", null, typeof u === "string" ? u : `${u.node || ""} ${u.field || ""}: ${u.message || JSON.stringify(u)}`)))) : null,
      h("div", { class: "split" }, gv.el, side),
      h("div", { class: "grid cols-3 section" },
        h("section", { class: "card" }, h("h3", null, "Eligibility at task entry"), eligibility(defn.eligibility)),
        h("section", { class: "card" }, h("h3", null, "Limits"), kv(Object.entries(defn.limits || {}).map(([k, v]) => [k.replace(/_/g, " "), String(v)]))),
        h("section", { class: "card" }, h("h3", null, "Contract"), kv([["Input", defn.input_schema], ["Output", defn.output_schema], ["Start node", defn.start], ["Nodes", String(Object.keys(defn.nodes || {}).length)]]))));
  }

  function eligibility(e) {
    if (!e) return h("p", { class: "muted" }, "Always eligible");
    const conds = e.all || e.any || [];
    return h("div", null, h("p", { class: "meta" }, e.all ? "All of:" : "Any of:"), h("ul", null, conds.map((c) => h("li", null, h("code", null, `${c.fact} ${c.op} ${JSON.stringify(c.value)}`)))),
      h("p", { class: "meta" }, "Unknown facts make the task ineligible; it then runs on the agent."));
  }

  async function edit() {
    await editor(ctx, w, body, wid);
  }

  async function evaluate() {
    const exps = w.evaluations || [];
    const valid = w.validation && w.validation.valid;
    mount(body,
      h("div", { class: "row", style: { marginBottom: "12px" } },
        h("button", { class: "btn primary", disabled: !valid, onclick: () => newExperiment(ctx, { candidate: `workflow:${wid}@${w.version}`, split: "holdout" }) }, "Run sandbox evaluation"),
        valid ? h("span", { class: "meta" }, "Paired against the agent on isolated copies of the fixture world.") : h("span", { class: "meta" }, "Validate this version first.")),
      exps.length ? h("div", { class: "card flush" }, table([
        { key: "name", label: "Experiment", render: (e) => link(experimentHref(e.experiment_id), e.name) },
        { key: "split", label: "Split", render: (e) => badge(e.split, e.split === "holdout" ? "blue" : "neutral") },
        { key: "baseline", label: "Baseline", render: (e) => h("code", null, e.baseline) },
        { key: "status", label: "Status", render: (e) => badge(e.status) },
        { key: "gate", label: "Quality gate", render: (e) => (e.report ? badge(e.report.quality_gate.passed ? "passed" : "not passed", e.report.quality_gate.passed ? "green" : "red") : "—") },
        { key: "created_ns", label: "Created", render: (e) => fmtTime(e.created_ns) },
      ], exps, { caption: "Evaluations of this version" })) : emptyState("No evaluations for this version"));
  }

  async function activation() {
    const review = (await api.get(`/workflows/${enc(wid)}/activation-review`, { query: { version: w.version } })).data;
    const pct = h("input", { class: "input", type: "number", min: "0", max: "100", value: "100", id: "act-pct", style: { width: "90px" } });
    let mode = "controlled";
    const err = h("div");
    const acts = w.activations || [];
    const activate = h("button", { class: "btn primary", disabled: !review.can_activate, onclick: async () => {
      const ok = await dialog("Activate workflow", h("div", { class: "stack" },
        h("p", null, `Route ${pct.value}% of new eligible tasks in scope to ${wid} v${w.version}.`),
        kv([["Scope", `${review.scope_allowed.families.join(", ")} · ${review.scope_allowed.agents.join(", ")} · fixture traffic only`], ["Fallback", review.fallback], ["Evidence", review.evidence.map((x) => x.experiment_id).join(", ")]]),
        h("p", { class: "meta" }, "Tasks already in progress keep their current route. You can pause or roll back at any time.")),
        [{ label: "Cancel", value: false }, { label: "Activate", primary: true, value: true }]);
      if (!ok) return;
      try {
        await api.post(`/workflows/${enc(wid)}/activate`, { version: w.version, percentage: Number(pct.value), mode }, { idempotencyKey: api.newKey() });
        toast("Workflow activated"); ctx.navigate(location.pathname + location.search, { replace: true });
      } catch (e) { mount(err, fieldErrors(e)); }
    } }, "Activate");
    const pause = activeAct && activeAct.status === "active" ? h("button", { class: "btn", onclick: async () => {
      try { await api.post(`/workflows/${enc(wid)}/pause`, {}); toast("Paused: new tasks use the agent"); ctx.navigate(location.pathname + location.search, { replace: true }); } catch (e) { mount(err, fieldErrors(e)); }
    } }, "Pause") : null;
    const rollback = activeAct ? h("button", { class: "btn danger", onclick: async () => {
      const ok = await dialog("Roll back activation", h("p", null, "New tasks return to the previous activation or the baseline agent immediately. Tasks already pinned to this workflow finish on it."),
        [{ label: "Cancel", value: false }, { label: "Roll back", danger: true, value: true }]);
      if (!ok) return;
      try {
        const res = (await api.post(`/workflows/${enc(wid)}/rollback`, {}, { idempotencyKey: api.newKey() })).data;
        toast(`Rolled back: new tasks route to the ${res.new_tasks_route}`); ctx.navigate(location.pathname + location.search, { replace: true });
      } catch (e) { mount(err, fieldErrors(e)); }
    } }, "Roll back") : null;
    mount(body, err,
      h("div", { class: "grid cols-2" },
        h("section", { class: "card" }, h("h3", null, "Activation review"),
          review.can_activate ? h("div", { class: "notice info" }, "All requirements met for the demo scope.") : h("div", { class: "err-summary" }, h("strong", null, "Cannot activate yet"), h("ul", null, review.problems.map((p) => h("li", null, p)))),
          kv([["Version", `v${review.version}`], ["Content hash", review.content_hash], ["Scope allowed", `${review.scope_allowed.families.join(", ")} · ${review.scope_allowed.agents.join(", ")}`], ["Fallback", review.fallback],
            ["Qualifying evidence", review.evidence.length ? review.evidence.map((x) => link(experimentHref(x.experiment_id), `${x.experiment_id} (${x.split})`)) : "none"]]),
          h("p", { class: "meta" }, review.note),
          h("div", { class: "row section" }, h("label", { for: "act-pct" }, "Traffic %"), pct,
            select([["controlled", "Controlled"], ["shadow", "Shadow (record only)"]], mode, (v) => (mode = v), { "aria-label": "Activation mode" }), activate)),
        h("section", { class: "card" }, h("h3", null, "Current routing"),
          activeAct ? h("div", null, kv([["Activation", activeAct.activation_id], ["Status", badge(activeAct.status)], ["Traffic", `${activeAct.percentage}%`], ["Since", fmtTime(activeAct.created_ns)]]),
            activeAct.counts ? kv(Object.entries(activeAct.counts).map(([k, v]) => [k.replace(/_/g, " "), String(v)])) : null,
            h("div", { class: "row section" }, pause, rollback))
            : h("p", { class: "muted" }, "This version is not routing traffic."))),
      acts.length ? h("section", { class: "card flush section" }, h("div", { style: { padding: "16px 16px 0" } }, h("h3", null, "Activation history for this version")),
        table([{ key: "activation_id", label: "Activation", render: (a) => h("span", { class: "id" }, a.activation_id) }, { key: "status", label: "Status", render: (a) => badge(a.status) },
          { key: "percentage", label: "Traffic", num: true, render: (a) => `${a.percentage}%` }, { key: "experiment_id", label: "Evidence", render: (a) => (a.experiment_id ? link(experimentHref(a.experiment_id), a.experiment_id) : "—") },
          { key: "counts", label: "Routed / fallback", render: (a) => (a.counts ? `${a.counts.routed_tasks} / ${a.counts.fallback}` : "—") },
          { key: "created_ns", label: "Created", render: (a) => fmtTime(a.created_ns) }], acts, { caption: "Activations" })) : null);
  }

  async function audit() {
    mount(body, h("div", { class: "card flush" }, table([
      { key: "created_ns", label: "When", render: (a) => fmtTime(a.created_ns) },
      { key: "action", label: "Action" }, { key: "entity_id", label: "Entity", render: (a) => h("span", { class: "id" }, a.entity_id) },
      { key: "actor", label: "Actor" }, { key: "after_ref", label: "Detail", render: (a) => h("code", null, (a.after_ref || a.detail || "").slice(0, 160)) },
    ], w.audit || [], { caption: "Workflow history", empty: "No recorded changes" })));
  }
  liveRefresh(ctx, () => ctx.navigate(location.pathname + location.search, { replace: true }), { types: ["control.changed", "job.status"] });
}
