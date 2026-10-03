import { h, mount, link, metricCell, badge, runHref, enc, variantHref, familyHref, workflowHref, experimentHref, compareHref, shortId, pageHead, emptyState, select, download, dialog, toast, fieldErrors, fmtTime, kv } from "../dom.js";
import { liveRefresh } from "./common.js";

export async function render(ctx) {
  const { api } = ctx;
  const fam = ctx.query.get("family");
  const ids = (ctx.query.get("variants") || "").split(",").filter(Boolean);
  const base = ctx.query.get("baseline") || ids[0];
  const snapshotId = ctx.query.get("snapshot");
  const head = pageHead("Compare variants", "Side-by-side structure and outcomes for variants of one family. Differences are associations unless they come from an experiment.",
    [], [link("/app/families", "Families"), fam ? link(familyHref(fam), fam) : null, h("span", null, "Compare")].filter(Boolean));
  if (ids.length < 2) return mount(ctx.root, head, emptyState("Choose at least two variants", "Select variants from a family's variant table, then choose Compare selected.", fam ? link(familyHref(fam), "Back to family", { class: "btn" }) : null));
  const cohort = {};
  if (ctx.query.get("condition")) cohort.condition = ctx.query.get("condition");
  for (const [k, v] of Object.entries(ctx.scope)) cohort[k] = v;
  const filters = { ...cohort, ...(snapshotId ? { snapshot: snapshotId } : {}) };
  const r = await api.post("/comparisons", { variants: ids, baseline: base, family: fam, filters });
  if (!ctx.isCurrent()) return;
  const d = r.data, meta = r.meta || {};
  const snap = d.snapshot;
  const label = (vid) => { const v = d.variants.find((x) => x.variant_id === vid); return v && v.label ? v.label : shortId(vid, 8); };
  const here = (extra) => compareHref(fam, ids, { condition: cohort.condition, baseline: d.baseline, ...extra });

  async function freeze() {
    const s = (await api.post("/snapshots", { view: "compare", filters: { family: fam, ...cohort } })).data;
    return s.snapshot_id;
  }
  const refreeze = async () => {
    try { ctx.navigate(here({ snapshot: await freeze() }), { replace: true }); } catch (e) { toast(e.message, "error"); }
  };
  const freezeBtn = h("button", { class: "btn", id: "cmp-freeze", onclick: refreeze }, snap ? "Refresh to a new snapshot" : "Freeze as snapshot");
  const staleBar = () => h("div", { class: "stale-bar", role: "status", id: "cmp-stale" }, "New runs arrived after this snapshot. The numbers shown are unchanged until you refresh.",
    h("button", { class: "btn", onclick: refreeze }, "Refresh to a new snapshot"));
  const liveBtn = snap ? h("button", { class: "btn small", id: "cmp-live", onclick: () => ctx.navigate(here({}), { replace: true }) }, "Back to live data") : null;

  const outcome = (v) => {
    const o = v.outcome_counts;
    if (!o) return h("span", null, `${v.passed ?? 0} pass · ${v.failed ?? 0} fail`);
    return h("div", null, h("div", null, `${o.pass} pass · ${o.fail} fail${o.partial ? ` · ${o.partial} partial` : ""} · ${o.unknown} unknown`),
      h("div", { class: "sub" }, `of ${o.tasks} task${o.tasks === 1 ? "" : "s"}; rate uses the ${o.pass + o.fail + o.partial} evaluated`));
  };
  const coverage = (v) => {
    const u = v.usage_coverage;
    return u ? h("span", null, `tokens ${u.tokens_known}/${u.runs} · cost ${u.cost_known}/${u.runs} runs`) : "—";
  };
  const rows = [
    ["Variant ID", (v) => h("code", { class: "id", "data-variant": v.variant_id }, v.variant_id)],
    ["Structure", (v) => h("code", null, v.preview)],
    ["Evidence", (v) => badge(v.evidence_class)],
    ["Runs", (v) => String(v.runs)],
    ["Member runs", (v) => (v.member_runs || []).length ? h("div", { class: "row wrap", "data-members": v.variant_id },
      v.member_runs.map((id) => link(`${runHref(id)}${snap ? `?snapshot=${enc(snap.snapshot_id)}` : ""}`, shortId(id), { class: "id" })),
      v.runs > v.member_runs.length ? h("span", { class: "sub" }, `latest ${v.member_runs.length} of ${v.runs}`) : null) : "—"],
    ["Associated tasks", (v) => String(v.associated_tasks ?? 0)],
    ["Associated pass", (v) => h("div", null, metricCell(v.associated_pass), h("div", { class: "sub" }, `${v.passed ?? 0} pass · ${v.failed ?? 0} fail`))],
    ["Outcomes (denominators)", outcome],
    ["Critical failures", (v) => (v.critical_failures ? badge(String(v.critical_failures), "red") : "0")],
    ["Median model calls", (v) => String(v.median_model_calls ?? "—")],
    ["Median tool attempts", (v) => String(v.median_tool_attempts ?? "—")],
    ["Usage coverage", coverage],
    ["Tokens (median)", (v) => (v.tokens ? metricCell(v.tokens) : "—")],
    ["Latency p50", (v) => (v.latency ? metricCell(v.latency.median, { noFixture: true }) : "—")],
    ["Latency p95", (v) => (v.latency ? metricCell(v.latency.p95, { noFixture: true }) : "—")],
    ["Cost (sum)", (v) => (v.cost ? metricCell(v.cost) : "unknown")],
  ];
  const grid = h("div", { class: "table-wrap card flush", id: "cmp-grid" }, h("table", null, h("caption", { class: "sr" }, "Variant comparison"),
    h("thead", null, h("tr", null, h("th", { scope: "col" }, "Measure"), d.variants.map((v) => h("th", { scope: "col" },
      link(variantHref(v.variant_id, fam), label(v.variant_id)), v.variant_id === d.baseline ? h("span", { class: "badge dark", style: { marginLeft: "6px" } }, "baseline") : null)))),
    h("tbody", null, rows.map(([name, fn]) => h("tr", null, h("th", { scope: "row" }, name), d.variants.map((v) => h("td", null, fn(v))))))));
  const diffs = Object.entries(d.differences || {}).map(([vid, df]) => h("section", { class: "card", "data-diff": vid },
    h("h3", null, `${label(vid)} vs ${label(d.baseline)}`),
    h("p", { class: "meta" }, `Model turns: ${df.model_turns_delta > 0 ? "+" : ""}${df.model_turns_delta}`),
    diffList("Added operations", df.added_nodes, "diff-add", "+"), diffList("Removed operations", df.removed_nodes, "diff-rem", "−"),
    diffList("Added transitions", df.added_edges, "diff-add", "+"), diffList("Removed transitions", df.removed_edges, "diff-rem", "−"),
    !(df.added_nodes || []).length && !(df.removed_nodes || []).length && !(df.added_edges || []).length && !(df.removed_edges || []).length ? h("p", { class: "muted" }, "Same operations and transitions as the baseline.") : null));
  const baseSel = select(d.variants.map((v) => [v.variant_id, label(v.variant_id)]), d.baseline, (v) => { ctx.setQuery({ baseline: v }); ctx.navigate(location.pathname + location.search, { replace: true }); }, { "aria-label": "Baseline variant" });
  const cohortText = Object.keys(cohort).length ? Object.entries(cohort).map(([k, v]) => `${k}=${v}`).join(", ") : "all runs in the family";
  mount(ctx.root, head,
    h("section", { class: "card", id: "cmp-context", style: { marginBottom: "12px" } },
      kv([["Family", fam || "—"], ["Variants", h("span", { id: "cmp-ids" }, ids.map((x) => h("code", { class: "id", style: { marginRight: "6px" } }, x)))],
        ["Starting-condition cohort", h("span", { id: "cmp-cohort" }, cohortText)],
        ["Data", snap ? h("span", { id: "cmp-snapshot" }, badge("frozen snapshot", "blue"), " ", h("code", null, snap.snapshot_id), ` captured ${fmtTime(snap.captured_ns)}`)
          : h("span", { id: "cmp-snapshot" }, badge("live", "neutral"), ` catalog revision ${meta.revision ?? "—"}; numbers may change as runs arrive`)]]),
      snap && snap.new_data_available ? staleBar() : null),
    h("div", { class: "filters" }, h("div", { class: "field" }, h("label", null, "Baseline"), baseSel),
      freezeBtn, liveBtn,
      h("button", { class: "btn", onclick: () => download(`comparison${snap ? "-" + snap.snapshot_id : ""}.json`, JSON.stringify({ ...d, meta }, null, 2), "application/json") }, "Export JSON"),
      h("button", { class: "btn primary", id: "cmp-experiment", onclick: () => createExperiment() }, "Create experiment")),
    (d.warnings || []).map((w) => h("div", { class: "notice", style: { marginBottom: "8px" } }, w)),
    grid, h("p", { class: "meta" }, d.unit_note),
    h("h2", { class: "section" }, "Structural differences"),
    diffs.length ? h("div", { class: "grid cols-2", id: "cmp-diffs" }, diffs) : emptyState("No structural differences"));
  if (snap) {
    ctx.onLive((e) => {
      if (e.type === "runs.updated" && !ctx.root.querySelector("#cmp-stale")) ctx.root.querySelector("#cmp-context").append(staleBar());
    });
  } else {
    liveRefresh(ctx, () => ctx.navigate(location.pathname + location.search, { replace: true }));
  }

  // Observed variants are evidence, not programs: an arm is executable only as a validated
  // workflow version or a registered agent strategy.
  async function createExperiment() {
    const [wfs, cat] = await Promise.all([api.get("/workflows"), api.get("/playground/catalog")]);
    const versions = [];
    for (const w of wfs.data) for (const v of w.version_info || []) versions.push({ arm: `workflow:${w.workflow_id}@${v.version}`, wid: w.workflow_id, ...v });
    const fromCompared = versions.filter((v) => ids.includes(v.variant_id));
    const runnable = versions.filter((v) => v.valid);
    const agents = cat.data.strategies.map((s) => [`agent:${s}`, `Agent · ${s}`]);
    let baseline = "agent:sequential";
    let candidate = (runnable.find((v) => ids.includes(v.variant_id)) || runnable[0] || {}).arm || "";
    let split = "holdout";
    const err = h("div");
    const perVariant = ids.map((vid) => {
      const drafts = fromCompared.filter((v) => v.variant_id === vid);
      const ready = drafts.filter((v) => v.valid);
      return h("li", { "data-variant": vid }, h("code", null, shortId(vid, 12)), " — ",
        ready.length ? h("span", null, "executable as ", ready.map((v) => h("code", null, v.arm)))
          : drafts.length ? h("span", null, "drafted as ", link(`${workflowHref(drafts[0].wid)}?version=${drafts[0].version}&tab=edit`, `${drafts[0].wid} v${drafts[0].version}`), " (not validated: resolve its bindings and validate before it can run)")
            : h("span", null, "observed only. ", h("button", { class: "btn small", "data-draft": vid, onclick: async (ev) => {
              const dlg = ev.currentTarget.closest("dialog");
              try {
                const res = (await api.post("/workflows", { variant_id: vid }, { idempotencyKey: api.newKey() })).data;
                toast(`Draft ${res.workflow_id} created with unresolved bindings`);
                if (dlg) dlg.dispatchEvent(new Event("cancel"));
                ctx.navigate(`${workflowHref(res.workflow_id)}?version=${res.version}&tab=edit`);
              } catch (e) { mount(err, fieldErrors(e)); }
            } }, "Draft a workflow from it")));
    });
    const candOpts = runnable.map((v) => [v.arm, `Workflow · ${v.wid} v${v.version}${ids.includes(v.variant_id) ? " (from a compared variant)" : ""}`]);
    const why = h("p", { class: "meta", id: "cmp-exp-why" });
    const refreshWhy = () => { why.textContent = candidate ? "Runs on the fixture scenarios with the deterministic provider (no spend), each case in an isolated world copy." : "No validated workflow exists yet: draft one from a compared variant, resolve its bindings in the editor, validate it, then come back."; };
    refreshWhy();
    await dialog("Create experiment from this comparison", h("div", { class: "stack" }, err,
      kv([["Family", fam || "—"], ["Cohort", cohortText], ["Snapshot", snap ? snap.snapshot_id : "a new snapshot is frozen when you start"]]),
      h("div", null, h("strong", null, "Compared variants"), h("ul", { id: "cmp-exp-variants" }, perVariant)),
      h("div", { class: "field" }, h("label", { for: "cmp-exp-base" }, "Baseline arm"), select([...agents, ...candOpts], baseline, (v) => (baseline = v), { id: "cmp-exp-base" })),
      h("div", { class: "field" }, h("label", { for: "cmp-exp-cand" }, "Candidate arm"), candOpts.length ? select(candOpts, candidate, (v) => { candidate = v; refreshWhy(); }, { id: "cmp-exp-cand" }) : h("p", { class: "muted", id: "cmp-exp-cand" }, "No validated workflow versions.")),
      h("div", { class: "field" }, h("label", { for: "cmp-exp-split" }, "Scenario split"), select([["holdout", "Holdout (qualifies activation)"], ["development", "Development (iteration only)"]], split, (v) => (split = v), { id: "cmp-exp-split" })),
      why), [
      { label: "Cancel" },
      { label: "Start experiment", primary: true, onClick: async () => {
        if (!candidate) { mount(err, h("div", { class: "err-summary", role: "alert" }, "Choose a validated candidate first.")); return false; }
        try {
          const sid = snap ? snap.snapshot_id : await freeze();
          const res = await api.post("/experiments", { baseline, candidate, split, source: { snapshot_id: sid, variants: ids, family: fam } }, { idempotencyKey: api.newKey() });
          toast("Experiment started");
          ctx.navigate(experimentHref(res.data.experiment.experiment_id));
          return true;
        } catch (e) { mount(err, fieldErrors(e)); return false; }
      } }]);
  }
}

function diffList(title, items, cls, sign) {
  if (!items || !items.length) return null;
  return h("div", null, h("h3", { style: { marginTop: "8px" } }, title),
    h("ul", { class: "mono" }, items.map((x) => h("li", { class: cls }, `${sign} ${x.item}${x.count > 1 ? ` ×${x.count}` : ""}`))));
}
