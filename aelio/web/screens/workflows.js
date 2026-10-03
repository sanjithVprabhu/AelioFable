import { h, mount, table, link, badge, workflowHref, fmtTime, pageHead, emptyState, dialog, fieldErrors, toast } from "../dom.js";
import { liveRefresh } from "./common.js";

export async function render(ctx) {
  const { api } = ctx;
  const out = h("div");
  async function load() {
    const r = await api.get("/workflows", { signal: ctx.signal });
    if (!ctx.isCurrent()) return;
    mount(out, r.data.length ? h("div", { class: "card flush" }, table([
      { key: "id", label: "Workflow", render: (w) => h("div", null, link(workflowHref(w.workflow_id), w.definition.name || w.workflow_id), h("div", { class: "sub id" }, w.workflow_id)) },
      { key: "version", label: "Latest", render: (w) => `v${w.version}` },
      { key: "status", label: "Status", render: (w) => badge(w.status) },
      { key: "active", label: "Routing", render: (w) => (w.active ? badge("active", "green") : h("span", { class: "muted" }, "not active")) },
      { key: "family", label: "Family", render: (w) => (w.definition.family ? `${w.definition.family.id} v${w.definition.family.version}` : "—") },
      { key: "valid", label: "Validation", render: (w) => (w.validation ? badge(w.validation.valid ? "valid" : "invalid") : h("span", { class: "muted" }, "not validated")) },
      { key: "source", label: "Source", render: (w) => (w.source.variant_id ? "drafted from variant" : w.source.template ? "template" : w.source.derived_from ? `from ${w.source.derived_from}` : "authored") },
      { key: "created", label: "Created", render: (w) => fmtTime(w.created_ns) },
    ], r.data, { caption: "Workflows", rowKey: (w) => w.workflow_id }))
      : emptyState("No workflows", "Create one from the template or draft one from a variant on a family page."));
  }
  mount(ctx.root, pageHead("Workflows", "Explicit, versioned execution graphs. A workflow is validated, evaluated in sandbox experiments, and only then activated for a bounded scope — with automatic fallback to the agent.",
    [h("button", { class: "btn primary", onclick: () => create(ctx) }, "New from template")]), out);
  await load();
  liveRefresh(ctx, load, { auto: true, types: ["control.changed", "job.status"] });
}

async function create(ctx) {
  const { api } = ctx;
  const id = h("input", { class: "input", id: "wf-id", placeholder: "recommend_v2", pattern: "[a-z][a-z0-9_]{2,40}" });
  const err = h("div");
  await dialog("New workflow from template", h("div", { class: "stack" }, err,
    h("div", { class: "field" }, h("label", { for: "wf-id" }, "Workflow identifier"), id),
    h("p", { class: "meta" }, "Starts from the grounded catalog recommendation template: parallel catalog + preferences lookup, deterministic ranking, one model composition, validation, fallback to the agent.")), [
    { label: "Cancel" },
    { label: "Create draft", primary: true, onClick: async () => {
      try {
        const r = await api.post("/workflows", { template: true, id: id.value.trim() || null }, { idempotencyKey: api.newKey() });
        toast("Draft created"); ctx.navigate(workflowHref(r.data.workflow_id)); return true;
      } catch (e) { mount(err, fieldErrors(e)); return false; }
    } }]);
}
