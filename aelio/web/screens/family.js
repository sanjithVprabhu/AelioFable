import { compareHref, h, mount, table, link, metricCell, badge, tabs, kv, variantHref, taskHref, runHref, fmtAgo, fmtTime, shortId, pageHead, dialog, fieldErrors, toast, emptyState, select, enc } from "../dom.js";
import { graphView, fromMap } from "../graph.js";
import { liveRefresh, scopeQuery } from "./common.js";

const CONDITIONS = [["", "All starting conditions"], ["budget_known=true", "Budget known"], ["budget_known=false", "Budget unknown"],
  ["preferences_available=true", "Preferences available"], ["preferences_available=false", "No stored preferences"],
  ["category_known=false", "Category unknown"], ["locale=en-US", "Locale en-US"],
  ["budget_known=true,locale=en-US", "Budget known and locale en-US"]];

export async function render(ctx) {
  const { api } = ctx;
  const fid = ctx.params[0];
  const tab = ctx.query.get("tab") || "variants";
  const fam = (await api.get(`/families/${enc(fid)}`, { signal: ctx.signal })).data;
  if (!ctx.isCurrent()) return;
  ctx.setTitle(fam.name);
  const body = h("div");
  const head = pageHead(fam.name, fam.objective,
    [h("a", { class: "btn", href: `/app/runs?family=${enc(fid)}`, "data-link": "" }, "Runs in family")],
    [link("/app/families", "Families"), h("span", null, fam.name)]);
  const meta = h("div", { class: "row meta", style: { marginBottom: "12px" } },
    fam.version ? badge(`v${fam.version}`, "neutral") : badge("not a family", "amber"),
    fam.completion_criteria && fam.completion_criteria.length ? h("span", null, `${fam.completion_criteria.length} completion criteria`) : null,
    fam.evaluator ? h("span", null, `evaluator ${fam.evaluator}`) : null);
  const tabbar = tabs([{ id: "variants", label: "Variants" }, { id: "map", label: "Aggregate map" }, { id: "tasks", label: "Tasks" }, { id: "definition", label: "Definition" }], tab,
    (t) => { ctx.setQuery({ tab: t }); ctx.navigate(location.pathname + location.search, { replace: true }); });
  mount(ctx.root, head, meta, tabbar, body);
  const views = { variants: variantsTab, map: mapTab, tasks: tasksTab, definition: definitionTab };
  await views[tab](ctx, fid, fam, body);
}

function filterControls(ctx, onChange) {
  const view = ctx.query.get("view") || "execution";
  const cond = ctx.query.get("condition") || "";
  const comp = ctx.query.get("completeness") || "comparable";
  const single = ctx.query.get("single_run_tasks") || "";
  const set = (k) => (v) => { ctx.setQuery({ [k]: v }); onChange(); };
  return h("div", { class: "filters" },
    h("div", { class: "field" }, h("label", null, "Fingerprint"), select([["execution", "Execution strategy"], ["tool", "Tool strategy (ignores batching)"]], view, set("view"), { "aria-label": "Fingerprint view" })),
    h("div", { class: "field" }, h("label", null, "Starting condition"), select(CONDITIONS.some(([v]) => v === cond) ? CONDITIONS : [...CONDITIONS, [cond, `Custom: ${cond}`]], cond, set("condition"), { "aria-label": "Starting condition" })),
    h("div", { class: "field" }, h("label", null, "Evidence"), select([["comparable", "Complete + inferred"], ["complete", "Complete only"], ["all", "Include incomplete"]], comp, set("completeness"), { "aria-label": "Evidence completeness" })),
    h("div", { class: "field" }, h("label", null, "Tasks"), select([["", "All tasks"], ["true", "Single-run tasks only"]], single, set("single_run_tasks"), { "aria-label": "Single-run tasks" })));
}

function variantQuery(ctx) {
  const q = scopeQuery(ctx);
  for (const k of ["view", "condition", "completeness", "single_run_tasks"]) if (ctx.query.get(k)) q[k] = ctx.query.get(k);
  if (q.completeness === "comparable") delete q.completeness;
  return q;
}

async function variantsTab(ctx, fid, fam, body) {
  const { api } = ctx;
  const chosen = new Set();
  const out = h("div");
  const cmpBtn = h("button", { class: "btn primary", disabled: true, onclick: () => {
    ctx.navigate(compareHref(fid, [...chosen], { condition: ctx.query.get("condition") }));
  } }, "Compare selected");
  async function load() {
    ctx.query = new URLSearchParams(location.search);
    const r = await api.get(`/families/${enc(fid)}/variants`, { query: variantQuery(ctx), signal: ctx.signal });
    if (!ctx.isCurrent()) return;
    const rows = r.data;
    const warn = (r.meta.warnings || []).map((w) => h("div", { class: "notice" }, w));
    if (!rows.length) return mount(out, warn, emptyState("No variants match these filters", "Variants appear once runs with comparable evidence are recorded for this family."));
    mount(out, warn,
      h("p", { class: "meta" }, `${rows.length} variants · outcomes are associated task outcomes (a task can touch several variants, so rows are not additive) · rates need at least 30 observations.`),
      h("div", { class: "card flush" }, table([
        { key: "pick", label: h("span", { class: "sr" }, "Select"), render: (x) => h("input", { type: "checkbox", "aria-label": `Select ${x.label} for comparison`, checked: chosen.has(x.variant_id),
          onchange: (e) => { if (e.target.checked) { if (chosen.size >= 4) { e.target.checked = false; toast("Compare up to four variants"); return; } chosen.add(x.variant_id); } else chosen.delete(x.variant_id); cmpBtn.disabled = chosen.size < 2; } }) },
        { key: "label", label: "Variant", render: (x) => h("div", null, link(variantHref(x.variant_id, fid) + (ctx.query.get("condition") ? `&condition=${enc(ctx.query.get("condition"))}` : ""), x.label), h("div", { class: "sub id" }, shortId(x.variant_id, 12))) },
        { key: "preview", label: "Structure", render: (x) => h("div", null, h("code", null, x.preview || "—"), x.single_model_turn_runs ? h("div", { class: "sub" }, `${x.single_model_turn_runs} single-turn runs`) : null) },
        { key: "evidence", label: "Evidence", render: (x) => badge(x.evidence_class) },
        { key: "runs", label: "Runs", num: true, render: (x) => h("span", { title: `${x.associated_tasks} associated tasks` }, String(x.runs)) },
        { key: "share", label: "Share", num: true, render: (x) => metricCell(x.share, { noFixture: true }) },
        { key: "pass", label: "Associated pass", num: true, title: "Share of associated tasks whose final outcome passed", render: (x) => h("div", null, metricCell(x.associated_pass), h("div", { class: "sub" }, `${x.passed} pass · ${x.failed} fail`)) },
        { key: "crit", label: "Critical", num: true, render: (x) => (x.critical_failures ? badge(String(x.critical_failures), "red") : "0") },
        { key: "mc", label: "Model calls", num: true, render: (x) => x.median_model_calls ?? "—" },
        { key: "ta", label: "Tool attempts", num: true, render: (x) => x.median_tool_attempts ?? "—" },
        { key: "tok", label: "Tokens (median)", num: true, render: (x) => metricCell(x.tokens) },
        { key: "lat", label: "Latency p50 / p95", num: true, render: (x) => h("div", null, metricCell(x.latency.median, { noFixture: true }), h("div", { class: "sub" }, metricCell(x.latency.p95, { noFixture: true }))) },
        { key: "cost", label: "Cost (sum)", num: true, render: (x) => metricCell(x.cost) },
      ], rows, { caption: "Variants", rowKey: (x) => x.variant_id, stickyFirst: false })));
  }
  mount(body, h("div", { class: "row", style: { justifyContent: "space-between", alignItems: "flex-end" } }, filterControls(ctx, load), cmpBtn), out);
  await load();
  liveRefresh(ctx, load);
}

async function mapTab(ctx, fid, fam, body) {
  const { api } = ctx;
  const out = h("div");
  const side = h("div", { class: "card drawer" }, h("p", { class: "muted" }, "Select a node or transition to see supporting runs."));
  async function load() {
    ctx.query = new URLSearchParams(location.search);
    const r = await api.get(`/families/${enc(fid)}/map`, { query: variantQuery(ctx), signal: ctx.signal });
    if (!ctx.isCurrent()) return;
    const m = r.data;
    if (!m.nodes.length) return mount(out, emptyState("No transitions yet", "The aggregate map appears once this family has runs."));
    const gv = graphView(fromMap(m), {
      title: m.title || "Aggregate transitions", mapMode: true,
      onSelectNode: (n) => mount(side, h("h3", null, n.label), kv([["Kind", n.kind], ["Occurrences", n.occurrences], ["Supporting runs", n.supporting_runs]]), sampleRuns(n.sample_runs)),
      onSelectEdge: (e) => mount(side, h("h3", null, `${e.src} → ${e.dst}`), kv([["Types", (e.types || [e.type]).join(", ")], ["Provenance", e.provenance], ["Occurrences", e.occurrences], ["Supporting runs", e.supporting_runs]]), sampleRuns(e.sample_runs)),
    });
    mount(out, h("div", { class: "notice info", style: { marginBottom: "8px" } }, "Aggregate transitions combine many runs. A path through this map is not necessarily a path any single run took — open a variant for exact structures."), gv.el);
  }
  mount(body, filterControls(ctx, load), h("div", { class: "split" }, out, side));
  await load();
}

function sampleRuns(ids) {
  if (!ids || !ids.length) return null;
  return h("div", { class: "section" }, h("h3", null, "Sample runs"), h("ul", null, ids.map((id) => h("li", null, link(runHref(id), shortId(id), { class: "id" })))));
}

async function tasksTab(ctx, fid, fam, body) {
  const { api } = ctx;
  const picked = new Set();
  const out = h("div");
  const moveBtn = h("button", { class: "btn", disabled: true, onclick: () => reassign() }, "Move selected…");
  async function load() {
    const r = await api.get(`/families/${enc(fid)}/tasks`, { signal: ctx.signal });
    if (!ctx.isCurrent()) return;
    mount(out, r.data.length ? h("div", { class: "card flush" }, table([
      { key: "pick", label: h("span", { class: "sr" }, "Select"), render: (x) => h("input", { type: "checkbox", "aria-label": `Select task ${shortId(x.task_id)}`,
        onchange: (e) => { e.target.checked ? picked.add(x.task_id) : picked.delete(x.task_id); moveBtn.disabled = !picked.size; } }) },
      { key: "task", label: "Task", render: (x) => h("div", null, link(taskHref(x.task_id), shortId(x.task_id), { class: "id" }), h("div", { class: "sub" }, x.objective || "")) },
      { key: "status", label: "Status", render: (x) => badge(x.status) },
      { key: "outcome", label: "Outcome", render: (x) => (x.outcome ? badge(x.outcome) : h("span", { class: "muted" }, "not evaluated")) },
      { key: "method", label: "Assigned by", render: (x) => h("span", { title: JSON.stringify(x.evidence) }, (x.method || "—").replace("_", " ")) },
      { key: "first_ns", label: "Started", render: (x) => fmtTime(x.first_ns) },
    ], r.data, { caption: "Tasks in family", rowKey: (x) => x.task_id })) : emptyState("No tasks in this family yet"));
  }
  async function reassign() {
    const fams = (await api.get("/families")).data.filter((f) => f.family_id !== fid);
    let target = fams[0] ? fams[0].family_id : "unclassified";
    const reason = h("input", { class: "input", id: "mv-reason", placeholder: "Why are these tasks moving?", required: true });
    const preview = h("div");
    const err = h("div");
    const showPreview = async () => {
      try {
        const p = (await api.post(`/families/${enc(target)}/assignments`, { task_ids: [...picked], reason: reason.value || "preview", preview: true })).data;
        const moving = p.changes.filter((c) => !c.skipped && !c.error).length;
        mount(preview, h("p", { class: "meta" }, `${moving} of ${p.changes.length} tasks will move:`), h("ul", null, p.changes.slice(0, 20).map((c) => h("li", null,
          c.skipped || c.error ? h("span", { class: "muted" }, `${shortId(c.task_id)}: not moved — ${c.skipped || c.error}`)
            : `${shortId(c.task_id)}: ${c.from || "unclassified"} (${c.from_method || "—"}) → ${c.to}`))));
      } catch (e) { mount(err, fieldErrors(e)); }
    };
    const sel = select([...fams.map((f) => [f.family_id, f.name]), ["unclassified", "Unclassified"]], target, (v) => { target = v; showPreview(); }, { id: "mv-target" });
    showPreview();
    await dialog(`Move ${picked.size} task${picked.size > 1 ? "s" : ""}`, h("div", { class: "stack" }, err,
      h("div", { class: "field" }, h("label", { for: "mv-target" }, "Target family"), sel),
      h("div", { class: "field" }, h("label", { for: "mv-reason" }, "Reason (recorded in the audit log)"), reason), preview,
      h("p", { class: "meta" }, "Assignments are versioned: the previous assignment is kept and superseded, and metrics recompute in the background.")), [
      { label: "Cancel" },
      { label: "Move tasks", primary: true, onClick: async () => {
        try {
          const r = await api.post(`/families/${enc(target)}/assignments`, { task_ids: [...picked], reason: reason.value }, { idempotencyKey: api.newKey() });
          toast(`${r.data.assigned.length} tasks moved`); picked.clear(); moveBtn.disabled = true; load(); return true;
        } catch (e) { mount(err, fieldErrors(e)); return false; }
      } }]);
  }
  mount(body, h("div", { class: "row", style: { marginBottom: "8px" } }, moveBtn, h("span", { class: "meta" }, "Select tasks to move them to another family or to Unclassified.")), out);
  await load();
  liveRefresh(ctx, load, { types: ["families.updated", "tasks.updated", "runs.updated"] });
}

async function definitionTab(ctx, fid, fam, body) {
  const { api } = ctx;
  if (fid === "unclassified") return mount(body, h("div", { class: "card" }, h("p", null, fam.objective)));
  const err = h("div");
  const fields = {
    name: h("input", { class: "input", id: "fd-name", value: fam.name }),
    objective: h("textarea", { id: "fd-obj", style: { minHeight: "80px", fontFamily: "inherit" } }, fam.objective),
    criteria: h("textarea", { id: "fd-crit", style: { minHeight: "90px", fontFamily: "inherit" } }, (fam.completion_criteria || []).join("\n")),
    keywords: h("input", { class: "input", id: "fd-kw", value: ((fam.rules || {}).keywords || []).join(", ") }),
  };
  const f = (label, el) => h("div", { class: "field" }, h("label", { for: el.id }, label), el);
  const save = h("button", { class: "btn primary", onclick: async () => {
    save.disabled = true;
    try {
      const r = await api.patch(`/families/${enc(fid)}`, {
        expected_revision: fam.revision, name: fields.name.value, objective: fields.objective.value,
        completion_criteria: fields.criteria.value.split("\n").map((s) => s.trim()).filter(Boolean),
        rules: { ...(fam.rules || {}), keywords: fields.keywords.value.split(",").map((s) => s.trim()).filter(Boolean) },
      });
      toast(`Saved as version ${r.data.version}`);
      ctx.navigate(location.pathname + "?tab=definition", { replace: true });
    } catch (e) {
      mount(err, fieldErrors(e.code === "revision_conflict" ? Object.assign(e, { message: "Someone else changed this family. Reload to see the latest version before saving." }) : e));
      save.disabled = false;
    }
  } }, "Save new version");
  mount(body, h("div", { class: "split" },
    h("div", { class: "card stack" }, err, f("Name", fields.name), f("Objective", fields.objective), f("Completion criteria (one per line)", fields.criteria),
      f("Rule keywords", fields.keywords), h("div", { class: "row" }, save, h("span", { class: "meta" }, `Editing creates version ${fam.version + 1}; existing assignments keep their version.`))),
    h("div", { class: "card" }, h("h3", null, "Versions"), table([
      { key: "version", label: "Version", render: (v) => `v${v.version}` },
      { key: "created_ns", label: "Created", render: (v) => fmtAgo(v.created_ns) },
      { key: "created_by", label: "By", render: (v) => v.created_by || "—" },
    ], fam.versions || [], { caption: "Family versions" }),
      fam.starting_conditions && Object.keys(fam.starting_conditions).length ? h("div", { class: "section" }, h("h3", null, "Starting conditions"), kv(Object.entries(fam.starting_conditions))) : null)));
}
