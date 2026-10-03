import { h, mount, table, link, badge, experimentHref, fmtTime, pageHead, emptyState, dialog, fieldErrors, toast, progressBar, select } from "../dom.js";
import { liveRefresh } from "./common.js";

export async function render(ctx) {
  const { api } = ctx;
  const out = h("div");
  async function load() {
    const r = await api.get("/experiments", { signal: ctx.signal });
    if (!ctx.isCurrent()) return;
    mount(out, r.data.length ? h("div", { class: "card flush" }, table([
      { key: "name", label: "Experiment", render: (e) => h("div", null, link(experimentHref(e.experiment_id), e.name), h("div", { class: "sub id" }, e.experiment_id)) },
      { key: "arms", label: "Baseline → candidate", render: (e) => h("span", null, h("code", null, e.baseline), " → ", h("code", null, e.candidate)) },
      { key: "split", label: "Split", render: (e) => badge(e.split, e.split === "holdout" ? "blue" : "neutral") },
      { key: "status", label: "Status", render: (e) => h("div", null, badge(e.status), e.job && ["pending", "running"].includes(e.job.status) ? progressBar(e.job.progress.done, e.job.progress.total) : null) },
      { key: "gate", label: "Quality gate", render: (e) => (e.report ? badge(e.report.quality_gate.passed ? "passed" : "not passed", e.report.quality_gate.passed ? "green" : "red") : h("span", { class: "muted" }, "—")) },
      { key: "evidence", label: "Evidence", render: () => badge("fixture") },
      { key: "created_ns", label: "Created", render: (e) => fmtTime(e.created_ns) },
    ], r.data, { caption: "Experiments", rowKey: (e) => e.experiment_id }))
      : emptyState("No experiments yet", "An experiment runs a baseline and a candidate on the same scenarios in isolated sandboxes, then applies a quality gate."));
  }
  mount(ctx.root, pageHead("Experiments", "Paired sandbox comparisons on versioned scenario sets. Development scenarios are for iteration; holdout scenarios qualify activation.",
    [h("button", { class: "btn primary", onclick: () => newExperiment(ctx) }, "New experiment")]), out);
  await load();
  liveRefresh(ctx, load, { auto: true, types: ["job.progress", "job.status"] });
}

export async function newExperiment(ctx, preset = {}) {
  const { api } = ctx;
  const [wfs, cat] = await Promise.all([api.get("/workflows"), api.get("/playground/catalog")]);
  const arms = [...cat.data.strategies.map((s) => [`agent:${s}`, `Agent · ${s}`])];
  for (const w of wfs.data) for (const v of w.versions) arms.push([`workflow:${w.workflow_id}@${v}`, `Workflow · ${w.workflow_id} v${v}`]);
  let base = preset.baseline || "agent:sequential", cand = preset.candidate || (arms.find((a) => a[0].startsWith("workflow:")) || arms[1])[0], split = preset.split || "holdout";
  const name = h("input", { class: "input", id: "ex-name", placeholder: "Optional name" });
  const err = h("div");
  const f = (label, el, id) => h("div", { class: "field" }, h("label", { for: id }, label), el);
  await dialog("New experiment", h("div", { class: "stack" }, err,
    f("Baseline", select(arms, base, (v) => (base = v), { id: "ex-base" }), "ex-base"),
    f("Candidate", select(arms, cand, (v) => (cand = v), { id: "ex-cand" }), "ex-cand"),
    f("Scenario split", select([["holdout", "Holdout (qualifies activation)"], ["development", "Development (iteration only)"]], split, (v) => (split = v), { id: "ex-split" }), "ex-split"),
    f("Name", name, "ex-name"),
    h("p", { class: "meta" }, "Provider: deterministic fixture model (no spend). Workflow candidates must be validated first. Each case runs in an isolated copy of the fixture world.")), [
    { label: "Cancel" },
    { label: "Start experiment", primary: true, onClick: async () => {
      try {
        const r = await api.post("/experiments", { baseline: base, candidate: cand, split, name: name.value || null }, { idempotencyKey: api.newKey() });
        toast("Experiment started"); ctx.navigate(experimentHref(r.data.experiment.experiment_id)); return true;
      } catch (e) { mount(err, fieldErrors(e)); return false; }
    } }]);
}
