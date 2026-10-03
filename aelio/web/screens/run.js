import { h, mount, table, link, metricCard, badge, evalBadge, kv, tabs, codeBlock, runHref, taskHref, sessionHref, familyHref, variantHref, workflowHref, shortId, fmtTime, fmtValue, pageHead, select, enc, emptyState } from "../dom.js";
import { graphView, fromRunGraph } from "../graph.js";
import { liveRefresh } from "./common.js";
import { nodeStates, receiptTable } from "./task.js";

export async function render(ctx) {
  const { api } = ctx;
  const rid = ctx.params[0];
  const rev = ctx.query.get("revision");
  const sid = ctx.query.get("snapshot");
  const r = await api.get(`/runs/${enc(rid)}`, { query: sid ? { snapshot: sid } : { revision: rev }, signal: ctx.signal });
  if (!ctx.isCurrent()) return;
  const d = r.data, g = d.graph || { nodes: [], edges: [] };
  ctx.setTitle(`Run ${shortId(rid)}`);
  const inspector = h("div", { class: "card drawer", "aria-live": "polite" });
  const idle = () => mount(inspector, h("h3", null, "Inspector"), h("p", { class: "muted" }, "Select an operation in the graph, timeline or table to see its details."),
    h("p", { class: "meta" }, "Keyboard: Tab into the graph, arrows pan, + / − zoom, 0 fits, Enter selects a focused node."));
  idle();
  const byId = new Map(g.nodes.map((n) => [n.id, n]));
  const decisions = d.gate_decisions || [];
  let timelineRows = [];
  const gv = graphView(fromRunGraph(g), { title: "Run evidence graph", onSelectNode: (n) => { inspect(n); ctx.setQuery({ op: n.id }); }, onSelectEdge: (e) => inspectEdge(e),
    cacheKey: `${rid}@${d.shown_revision}`, focus: ctx.query.get("op") });

  function inspect(n) {
    for (const row of timelineRows) row.classList.toggle("selected", row.dataset.id === n.id);
    const dec = decisions.filter((x) => x.tool === n.name && (n.kind === "tool" || n.kind === "gate"));
    const incoming = g.edges.filter((e) => e.dst === n.id && e.type !== "contains");
    const outgoing = g.edges.filter((e) => e.src === n.id && e.type !== "contains");
    const name = (id) => { const x = byId.get(id); return x ? (x.kind === "model" ? "LLM" : x.name || x.kind) : shortId(id); };
    mount(inspector,
      h("h3", null, n.kind === "model" ? "Model turn" : n.kind === "tool" ? `Tool · ${n.name}` : `${n.kind} · ${n.name || ""}`),
      h("div", { class: "row", style: { marginBottom: "8px" } }, badge(n.status || "unknown"), n.attempt > 1 ? badge(`attempt ${n.attempt}`, "amber") : null,
        n.gate_verdict ? badge(n.gate_verdict) : null, n.workflow_node ? badge(`node ${n.workflow_node}`, "blue") : null),
      kv([["Operation", h("span", { class: "id" }, n.id)], ["Duration", n.duration_ms != null ? fmtValue(n.duration_ms, "ms") : "unknown"],
        ["Started", fmtTime(n.start_ns)],
        n.kind === "model" ? ["Tokens", n.input_tokens == null && n.output_tokens == null ? "not reported" : `${n.input_tokens ?? "?"} in / ${n.output_tokens ?? "?"} out (${n.usage_source || "reported"})`] : null,
        n.model ? ["Model", `${n.provider || ""} ${n.model}`] : null,
        n.tool_batch_id ? ["Tool batch", h("span", { class: "id" }, shortId(n.tool_batch_id))] : null,
        n.error ? ["Error", h("span", { style: { color: "var(--red)" } }, n.error)] : null,
        n.business_error ? ["Business error", n.business_error] : null,
        n.resource ? ["Resource", n.resource] : null,
        ["Content", n.content_availability ? n.content_availability.replace(/_/g, " ") : "—"]]),
      incoming.length ? h("div", { class: "section" }, h("h3", null, "Inputs from"), h("ul", null, incoming.map((e) => h("li", null, `${name(e.src)} — ${e.type} (${e.provenance}${e.reason ? ", " + e.reason : ""})`)))) : null,
      outgoing.length ? h("div", null, h("h3", null, "Leads to"), h("ul", null, outgoing.map((e) => h("li", null, `${name(e.dst)} — ${e.type} (${e.provenance})`)))) : null,
      n.arguments ? h("div", { class: "section" }, h("h3", null, "Arguments (retained per policy)"), codeBlock(n.arguments)) : null,
      n.content ? h("div", { class: "section" }, h("h3", null, "Content"), codeBlock(n.content)) : null,
      dec.length ? h("div", { class: "section" }, h("h3", null, "Gate decisions"), dec.map((x) => h("p", null, badge(x.verdict), ` ${x.policy_id || ""} — ${x.reason || ""}`))) : null);
  }
  function inspectEdge(e) {
    const a = byId.get(e.src), b = byId.get(e.dst);
    mount(inspector, h("h3", null, "Connection"),
      kv([["From", a ? a.label : e.src], ["To", b ? b.label : e.dst], ["Types", (e.types || [e.type]).join(", ")], ["Provenance", e.provenance], ["Evidence", (e.items || [e]).map((x) => x.reason).filter(Boolean).join(", ") || "—"]]),
      h("p", { class: "meta" }, e.provenance === "declared" ? "Declared by the instrumentation (IDs on the spans)." : e.provenance === "observed" ? "Observed ordering only — not a declared dependency." : "Inferred by matching; treat as a hypothesis."));
  }

  const timeline = () => {
    const nodes = g.nodes.filter((n) => n.start_ns).sort((a, b) => a.start_ns - b.start_ns);
    if (!nodes.length) return emptyState("No timed operations");
    const t0 = Math.min(...nodes.map((n) => n.start_ns)), t1 = Math.max(...nodes.map((n) => n.end_ns || n.start_ns));
    const span = Math.max(1, t1 - t0);
    timelineRows = nodes.map((n) => {
      const left = ((n.start_ns - t0) / span) * 100, width = Math.max(0.4, (((n.end_ns || n.start_ns) - n.start_ns) / span) * 100);
      const row = h("div", { class: "tl-row", role: "button", tabindex: "0", "data-id": n.id, "aria-label": `${n.kind} ${n.name}, ${n.duration_ms != null ? n.duration_ms.toFixed(1) + " ms" : ""}`,
        onclick: () => { gv.select(n.id); }, onkeydown: (e) => { if (e.key === "Enter") gv.select(n.id); } },
        h("span", { class: "mono" }, n.kind === "model" ? "LLM" : n.name || n.kind),
        h("div", { class: "tl-bar" }, h("span", { class: [n.kind === "model" && "model", n.status === "error" && "err"], style: { left: left + "%", width: width + "%" } })),
        h("span", { class: "num meta" }, n.duration_ms != null ? fmtValue(n.duration_ms, "ms") : "—"));
      return row;
    });
    return h("div", { class: "timeline" }, h("p", { class: "meta" }, `Wall-clock span ${fmtValue(span / 1e6, "ms")}. Bars overlap when operations ran concurrently.`), timelineRows);
  };

  const evals = d.evaluations || [];
  const outcome = h("div", { class: "grid cols-2" },
    h("section", { class: "card" }, h("h3", null, "Result"),
      d.result ? h("div", null, d.result.answer_text ? h("p", { style: { whiteSpace: "pre-wrap" } }, d.result.answer_text) : null, codeBlock(d.result)) : h("p", { class: "muted" }, "No structured result recorded.")),
    h("section", { class: "card" }, h("h3", null, "Evaluation"),
      evals.length ? evals.map((e) => h("div", { class: "stack", style: { marginBottom: "12px", opacity: e.superseded_by ? 0.55 : 1 } },
        h("div", { class: "row" }, badge(e.result), h("span", { class: "meta" }, `${e.contract || `${e.evaluator_id} v${e.evaluator_version}`} · ${e.source_type}${e.superseded_by ? " · superseded" : ""}`)),
        e.coverage ? h("div", { class: "row meta", "data-testid": "coverage" },
          h("span", null, "Structured claims "), badge(e.structured || "unknown"),
          h("span", null, " · Visible answer "), badge(e.coverage.status || "unknown"),
          h("span", null, ` — ${e.coverage.reason || ""}`)) : null,
        h("p", null, e.reason),
        table([{ key: "id", label: "Criterion" }, { key: "passed", label: "Result", render: (c) => badge(c.passed ? "pass" : "fail") },
          { key: "critical", label: "Critical", render: (c) => (c.critical ? "yes" : "no") }, { key: "reason", label: "Reason" }], e.criteria || [], { caption: "Criteria" }),
        e.evidence && e.evidence.length ? h("p", { class: "meta" }, "Evidence: ", e.evidence.join(", ")) : null))
        : h("p", { class: "muted" }, "Not evaluated. ", link(taskHref(d.task_id), "Review the task"), " to add a human evaluation.")));

  const facts = d.entry_facts ? h("section", { class: "card" }, h("h3", null, "Starting conditions"), h("p", { class: "meta" }, `Source: ${d.entry_facts.source} · used for routing and condition filters`),
    kv(Object.entries(d.entry_facts.facts || {}).map(([k, v]) => [k, String(v)])), d.entry_facts.request ? h("div", { class: "section" }, h("h3", null, "Parsed request"), codeBlock(d.entry_facts.request)) : null)
    : h("p", { class: "muted" }, "No starting conditions recorded.");

  const lower = h("div");
  const tabsEl = tabs([{ id: "timeline", label: "Timeline" }, { id: "outcome", label: "Result & evaluation" }, { id: "facts", label: "Starting conditions" }, { id: "receipts", label: `Receipts (${(d.receipts || []).length})` }, { id: "spans", label: "Raw spans" }, { id: "revisions", label: `Revisions (${(d.revisions || []).length})` }], "timeline", showTab);
  async function showTab(id) {
    if (id === "receipts") mount(lower, (d.receipts || []).length ? receiptTable(d.receipts) : emptyState("No dispatch receipts", "Receipts are recorded for tools dispatched by Aelio's runtime or gate. Observed external runs have none."));
    if (id === "timeline") mount(lower, timeline());
    if (id === "outcome") mount(lower, outcome);
    if (id === "facts") mount(lower, facts);
    if (id === "revisions") mount(lower, table([
      { key: "revision", label: "Revision", render: (x) => (x.revision === d.shown_revision ? h("strong", null, `${x.revision} (shown)`) : link(`/app/runs/${enc(rid)}?revision=${x.revision}`, String(x.revision))) },
      { key: "completeness", label: "Evidence", render: (x) => badge(x.completeness) },
      { key: "event_count", label: "Events", num: true },
      { key: "exec_variant", label: "Variant", render: (x) => h("span", { class: "id" }, shortId(x.exec_variant, 12)) },
      { key: "created_ns", label: "Assembled", render: (x) => fmtTime(x.created_ns) },
    ], d.revisions || [], { caption: "Graph revisions" }), h("p", { class: "meta" }, "Late or duplicated telemetry creates a new revision; earlier revisions stay inspectable."));
    if (id === "spans") {
      mount(lower, h("div", { class: "loading" }, "Loading spans…"));
      const s = await api.get(`/runs/${enc(rid)}/spans`);
      mount(lower, table([
        { key: "kind", label: "Kind" }, { key: "name", label: "Name" }, { key: "status", label: "Status", render: (x) => badge(x.status || "unset") },
        { key: "span_id", label: "Span", render: (x) => h("span", { class: "id" }, x.span_id || "—") },
        { key: "parent_span_id", label: "Parent", render: (x) => h("span", { class: "id" }, x.parent_span_id || "—") },
        { key: "identity_source", label: "Identity" }, { key: "usage_source", label: "Usage", render: (x) => x.usage_source || "—" },
        { key: "content_availability", label: "Content" }, { key: "ts_start_ns", label: "Start", render: (x) => fmtTime(x.ts_start_ns) },
      ], s.data, { caption: "Raw canonical events", empty: "No events found in storage for this run." }));
    }
  }

  const revSel = (d.revisions || []).length > 1 ? select(d.revisions.map((x) => [x.revision, `Revision ${x.revision}${x.revision === d.revision ? " (latest)" : ""}`]), d.shown_revision,
    (v) => ctx.navigate(`/app/runs/${enc(rid)}?revision=${v}`, { replace: true }), { "aria-label": "Graph revision" }) : null;

  mount(ctx.root,
    pageHead(`Run ${shortId(rid, 14)}`, g.preview || "",
      [revSel, h("a", { class: "btn", href: `/app/runs?task=${enc(d.task_id)}`, "data-link": "" }, "Other runs of this task")].filter(Boolean),
      [link("/app/runs", "Runs"), d.family_id ? link(familyHref(d.family_id), d.family_id) : h("span", null, "unclassified"), link(taskHref(d.task_id), `task ${shortId(d.task_id)}`), h("span", null, shortId(rid))]),
    h("div", { class: "row meta", style: { marginBottom: "12px" } }, badge(d.status), evalBadge(d.evaluation), badge(d.completeness),
      d.fixture ? badge("fixture") : null, h("span", null, `mode ${d.mode || "unknown"}`),
      d.workflow_id ? link(workflowHref(d.workflow_id), `${d.workflow_id} v${d.workflow_version}`) : null,
      d.fallback_reason ? badge(`fallback: ${d.fallback_reason}`, "amber") : null,
      d.exec_variant ? link(variantHref(d.exec_variant, d.family_id), "execution variant") : null,
      link(sessionHref(d.session_id), "session"), h("span", null, `identity ${d.identity_source}`)),
    d.snapshot ? h("div", { class: "notice info", id: "run-snapshot", style: { marginBottom: "12px" } },
      badge("frozen snapshot", "blue"), " ", h("code", null, d.snapshot.snapshot_id), ` captured ${fmtTime(d.snapshot.captured_ns)} · graph revision ${d.snapshot.historical_revision ?? "—"}`,
      d.snapshot.current && d.snapshot.current.revision !== d.snapshot.historical_revision ? ` (current revision ${d.snapshot.current.revision})` : "",
      ". ", d.snapshot.note, " ", link(runHref(rid), "Open live run")) : null,
    d.execution ? h("div", { class: `notice${["waiting_input", "uncertain", "interrupted", "running"].includes(d.execution.state) ? "" : " info"}`, style: { marginBottom: "12px" }, "data-testid": "execution" },
      h("strong", null, `Workflow execution ${d.execution.state.replace(/_/g, " ")}`), ` · ${d.execution.workflow_id} v${d.execution.workflow_version}`,
      d.execution.resume_node ? ` · resumes at ${d.execution.resume_node}` : "", d.execution.reason ? ` · ${d.execution.reason}` : "",
      ` · ${d.execution.run_count} run${d.execution.run_count === 1 ? "" : "s"} `,
      d.execution.last_run_id && d.execution.last_run_id !== rid ? link(runHref(d.execution.last_run_id), "latest run") : null, " ", link(taskHref(d.task_id), "task timeline"),
      h("div", { style: { marginTop: "6px" } }, nodeStates(d.execution.node_states))) : null,
    d.answer_text_reason ? h("div", { class: "notice", style: { marginBottom: "12px" } }, `Answer text unavailable: ${d.answer_text_reason}`) : null,
    d.completeness !== "complete" && (d.completeness_reasons || []).length ? h("div", { class: "notice", style: { marginBottom: "12px" } }, `Evidence is ${d.completeness}: ${d.completeness_reasons.join(", ")}.`) : null,
    h("div", { class: "grid cols-4" },
      metricCard("Model calls", { value: d.model_calls, unit: "count" }, `${d.tool_attempts} tool attempts${d.blocked_calls ? ` · ${d.blocked_calls} blocked` : ""}`),
      metricCard("Tokens", d.tokens), metricCard("Cost", d.cost), metricCard("Latency", d.latency, d.completion_reason ? `ended: ${d.completion_reason.replace(/_/g, " ")}` : "")),
    h("div", { class: "split section" }, gv.el, inspector),
    h("section", { class: "card section" }, tabsEl, lower));
  showTab("timeline");
  if (!sid) liveRefresh(ctx, () => ctx.navigate(location.pathname + location.search, { replace: true }), { match: (e) => !e.runs || e.runs.includes(rid) });
}
