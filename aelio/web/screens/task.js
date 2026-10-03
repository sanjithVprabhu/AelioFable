import { h, mount, table, link, metricCard, badge, evalBadge, kv, codeBlock, runHref, sessionHref, familyHref, shortId, fmtTime, pageHead, dialog, fieldErrors, toast, enc } from "../dom.js";
import { liveRefresh } from "./common.js";

export async function render(ctx) {
  const { api } = ctx;
  const tid = ctx.params[0];
  const r = await api.get(`/tasks/${enc(tid)}`, { signal: ctx.signal });
  if (!ctx.isCurrent()) return;
  const d = r.data, s = d.summary || {};
  ctx.setTitle(`Task ${shortId(tid)}`);
  const famId = d.family && d.family.family_id;
  const out = d.outcome || {};
  const reviewBtn = h("button", { class: "btn primary", onclick: () => review(ctx, d) }, "Add human evaluation");
  mount(ctx.root,
    pageHead(`Task ${shortId(tid, 14)}`, d.objective || "", [reviewBtn],
      [link("/app/runs", "Runs"), famId ? link(familyHref(famId), famId) : h("span", null, "unclassified"), h("span", null, shortId(tid))]),
    h("div", { class: "row meta", style: { marginBottom: "12px" } }, badge(d.status), out.result ? badge(out.result) : badge("not evaluated", "neutral"),
      s.fixture ? badge("fixture") : null, link(sessionHref(d.session_id), "session"), h("span", null, `identity ${d.identity_source}`)),
    h("div", { class: "grid cols-4" },
      metricCard("Runs", { value: s.runs, unit: "count" }, (s.modes || []).join(", ")),
      metricCard("Model calls", { value: s.model_calls, unit: "count" }, `${s.tool_attempts ?? 0} tool attempts`),
      metricCard("Cost", { value: s.cost_usd, unit: "usd", status: s.cost_status, reason: s.cost_complete ? null : "partial: some runs lack usage" }),
      metricCard("Active time", { value: s.active_ms, unit: "ms", status: s.fixture ? "fixture" : "known" }, `elapsed ${s.elapsed_ms != null ? Math.round(s.elapsed_ms) + " ms" : "unknown"} · overlapping runs counted once`)),
    h("div", { class: "grid cols-2 section" },
      h("section", { class: "card" }, h("h2", null, "Final outcome"),
        out.result ? kv([["Result", badge(out.result)], ["Source", out.source_type], ["Structured claims", out.structured ? badge(out.structured) : "—"], ["Visible answer", out.coverage ? h("span", { "data-testid": "coverage" }, badge(out.coverage), out.coverage_reason ? h("span", { class: "meta" }, ` ${out.coverage_reason}`) : null)
          : h("span", { class: "muted", "data-testid": "coverage-unchecked" }, "not checked: this evaluation did not verify the delivered answer text")], ["Evaluator", out.evaluator || "—"], ["Critical failures", String(out.critical ?? 0)], ["Terminal", out.terminal ? "yes" : "no"]])
          : h("p", { class: "muted" }, "No evaluation yet. Outcomes are recorded per task; runs that ask for clarification are marked waiting."),
        h("h3", { class: "section" }, "Evaluation history"),
        table([
          { key: "result", label: "Result", render: (e) => badge(e.result) },
          { key: "evaluator_id", label: "Evaluator", render: (e) => e.contract || `${e.evaluator_id} v${e.evaluator_version}` },
          { key: "coverage", label: "Visible answer", render: (e) => (e.coverage ? badge(e.coverage.status)
            : h("span", { class: "muted", "data-testid": "coverage-unchecked", title: "This evaluation did not check the delivered answer text (for example, it was recorded before visible-answer checks existed)." }, "not checked")) },
          { key: "source_type", label: "Source" },
          { key: "reason", label: "Reason" },
          { key: "state", label: "State", render: (e) => (e.superseded_by ? h("span", { class: "muted" }, "superseded") : badge("current", "green")) },
          { key: "created_ns", label: "When", render: (e) => fmtTime(e.created_ns) },
        ], d.evaluations || [], { caption: "Evaluations", empty: "No evaluations recorded" })),
      h("section", { class: "card" }, h("h2", null, "Family assignment"),
        d.family ? kv([["Family", famId ? link(familyHref(famId), famId) : "unclassified"], ["Version", d.family.family_version ?? "—"], ["Method", d.family.method], ["Evidence", JSON.stringify(d.family.evidence)]]) : h("p", null, "Unassigned"),
        h("h3", { class: "section" }, "Assignment history"),
        h("ol", null, (d.assignments || []).map((a) => h("li", { class: a.superseded_by ? "muted" : "" }, `${a.family_id || "unclassified"} via ${a.method}${a.superseded_by ? " (superseded)" : ""} — ${fmtTime(a.created_ns)}`))),
        d.entry_facts ? h("div", { class: "section" }, h("h3", null, "Starting conditions"), kv(Object.entries(d.entry_facts.facts || {}).map(([k, v]) => [k, String(v)]))) : null)),
    (d.executions || []).length ? h("section", { class: "card flush section", "data-testid": "executions" }, h("div", { style: { padding: "16px 16px 0" } }, h("h2", null, "Workflow executions"),
      h("p", { class: "meta" }, "One pinned workflow attempt across this task's runs. Active deadline counts execution time only; the clarification expiry bounds how long a question stays open.")),
      table([
        { key: "execution_id", label: "Execution", render: (x) => h("code", { class: "id" }, shortId(x.execution_id)) },
        { key: "workflow", label: "Pinned workflow", render: (x) => `${x.workflow_id} v${x.workflow_version}` },
        { key: "state", label: "State", render: (x) => h("span", null, badge(x.state.replace(/_/g, " ")), x.reason ? h("div", { class: "sub" }, x.reason) : null) },
        { key: "resume_node", label: "Resume at", render: (x) => x.resume_node || "—" },
        { key: "pending", label: "Waiting for", render: (x) => (x.pending ? `${(x.pending.fields || []).join(", ")} · expires ${fmtTime(x.pending.expires_ns)}` : "—") },
        { key: "budget", label: "Active deadline", render: (x) => (x.budget && x.budget.limits ? `${x.budget.active_ms ?? 0} / ${x.budget.limits.active_ms} ms` : "—") },
        { key: "runs", label: "Runs", num: true },
        { key: "retention", label: "Checkpoint", render: (x) => (x.retention === "values" ? "values kept" : badge("names only", "amber")) },
        { key: "node_states", label: "Node states", render: (x) => nodeStates(x.node_states) },
        { key: "last_run_id", label: "Latest run", render: (x) => (x.last_run_id ? link(runHref(x.last_run_id), shortId(x.last_run_id), { class: "id" }) : "—") },
      ], d.executions, { caption: "Workflow executions", rowKey: (x) => x.execution_id })) : null,
    (d.legacy_checkpoints || []).length ? h("section", { class: "card section", "data-testid": "legacy-checkpoints" }, h("h2", null, "Legacy workflow checkpoints"),
      h("p", { class: "meta" }, "Recorded by an earlier version of Aelio. They are kept for audit and never resumed or reassigned to a current workflow."),
      h("ul", null, d.legacy_checkpoints.map((c) => h("li", null, h("code", { class: "id" }, c.checkpoint_id), ` · ${c.workflow_id} v${c.workflow_version} at ${c.node || "—"} · `,
        badge(c.status), c.reason ? ` — ${c.reason}` : "")))) : null,
    (d.receipts || []).length ? h("section", { class: "card flush section", "data-testid": "receipts" }, h("div", { style: { padding: "16px 16px 0" } }, h("h2", null, "Dispatch receipts"),
      h("p", { class: "meta" }, "One receipt per supported tool dispatch. Uncertain writes are reconciled or left uncertain; they are never silently retried.")),
      receiptTable(d.receipts)) : null,
    h("section", { class: "card flush section" }, h("div", { style: { padding: "16px 16px 0" } }, h("h2", null, "Runs in this task")),
      table([
        { key: "seq", label: "#", num: true, render: (x) => String(x.run_seq ?? "—") },
        { key: "run", label: "Run", render: (x) => h("span", null, link(runHref(x.run_id), shortId(x.run_id), { class: "id" }), (x.run_seq || 0) > 1 ? h("div", { class: "sub" }, "continues the task") : null) },
        { key: "mode", label: "Mode", render: (x) => h("span", null, x.mode || "—", x.fallback_reason ? h("div", { class: "sub" }, `fallback: ${x.fallback_reason}`) : null) },
        { key: "status", label: "Status", render: (x) => badge(x.status) },
        { key: "evaluation", label: "Run evaluation", render: (x) => evalBadge(x.evaluation) },
        { key: "model_calls", label: "Model calls", num: true },
        { key: "completeness", label: "Evidence", render: (x) => badge(x.completeness) },
        { key: "start_ns", label: "Started", render: (x) => fmtTime(x.start_ns) },
      ], d.runs || [], { caption: "Task runs", rowKey: (x) => x.run_id })));
  liveRefresh(ctx, () => ctx.navigate(location.pathname, { replace: true }), { match: (e) => !e.tasks || e.tasks.includes(tid) });
}

export function nodeStates(states) {
  const e = Object.entries(states || {});
  if (!e.length) return "—";
  const tone = (v) => (v === "succeeded" ? "green" : v === "failed" || v === "timed_out" ? "red" : v === "uncertain" || v === "running" ? "amber" : "neutral");
  return h("div", { class: "row", style: { gap: "4px" } }, e.map(([k, v]) => h("span", { class: `badge ${tone(v)}`, title: `${k}: ${v}` }, `${k} ${String(v).replace(/_/g, " ")}`)));
}

export function receiptTable(rows) {
  return table([
    { key: "tool", label: "Tool", render: (x) => h("span", null, x.tool, x.node_id ? h("div", { class: "sub" }, `node ${x.node_id}`) : null) },
    { key: "status", label: "Status", render: (x) => badge(x.status) },
    { key: "effect", label: "Effect", render: (x) => (x.effect === "write" ? badge("write", "amber") : x.effect || "read") },
    { key: "attempts", label: "Attempts", num: true },
    { key: "transport_outcome", label: "Transport", render: (x) => x.transport_outcome || "—" },
    { key: "business_outcome", label: "Business outcome", render: (x) => h("span", null, x.business_outcome || "—", x.error ? h("div", { class: "sub" }, x.error) : null) },
    { key: "reconciled", label: "Reconciled", render: (x) => x.reconciled || "—" },
    { key: "resource", label: "Resource", render: (x) => x.resource || "—" },
    { key: "run_id", label: "Run", render: (x) => (x.run_id ? link(runHref(x.run_id), shortId(x.run_id), { class: "id" }) : "—") },
    { key: "created_ns", label: "When", render: (x) => fmtTime(x.created_ns) },
  ], rows, { caption: "Dispatch receipts", rowKey: (x) => x.receipt_id });
}

async function review(ctx, d) {
  const { api } = ctx;
  const current = (d.evaluations || []).find((e) => !e.superseded_by);
  const base = current && current.criteria && current.criteria.length ? current.criteria : [{ id: "objective_met", critical: true, passed: true, reason: "" }];
  const rows = base.map((c) => ({ id: c.id, critical: !!c.critical, passed: h("input", { type: "checkbox", checked: !!c.passed, "aria-label": `${c.id} passed` }),
    reason: h("input", { class: "input", value: c.reason || "", "aria-label": `${c.id} reason`, style: { width: "100%" } }) }));
  const result = h("select", { class: "select", id: "ev-result" }, ["pass", "fail", "partial", "unknown"].map((v) => h("option", { value: v, selected: current && current.result === v }, v)));
  const reason = h("input", { class: "input", id: "ev-reason", placeholder: "Summary of the review", style: { width: "100%" } });
  const err = h("div");
  await dialog("Human evaluation", h("div", { class: "stack" }, err,
    h("p", { class: "meta" }, "Your review supersedes the current evaluation for this task; the previous one stays in history."),
    h("div", { class: "field" }, h("label", { for: "ev-result" }, "Overall result"), result),
    h("div", { class: "field" }, h("label", { for: "ev-reason" }, "Reason"), reason),
    h("div", { class: "table-wrap" }, h("table", null, h("thead", null, h("tr", null, h("th", null, "Criterion"), h("th", null, "Passed"), h("th", null, "Reason"))),
      h("tbody", null, rows.map((r) => h("tr", null, h("td", null, r.id, r.critical ? h("div", { class: "sub" }, "critical") : null), h("td", null, r.passed), h("td", null, r.reason))))))), [
    { label: "Cancel" },
    { label: "Save evaluation", primary: true, onClick: async () => {
      try {
        await api.post(`/tasks/${enc(d.task_id)}/evaluations`, { result: result.value, reason: reason.value || null,
          criteria: rows.map((r) => ({ id: r.id, critical: r.critical, passed: r.passed.checked, reason: r.reason.value || (r.passed.checked ? "confirmed by reviewer" : "") })) }, { idempotencyKey: api.newKey() });
        toast("Evaluation saved"); ctx.navigate(location.pathname, { replace: true }); return true;
      } catch (e) { mount(err, fieldErrors(e)); return false; }
    } }]);
}
