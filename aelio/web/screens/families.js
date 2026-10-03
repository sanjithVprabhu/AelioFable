import { h, mount, table, link, metricCell, familyHref, fmtAgo, pageHead, dialog, fieldErrors, toast, emptyState } from "../dom.js";
import { liveRefresh, scopeQuery } from "./common.js";

export async function render(ctx) {
  const { api } = ctx;
  const q = ctx.query.get("q") || "";
  const search = h("input", { class: "input", type: "search", placeholder: "Search families", value: q, "aria-label": "Search families" });
  const body = h("div");
  let timer;
  search.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { ctx.setQuery({ q: search.value }); load(); }, 250); });

  async function load() {
    const r = await api.get("/families", { query: scopeQuery(ctx, { q: search.value }), signal: ctx.signal });
    if (!ctx.isCurrent()) return;
    mount(body, r.data.length ? table([
      { key: "name", label: "Family", render: (x) => h("div", null, link(familyHref(x.family_id), x.name), h("div", { class: "sub" }, x.objective)) },
      { key: "version", label: "Version", render: (x) => (x.version ? `v${x.version}` : "—") },
      { key: "tasks", label: "Tasks", num: true }, { key: "runs", label: "Runs", num: true },
      { key: "variants", label: "Variants", num: true },
      { key: "pass", label: "Pass rate", num: true, render: (x) => metricCell(x.pass_rate) },
      { key: "cov", label: "Evaluated", num: true, render: (x) => metricCell(x.evaluation_coverage) },
      { key: "last", label: "Last activity", render: (x) => fmtAgo(x.last_activity_ns) },
    ], r.data, { caption: "Task families", rowKey: (x) => x.family_id })
      : emptyState(search.value ? "No family matches that search" : "No families yet", "Families group tasks with the same objective so their strategies can be compared."));
  }

  mount(ctx.root,
    pageHead("Families", "A family is a versioned definition of one kind of task — its objective, completion criteria and starting conditions. Strategies are compared only within a family.",
      [h("button", { class: "btn primary", onclick: () => createFamily(api, ctx) }, "New family")]),
    h("div", { class: "filters" }, search), h("div", { class: "card flush" }, body));
  await load();
  liveRefresh(ctx, load);
}

export async function createFamily(api, ctx) {
  const f = {
    id: h("input", { class: "input", id: "nf-id", required: true, pattern: "[a-z][a-z0-9_]{2,40}", placeholder: "order_cancellation" }),
    name: h("input", { class: "input", id: "nf-name", required: true }),
    objective: h("textarea", { id: "nf-obj", style: { minHeight: "70px", fontFamily: "inherit" } }),
    criteria: h("textarea", { id: "nf-crit", style: { minHeight: "70px", fontFamily: "inherit" }, placeholder: "One criterion per line" }),
    keywords: h("input", { class: "input", id: "nf-kw", placeholder: "cancel, cancellation" }),
  };
  const err = h("div");
  const field = (label, el, hint) => h("div", { class: "field" }, h("label", { for: el.id }, label), el, hint ? h("span", { class: "meta" }, hint) : null);
  await dialog("New family", h("div", { class: "stack" }, err,
    field("Identifier", f.id, "Lowercase letters, digits and underscores; cannot change later."),
    field("Name", f.name), field("Objective", f.objective), field("Completion criteria", f.criteria),
    field("Rule keywords (optional)", f.keywords, "Deterministic keyword rule used when a task has no application label.")), [
    { label: "Cancel", value: null },
    { label: "Create family", primary: true, onClick: async () => {
      try {
        const kw = f.keywords.value.split(",").map((s) => s.trim()).filter(Boolean);
        const r = await api.post("/families", {
          family_id: f.id.value.trim(), name: f.name.value.trim(), objective: f.objective.value.trim(),
          completion_criteria: f.criteria.value.split("\n").map((s) => s.trim()).filter(Boolean),
          rules: kw.length ? { keywords: kw } : {},
        }, { idempotencyKey: api.newKey() });
        toast(`Family ${r.data.name} created`);
        ctx.navigate(familyHref(r.data.family_id));
        return true;
      } catch (e) { mount(err, fieldErrors(e)); err.firstChild && err.firstChild.focus(); return false; }
    } },
  ]);
}
