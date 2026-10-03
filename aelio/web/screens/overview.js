import { h, mount, metricCard, metricCell, table, link, badge, evalBadge, familyHref, runHref, fmtAgo, fmtTime, shortId, pageHead, emptyState, toast, progressBar, errorState } from "../dom.js";
import { liveRefresh, scopeQuery } from "./common.js";

export async function render(ctx) {
  const { api } = ctx;
  async function load() {
    const [ov, cfg] = [await api.get("/overview", { query: scopeQuery(ctx), signal: ctx.signal }), api.getConfig()];
    if (!ctx.isCurrent()) return;
    draw(ov.data, ov.meta, cfg);
  }

  function draw(d, meta, cfg) {
    const s = d.scope;
    const benchStatus = h("div");
    const head = pageHead("Overview", "What your agents did, how often tasks were judged correct, and what it cost — with the evidence behind each number.",
      [s.runs && cfg && cfg.demo ? benchmarkButton(benchStatus, "btn") : null,
       h("a", { class: "btn", href: "/app/playground", "data-link": "" }, "Open playground"),
       h("a", { class: "btn", href: "/app/runs", "data-link": "" }, "Browse runs")]);
    if (!s.runs) {
      mount(ctx.root, head, onboarding(cfg));
      return;
    }
    const q = d.quality;
    const banner = s.fixture_data
      ? h("div", { class: "notice", role: "note" }, "Showing fixture data from the deterministic demo agent. Token counts and cost use a fixture price table; quality comes from a deterministic evaluator. This is not production evidence.")
      : null;
    const cards = h("div", { class: "grid cols-4" },
      metricCard("Task pass rate", q.task_pass_rate, `${q.passed} of ${q.evaluated_tasks} evaluated tasks${q.task_pass_rate.status === "fixture" ? " · fixture" : ""}`),
      metricCard("Evaluation coverage", q.evaluation_coverage, `${q.evaluated_tasks} of ${s.terminal_tasks} finished tasks evaluated`),
      metricCard("Cost per task (median)", d.cost_per_task),
      metricCard("Latency p95", d.latency.p95, `median ${d.latency.median.value === null ? "unknown" : Math.round(d.latency.median.value) + " ms"} · ${d.latency.p95.reason || `n=${d.latency.p95.measured_n}`}`),
      metricCard("Tasks", { value: s.tasks, unit: "count" }, `${s.terminal_tasks} finished · ${s.runs} runs`),
      metricCard("Runs completed", d.runs.completion, "lifecycle completion — not business success"),
      metricCard("Tokens", d.tokens),
      metricCard("Model calls per run", d.model_calls_per_run, "median"));
    const fams = h("section", { class: "card section" }, h("h2", null, "Task families"),
      table([
        { key: "name", label: "Family", render: (r) => h("div", null, link(familyHref(r.family_id), r.name), h("div", { class: "sub" }, r.unclassified ? "needs assignment" : `v${r.version}`)) },
        { key: "tasks", label: "Tasks", num: true },
        { key: "share", label: "Share", num: true, render: (r) => metricCell(r.share_of_tasks, { noFixture: true }) },
        { key: "variants", label: "Variants", num: true },
        { key: "pass", label: "Pass rate", num: true, render: (r) => metricCell(r.pass_rate) },
        { key: "cov", label: "Evaluated", num: true, render: (r) => metricCell(r.evaluation_coverage) },
        { key: "last", label: "Last activity", render: (r) => fmtAgo(r.last_activity_ns) },
      ], d.families, { caption: "Task families", rowKey: (r) => r.family_id }));
    const dq = d.data_quality;
    const dqItems = [
      ["Incomplete runs", dq.incomplete_runs, "runs whose evidence graph is missing pieces"],
      ...Object.entries(dq.reasons || {}).map(([k, v]) => [k.replace(/_/g, " "), v, "affected runs"]),
      ["Unclassified tasks", dq.unclassified_tasks, "need a family assignment"],
      ["Failed batches", dq.failed_batches, "telemetry batches that could not be processed"],
      ["Changed duplicate events", dq.event_conflicts, "same event id, different payload"],
    ];
    const quality = h("section", { class: "card" }, h("h2", null, "Data quality"),
      h("ul", { class: "stack", style: { listStyle: "none", padding: 0, margin: 0, gap: "6px" } },
        dqItems.map(([k, v, why]) => h("li", { class: "row", style: { justifyContent: "space-between" } },
          h("span", { title: why }, k), v ? badge(String(v), "amber") : badge("0", "green")))),
      dq.incomplete_runs ? h("p", { class: "meta" }, link("/app/runs?completeness=incomplete", "Review incomplete runs")) : null,
      dq.unclassified_tasks ? h("p", { class: "meta" }, link("/app/families/unclassified", "Assign unclassified tasks")) : null);
    const c = d.control;
    const control = h("section", { class: "card" }, h("h2", null, "Control"),
      c.activations.length
        ? h("ul", null, c.activations.map((a) => h("li", null, link(`/app/workflows/${encodeURIComponent(a.workflow_id)}`, `${a.workflow_id} v${a.version}`), ` · ${a.percentage}% · `, badge(a.status))))
        : h("p", { class: "muted" }, "No workflow is active; every task uses the agent."),
      h("p", { class: "meta" }, "Policies: ", Object.entries(c.policies || {}).map(([m, n]) => `${n} ${m}`).join(", ") || "none"),
      Object.keys(c.gate_decisions || {}).length ? h("p", { class: "meta" }, "Gate decisions: ", Object.entries(c.gate_decisions).map(([k, n]) => `${n} ${k.replace("_", " ")}`).join(", ")) : null);
    const recent = h("section", { class: "card section flush" }, h("div", { style: { padding: "16px 16px 0" } }, h("h2", null, "Recent runs")),
      table([
        { key: "run", label: "Run", render: (r) => link(runHref(r.run_id), shortId(r.run_id), { class: "id" }) },
        { key: "family_id", label: "Family", render: (r) => r.family_id || h("span", { class: "muted" }, "unclassified") },
        { key: "status", label: "Status", render: (r) => badge(r.status) },
        { key: "evaluation", label: "Outcome", render: (r) => evalBadge(r.evaluation) },
        { key: "model_calls", label: "Model calls", num: true },
        { key: "completeness", label: "Evidence", render: (r) => badge(r.completeness) },
        { key: "start_ns", label: "Started", render: (r) => fmtTime(r.start_ns) },
      ], d.recent_runs, { caption: "Recent runs", rowKey: (r) => r.run_id }));
    mount(ctx.root, head, benchStatus, banner, h("div", { class: "section" }, cards),
      h("div", { class: "grid cols-2 section" }, quality, control), fams, recent,
      h("p", { class: "meta section" }, `Snapshot ${meta.snapshot_id} · generated ${meta.generated_at} · pricing ${meta.pricing} · evaluator ${meta.evaluator}`));
  }

  function onboarding(cfg) {
    const status = h("div");
    const runDemo = benchmarkButton(status, "btn primary");
    return h("div", { class: "stack" },
      emptyState("No telemetry yet", "Choose how to bring data in. Nothing is uploaded anywhere; all data stays in this workspace."),
      h("div", { class: "grid cols-3" },
        h("div", { class: "card" }, h("h2", null, "Try the demo"), h("p", { class: "muted" }, "Runs the deterministic shop agent over a scenario set using a fixture model. Data is clearly labelled as fixture."),
          cfg && cfg.demo ? runDemo : h("p", { class: "meta" }, "Start with --demo to enable the demo agent."), status),
        h("div", { class: "card" }, h("h2", null, "Connect an agent"), h("p", { class: "muted" }, "Point any OpenTelemetry exporter at this server's OTLP/HTTP endpoint."),
          h("code", null, cfg ? cfg.otlp_endpoint : "/v1/traces"), h("p", null, h("a", { class: "btn", href: "/app/connections", "data-link": "" }, "Connection guide"))),
        h("div", { class: "card" }, h("h2", null, "Import a file"), h("p", { class: "muted" }, "Upload an OTLP JSON export. Imports are idempotent and run as a background job."),
          h("a", { class: "btn", href: "/app/connections#import", "data-link": "" }, "Import OTLP"))));
  }

  function benchmarkButton(status, cls) {
    const runDemo = h("button", { class: cls, onclick: async () => {
      runDemo.disabled = true;
      try {
        const j = await api.post("/demo/benchmark", { split: "development" }, { idempotencyKey: api.newKey() });
        mount(status, h("p", null, "Running the demo benchmark (fixture model, no API key needed)…"), progressBar(0, 1));
        const poll = setInterval(async () => {
          try {
            const jj = (await api.get(`/jobs/${j.data.job_id}`)).data;
            mount(status, h("p", null, `Benchmark ${jj.status}: ${jj.progress.done || 0} of ${jj.progress.total || "?"} tasks`), progressBar(jj.progress.done || 0, jj.progress.total || 1));
            if (!["pending", "running"].includes(jj.status)) { clearInterval(poll); if (jj.status === "succeeded") load(); else { runDemo.disabled = false; toast(`Benchmark ${jj.status}`, "error"); } }
          } catch (err) { clearInterval(poll); mount(status, errorState(err)); runDemo.disabled = false; }
        }, 800);
        ctx.onCleanup(() => clearInterval(poll));
      } catch (err) { runDemo.disabled = false; mount(status, errorState(err)); }
    } }, "Run the demo benchmark");
    return runDemo;
  }

  await load();
  liveRefresh(ctx, load, { auto: true });
}
