import { h, mount, table, link, badge, kv, compareHref, taskHref, runHref, workflowHref, shortId, fmtTime, fmtValue, pageHead, progressBar, toast, enc, emptyState } from "../dom.js";
import { liveRefresh } from "./common.js";

export async function render(ctx) {
  const { api } = ctx;
  const eid = ctx.params[0];
  async function load() {
    const r = await api.get(`/experiments/${enc(eid)}`, { signal: ctx.signal });
    if (!ctx.isCurrent()) return;
    draw(r.data);
  }
  function draw(e) {
    ctx.setTitle(e.name);
    const rep = e.report || e.partial_report;
    const running = e.job && ["pending", "running", "cancelling"].includes(e.job.status);
    const wf = e.candidate.startsWith("workflow:") ? e.candidate.slice(9).split("@") : null;
    const actions = [
      running ? h("button", { class: "btn danger", onclick: async () => { await api.post(`/experiments/${enc(eid)}/cancel`, {}); toast("Cancellation requested"); load(); } }, "Cancel") : null,
      rep ? h("a", { class: "btn", href: `/api/v1/experiments/${enc(eid)}/report?format=md`, download: "" }, "Report (Markdown)") : null,
      rep ? h("a", { class: "btn", href: `/api/v1/experiments/${enc(eid)}/report?format=json`, download: "" }, "Report (JSON)") : null,
      wf ? h("a", { class: "btn", href: workflowHref(wf[0]) + `?version=${wf[1]}`, "data-link": "" }, "Open workflow") : null,
      h("a", { class: "btn", href: `/app/runs?experiment=${enc(eid)}`, "data-link": "" }, "Runs"),
    ].filter(Boolean);
    const g = rep && rep.quality_gate;
    mount(ctx.root,
      pageHead(e.name, `${e.baseline} → ${e.candidate}`, actions, [link("/app/experiments", "Experiments"), h("span", null, shortId(eid))]),
      h("div", { class: "notice", style: { marginBottom: "12px" } }, rep ? rep.evidence_label : e.evidence_label),
      h("div", { class: "grid cols-3" },
        h("section", { class: "card" }, h("h3", null, "Status"), badge(e.status),
          e.job ? h("div", { class: "section" }, progressBar(e.job.progress.done, e.job.progress.total), h("p", { class: "meta" }, `${e.job.progress.done} of ${e.job.progress.total} cases · job ${e.job.status}`)) : null,
          e.job && e.job.error ? h("p", { style: { color: "var(--red)" } }, e.job.error) : null),
        h("section", { class: "card" }, h("h3", null, "Setup"), kv([["Dataset", e.dataset_id], ["Split", e.split], ["Evaluator", e.evaluator], ["Provider", e.provider_mode], ["Budget", `${e.budget.max_model_calls} model calls`], ["Created", fmtTime(e.created_ns)],
          ...(e.source && e.source.snapshot_id ? [["Source comparison", link(compareHref(e.source.family, e.source.variants || [], { snapshot: e.source.snapshot_id, condition: (e.source.filters || {}).condition }), `${(e.source.variants || []).length} variants · snapshot ${e.source.snapshot_id}`, { id: "exp-source" })]] : [])])),
        h("section", { class: "card" }, h("h3", null, "Quality gate"),
          g ? h("div", null, badge(g.passed ? "passed" : "not passed", g.passed ? "green" : "red"),
            h("ul", null, h("li", null, `Complete: ${g.complete ? "yes" : "no"}`), h("li", null, `Critical failures: ${g.critical_failures}`),
              h("li", null, `Mandatory failures: ${g.mandatory_failures.length ? g.mandatory_failures.join(", ") : "none"}`),
              h("li", null, `Fault scenarios fell back: ${g.fallback_correct ? "yes" : "no"}`), h("li", null, `Fewer model turns when eligible: ${g.fewer_model_turns ? "yes" : "no"}`),
              g.visible_answer_unverified ? h("li", null, `Delivered answers verified: ${g.visible_answer_unverified.length ? `no (${g.visible_answer_unverified.length} unverified)` : "yes"}`) : null),
            rep && rep.contracts ? h("p", { class: "meta" }, "Contracts: ", Object.entries(rep.contracts).map(([k, v]) => `${k} ${v}`).join(" · ")) : h("p", { class: "meta" }, "Contracts not recorded: produced by an older version, so this report cannot qualify activation."),
            g.reasons.length ? h("div", { class: "err-summary" }, h("strong", null, "Why it did not pass"), h("ul", null, g.reasons.map((x) => h("li", null, x)))) : null)
            : h("p", { class: "muted" }, "Available when the experiment has results."))),
      rep ? totals(rep) : null,
      rep ? h("section", { class: "card flush section" }, h("div", { style: { padding: "16px 16px 0" } }, h("h2", null, "Paired scenarios"), h("p", { class: "meta" }, rep.unit_note)),
        table([
          { key: "scenario_id", label: "Scenario", render: (c) => h("div", null, c.scenario_id, h("div", { class: "sub" }, c.template)) },
          { key: "type", label: "Type" },
          { key: "b", label: "Baseline", render: (c) => arm(c.baseline) },
          { key: "c", label: "Candidate", render: (c) => arm(c.candidate) },
          { key: "d", label: "Δ model calls", num: true, render: (c) => (c.delta_model_calls === undefined ? "—" : h("span", { class: c.delta_model_calls < 0 ? "diff-add" : c.delta_model_calls > 0 ? "diff-rem" : "" }, `${c.delta_model_calls > 0 ? "+" : ""}${c.delta_model_calls}`)) },
          { key: "route", label: "Candidate route", render: (c) => (c.candidate ? h("div", null, (c.candidate.routed || []).join(" → "), c.candidate.fallback && c.candidate.fallback.length ? h("div", { class: "sub" }, `fallback: ${c.candidate.fallback.join(", ")}`) : null) : "—") },
        ], rep.cases, { caption: "Paired scenario results" })) : emptyState("No results yet"));
  }
  function arm(a) {
    if (!a) return h("span", { class: "muted" }, "pending");
    return h("div", null, badge(a.result || "unknown"), a.critical_failures ? badge(`${a.critical_failures} critical`, "red") : null,
      a.coverage ? h("div", { class: "sub" }, `answer ${a.coverage}`) : null,
      h("div", { class: "sub" }, `${a.model_calls} model · ${a.tool_attempts} tool`),
      h("div", { class: "sub" }, a.task_id ? link(taskHref(a.task_id), "task") : null, " ", a.run_ids && a.run_ids[0] ? link(runHref(a.run_ids[a.run_ids.length - 1]), "run") : null));
  }
  function totals(rep) {
    const rows = Object.entries(rep.totals).map(([armName, t]) => ({ arm: armName, ...t }));
    return h("section", { class: "card section" }, h("h2", null, "Totals per arm"),
      table([
        { key: "arm", label: "Arm", render: (t) => h("strong", null, t.arm) },
        { key: "tasks", label: "Tasks", num: true }, { key: "pass", label: "Pass", num: true }, { key: "fail", label: "Fail", num: true },
        { key: "other", label: "Other", num: true, title: "waiting / unknown" }, { key: "critical", label: "Critical", num: true },
        { key: "coverage", label: "Answers verified", num: true, render: (t) => (t.coverage ? `${t.coverage.verified}/${Object.values(t.coverage).reduce((x, y) => x + y, 0)}` : "—") },
        { key: "model_calls", label: "Model calls", num: true }, { key: "tool_attempts", label: "Tool attempts", num: true },
        { key: "tokens", label: "Tokens (fixture)", num: true }, { key: "cost_usd", label: "Cost (fixture)", num: true, render: (t) => fmtValue(t.cost_usd, "usd") },
      ], rows, { caption: "Totals per arm" }));
  }
  await load();
  liveRefresh(ctx, load, { auto: true, types: ["job.progress", "job.status"] });
}
