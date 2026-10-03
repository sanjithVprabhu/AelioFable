import { h, mount, table, link, badge, kv, runHref, shortId, fmtTime, pageHead, emptyState, dialog, fieldErrors, toast, select, enc } from "../dom.js";
import { liveRefresh } from "./common.js";

export async function render(ctx) {
  const { api } = ctx;
  const list = h("div", { class: "stack" });
  const decisionsEl = h("div");
  let tools = [];
  async function load() {
    const [p, d, t] = await Promise.all([api.get("/policies", { signal: ctx.signal }), api.get("/gate-decisions", { query: { limit: 50 }, signal: ctx.signal }), api.get("/tools", { signal: ctx.signal })]);
    if (!ctx.isCurrent()) return;
    tools = t.data.map((x) => x.name);
    mount(list, p.data.length ? p.data.map(card) : emptyState("No policies", "Policies gate tool calls before they execute. Start in observe mode to see what would be blocked."));
    mount(decisionsEl, table([
      { key: "created_ns", label: "When", render: (x) => fmtTime(x.created_ns) },
      { key: "tool", label: "Tool" }, { key: "policy_id", label: "Policy", render: (x) => x.policy_id || "—" },
      { key: "mode", label: "Mode", render: (x) => badge(x.mode) }, { key: "verdict", label: "Verdict", render: (x) => badge(x.verdict) },
      { key: "executed", label: "Executed", render: (x) => (x.executed ? "yes" : "no") },
      { key: "reason", label: "Reason", render: (x) => h("span", null, x.reason, x.missing_scope ? h("span", null, " ", badge("missing scope", "amber")) : null) },
      { key: "prerequisite", label: "Prerequisite evidence", render: prereq },
      { key: "run_id", label: "Run", render: (x) => (x.run_id ? link(runHref(x.run_id), shortId(x.run_id), { class: "id" }) : "—") },
    ], d.data, { caption: "Recent gate decisions", empty: "No gate decisions yet. Decisions are recorded when tools run through the dispatcher." }));
  }
  function prereq(x) {
    const pr = x.prerequisite;
    if (!pr) return "—";
    const rc = pr.receipt;
    if (!rc) return h("span", { "data-prereq": "none" }, `no ${pr.predicate} receipt for this task and ${x.resource}`);
    const state = rc.revoked_ns ? `revoked (${rc.revoked_reason || "revoked"})` : rc.status !== "succeeded" ? rc.status : rc.value === true ? "true" : `false`;
    return h("span", { "data-prereq": rc.receipt_id }, `${pr.predicate} = ${state} · `, h("span", { class: "id" }, shortId(rc.receipt_id)), ` from ${rc.tool} ${fmtTime(rc.created_ns)}`,
      rc.run_id ? h("span", null, " · ", link(runHref(rc.run_id), "run", { class: "id" })) : null);
  }
  function card(p) {
    const err = h("div");
    const result = h("div");
    const modeSel = select([["observe", "Observe (record would-block)"], ["enforce", "Enforce (block before execution)"], ["disabled", "Disabled"]].filter(([m]) => !(m === "enforce" && p.detection_only)), p.mode, async (m) => {
      try {
        if (m === "enforce") {
          const ok = await dialog("Enforce policy", h("div", null, h("p", null, `${p.description}.`), h("p", null, "Matching calls will be blocked before execution for the policy scope. The agent receives a structured blocked result.")),
            [{ label: "Cancel", value: false }, { label: "Enforce", primary: true, value: true }]);
          if (!ok) { modeSel.value = p.mode; return; }
        }
        await api.post(`/policies/${enc(p.policy_id)}/mode`, { mode: m, expected_revision: p.revision });
        toast(`${p.policy_id}: ${m}`); load();
      } catch (e) { mount(err, fieldErrors(e)); modeSel.value = p.mode; }
    }, { "aria-label": `Mode for ${p.policy_id}` });
    const preview = h("button", { class: "btn", onclick: async () => {
      mount(result, h("div", { class: "loading" }, "Replaying recorded tool calls…"));
      try {
        const r = (await api.post(`/policies/${enc(p.policy_id)}/preview`, {})).data;
        mount(result, h("div", { class: "card", style: { background: "var(--surface-2)" } },
          kv([["Runs replayed", String(r.runs_replayed)], ["Calls that would be blocked", String(r.affected_calls)], ["Tasks affected", String(r.affected_tasks)],
            ["Affected tasks that passed", String(r.potential_disruption_tasks)], p.detection_only ? ["Runs violating (detection)", String(r.detection_only_violations)] : null, ["Catalog revision (live)", r.catalog_revision]]),
          h("p", { class: "meta" }, r.note),
          r.samples.length ? h("details", null, h("summary", null, `Sample affected calls (${r.samples.length})`), h("ul", null, r.samples.slice(0, 15).map((s) => h("li", null, link(runHref(s.run_id), shortId(s.run_id)), ` · ${s.tool}${s.resource ? " · " + s.resource : ""}`)))) : null));
      } catch (e) { mount(result, fieldErrors(e)); }
    } }, "Preview on history");
    return h("section", { class: "card" },
      h("div", { class: "row", style: { justifyContent: "space-between" } },
        h("div", null, h("h2", { style: { margin: 0 } }, p.policy_id), h("div", { class: "meta" }, p.description)),
        h("div", { class: "row" }, badge(p.mode), p.detection_only ? badge("detection only", "neutral") : null, h("span", { class: "meta" }, `v${p.version}`))),
      err,
      h("div", { class: "row section" }, modeSel, preview,
        h("span", { class: "meta", "data-testid": "policy-counts" }, `Decisions: ${p.counts.allow} allow · ${p.counts.would_block} would block · ${p.counts.block} block`,
          p.missing_scope ? ` · ${p.missing_scope} with missing task/resource scope` : "")),
      h("ul", { class: "surfaces", "data-testid": "policy-surfaces", "aria-label": `Where ${p.policy_id} applies` }, (p.surfaces || []).map((s) =>
        h("li", { "data-surface": s.surface }, h("strong", null, s.label), " ",
          badge(s.capability === "enforce" ? (p.mode === "enforce" ? "enforcing" : `can enforce · ${p.mode}`) : s.capability === "detect" ? "detection only" : "observe only",
            s.capability === "enforce" && p.mode === "enforce" ? "green" : "neutral"),
          h("div", { class: "meta" }, s.detail)))),
      h("p", { class: "meta" }, `Scope: ${(p.scope.agents || ["all agents"]).join(", ")}${p.scope.fixture_only ? " · fixture traffic only" : ""}`),
      result);
  }
  const create = h("button", { class: "btn primary", onclick: () => newPolicy(ctx, tools, load) }, "New policy");
  mount(ctx.root,
    pageHead("Policies", "Deterministic rules checked before a tool executes. Observe records what would be blocked; enforce blocks for the stated scope. Replay previews use recorded calls and never claim counterfactual outcomes.", [create]),
    list, h("section", { class: "card flush section" }, h("div", { style: { padding: "16px 16px 0" } }, h("h2", null, "Recent gate decisions")), decisionsEl));
  await load();
  liveRefresh(ctx, load, { types: ["control.changed"] });
}

async function newPolicy(ctx, tools, reload) {
  const { api } = ctx;
  let type = "max_calls", tool = tools[0] || "search_catalog", mode = "observe";
  const id = h("input", { class: "input", id: "np-id", placeholder: "search_at_most_three" });
  const limit = h("input", { class: "input", id: "np-limit", type: "number", min: "1", value: "3" });
  const predicate = h("input", { class: "input", id: "np-pred", value: "refund_eligible" });
  const age = h("input", { class: "input", id: "np-age", type: "number", min: "1", value: "900" });
  const extra = h("div", { class: "stack" });
  const err = h("div");
  const f = (label, el) => h("div", { class: "field" }, h("label", { for: el.id }, label), el);
  const drawExtra = () => mount(extra, type === "max_calls" ? f("Maximum calls per task", limit) : type === "requires_predicate" ? [f("Required predicate (same task and resource)", predicate), f("Freshness (seconds)", age)] : null);
  drawExtra();
  const rule = () => ({ type, tool, ...(type === "max_calls" ? { limit: Number(limit.value) } : {}), ...(type === "requires_predicate" ? { predicate: predicate.value, max_age_s: Number(age.value) } : {}) });
  await dialog("New policy", h("div", { class: "stack" }, err, f("Identifier", id),
    f("Rule type", select([["max_calls", "At most N calls per task"], ["deny_tool", "Never call tool"], ["requires_predicate", "Requires a prior check"], ["eventually", "Must eventually call (detection only)"]], type, (v) => { type = v; drawExtra(); }, { id: "np-type" })),
    f("Tool", select(tools.length ? tools : ["search_catalog", "issue_refund", "check_refund_eligibility"], tool, (v) => (tool = v), { id: "np-tool" })),
    extra, f("Initial mode", select([["observe", "Observe"], ["disabled", "Disabled"]], mode, (v) => (mode = v), { id: "np-mode" })),
    h("p", { class: "meta" }, "New policies start in observe or disabled. Switch to enforce after reviewing the preview.")), [
    { label: "Cancel" },
    { label: "Create", primary: true, onClick: async () => {
      try {
        await api.post("/policies", { policy_id: id.value.trim() || null, rule: rule(), mode }, { idempotencyKey: api.newKey() });
        toast("Policy created"); reload(); return true;
      } catch (e) { mount(err, fieldErrors(e)); return false; }
    } }]);
}
