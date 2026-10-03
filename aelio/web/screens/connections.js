import { h, mount, table, link, badge, kv, runHref, fmtAgo, fmtTime, pageHead, toast, fieldErrors, codeBlock, dialog } from "../dom.js";
import { liveRefresh } from "./common.js";

export async function render(ctx) {
  const { api } = ctx;
  const cfg = api.getConfig();
  const out = h("div");
  const testOut = h("div");
  const importOut = h("div");
  async function load() {
    const r = await api.get("/connections", { signal: ctx.signal });
    if (!ctx.isCurrent()) return;
    const d = r.data;
    mount(out,
      h("section", { class: "card flush" }, h("div", { style: { padding: "16px 16px 0" } }, h("h2", null, "Sources")),
        table([
          { key: "name", label: "Source", render: (s) => h("div", null, h("strong", null, s.name), h("div", { class: "sub" }, `${s.kind} · namespace ${s.namespace}`)) },
          { key: "status", label: "Status", render: (s) => badge(s.status) },
          { key: "last", label: "Last data", render: (s) => fmtAgo(s.last_committed_ns) },
          { key: "batches", label: "Batches", num: true, render: (s) => h("span", null, `${s.committed}/${s.batches}`, s.failed ? h("div", { class: "sub", style: { color: "var(--red)" } }, `${s.failed} failed`) : null) },
          { key: "events", label: "Events", num: true }, { key: "duplicates", label: "Duplicates", num: true }, { key: "runs", label: "Runs", num: true },
          { key: "caps", label: "Missing capabilities", render: (s) => (s.missing_capabilities.length ? h("ul", { style: { margin: 0, paddingLeft: "16px" } }, s.missing_capabilities.map((c) => h("li", null, h("code", null, c.field), ` in ${c.missing_in_runs} runs — ${c.effect}`))) : h("span", { class: "muted" }, "none")) },
        ], d.sources, { caption: "Telemetry sources" })),
      d.failed_batches.length ? h("section", { class: "card section" }, h("h2", null, "Failed batches"), table([
        { key: "received_ns", label: "Received", render: (b) => fmtTime(b.received_ns) }, { key: "signal", label: "Signal" },
        { key: "error", label: "Error" }, { key: "batch_key", label: "Batch", render: (b) => h("span", { class: "id" }, b.batch_key.slice(0, 16)) }], d.failed_batches, { caption: "Failed batches" })) : null,
      h("section", { class: "card section" }, h("h2", null, "Intake"), kv([["Retention profile", d.retention_profile], ["In flight", `${d.ingest.inflight} of ${d.ingest.max_inflight}`],
        ["Rejected (overload)", String(d.ingest.rejected_overload)], ["Parts", String(d.ingest.parts)], ["Events", String(d.ingest.events)]])),
      d.imports.length ? h("section", { class: "card section" }, h("h2", null, "Imports"), table([
        { key: "import_id", label: "Import", render: (i) => h("span", { class: "id" }, i.import_id) }, { key: "status", label: "Status", render: (i) => badge(i.status === "committed" ? "succeeded" : i.status) },
        { key: "report", label: "Result", render: (i) => { try { const rep = JSON.parse(i.report || "{}"); return rep.error ? h("span", { style: { color: "var(--red)" } }, rep.error) : `${rep.documents ?? 0} documents · ${(rep.runs || []).length} runs`; } catch { return "—"; } } },
        { key: "created_ns", label: "When", render: (i) => fmtTime(i.created_ns) }], d.imports, { caption: "Imports" })) : null);
  }
  const testBtn = h("button", { class: "btn primary", onclick: async () => {
    testBtn.disabled = true;
    try {
      const r = (await api.post("/connections/test", {})).data;
      mount(testOut, h("div", { class: r.committed ? "notice info" : "err-summary" }, r.detail, r.run_id ? h("span", null, " · ", link(runHref(r.run_id), "open the test run")) : null));
      load();
    } catch (e) { mount(testOut, fieldErrors(e)); } finally { testBtn.disabled = false; }
  } }, "Send test trace");
  const tokenBtn = h("button", { class: "btn", onclick: async () => {
    const ok = await dialog("Reveal intake token", h("p", null, "The token is shown once here and the reveal is recorded in the audit log. Rotating invalidates the old token for exporters that use it."),
      [{ label: "Cancel", value: null }, { label: "Rotate", value: "rotate" }, { label: "Reveal", primary: true, value: "reveal" }]);
    if (!ok) return;
    try {
      const r = (await api.post(`/connections/token${ok === "rotate" ? "?rotate=true" : ""}`, {})).data;
      mount(testOut, h("div", { class: "notice info" }, `${r.rotated ? "New token" : "Token"}: `, h("code", null, r.token || "(none set — rotate to create one)"),
        h("div", { class: "meta" }, "Send as Authorization: Bearer <token>. Requiring the token is controlled by the intake.require_token setting.")));
    } catch (e) { mount(testOut, fieldErrors(e)); }
  } }, "Intake token…");
  const file = h("input", { type: "file", id: "imp-file", accept: ".json,.jsonl,application/json" });
  const importBtn = h("button", { class: "btn", onclick: async () => {
    if (!file.files[0]) { toast("Choose an OTLP JSON file first", "error"); return; }
    const fd = new FormData(); fd.append("file", file.files[0]);
    try {
      const r = (await api.request("POST", "/imports", { body: fd, idempotencyKey: api.newKey() })).data;
      mount(importOut, h("div", { class: "notice info" }, r.duplicate ? `Already imported (${r.import_id}); nothing changed.` : `Import ${r.import_id} queued as job ${r.job.job_id}.`));
      setTimeout(load, 1500);
    } catch (e) { mount(importOut, fieldErrors(e)); }
  } }, "Import");
  const endpoint = cfg ? cfg.otlp_endpoint : `${location.origin}/v1/traces`;
  const base = endpoint.replace(/\/v1\/traces$/, "");
  mount(ctx.root,
    pageHead("Connections", "Bring telemetry in over OTLP/HTTP from any OpenTelemetry SDK, or import exported files. Data stays in this workspace."),
    h("div", { class: "grid cols-2" },
      h("section", { class: "card" }, h("h2", null, "Connect an agent"),
        h("p", null, "Point your OpenTelemetry exporter at this server:"),
        codeBlock(`OTEL_EXPORTER_OTLP_ENDPOINT=${base}\nOTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf   # or http/json`),
        h("p", { class: "meta" }, "Accepted: POST /v1/traces, /v1/logs, /v1/metrics with protobuf or JSON (gzip ok). Standard GenAI spans work; add aelio.task_id, aelio.run_id, aelio.tool_batch_id and aelio.consumes for exact strategy graphs."),
        h("details", null, h("summary", null, "Python example (OpenTelemetry SDK)"), codeBlock(
`from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint="${endpoint}")))
trace.set_tracer_provider(provider)
tracer = trace.get_tracer("my-agent")

with tracer.start_as_current_span("invoke_agent shop", attributes={
        "gen_ai.operation.name": "invoke_agent", "aelio.task_id": task_id,
        "aelio.run_id": run_id, "aelio.session_id": session_id}):
    ...  # model and tool spans as children`)),
        h("div", { class: "row section" }, testBtn, tokenBtn), testOut),
      h("section", { class: "card", "data-testid": "integration-caps" }, h("h2", null, "What each integration can do"),
        table([
          { key: "name", label: "Integration" }, { key: "cap", label: "Capability", render: (r) => badge(r.cap, r.cap === "observe only" ? "neutral" : "green") },
          { key: "detail", label: "Detail" }],
        [{ name: "OTLP intake / file import", cap: "observe only", detail: "Records what an external agent did after it happened. Policies can be previewed on this history but cannot block it." },
          { name: "MCP gate (aelio-gate)", cap: "observe or enforce", detail: "Sits in front of an MCP server. Observe passes every tool through unchanged; enforce blocks a call before the upstream sees it. Decisions stay in the gate's store." },
          { name: "Platform runtime", cap: "execute and enforce", detail: "Workflows, the playground and demo agents dispatch tools here, with policies checked and receipts recorded for every call." },
          { name: "Content search", cap: cfg && cfg.semantic_search ? "lexical and semantic" : "lexical", detail: cfg && cfg.semantic_search ? "Semantic indexing is available; build it from Settings → Search." : "Semantic indexing needs an embedding provider key in the server environment; Settings → Search explains what is missing." }],
        { caption: "Integration capabilities" })),
      h("section", { class: "card", id: "import" }, h("h2", null, "Import a file"),
        h("p", { class: "muted" }, "OTLP JSON export (one document or JSON lines), up to 16 MiB. Re-importing the same file is a no-op."),
        h("div", { class: "row" }, h("label", { for: "imp-file", class: "sr" }, "OTLP file"), file, importBtn), importOut)),
    h("div", { class: "section" }, out));
  await load();
  liveRefresh(ctx, load, { auto: true, types: ["runs.updated", "job.status"] });
}
