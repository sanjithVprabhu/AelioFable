import { h, mount, link, badge, kv, runHref, taskHref, sessionHref, shortId, pageHead, toast, select, table, enc, fieldErrors } from "../dom.js";
import { graphView, fromRunGraph } from "../graph.js";

const SUGGESTIONS = [
  "Recommend wireless headphones under $150",
  "I need a laptop",
  "under $900, lightweight please",
  "Where is order ord_1001?",
  "I want a refund for ord_1002",
  "Find me running shoes under $120",
];
const KEY = "aelio.playground.session";

export async function render(ctx) {
  const { api } = ctx;
  const cat = (await api.get("/playground/catalog", { signal: ctx.signal })).data;
  if (!ctx.isCurrent()) return;
  let session = sessionStorage.getItem(KEY);
  let busy = false;
  let lastRun = null;
  const opts = { strategy: "sequential", customer_id: cat.customers[0], faults: {}, new_task: false, skip_eligibility_check: false };
  const chat = h("div", { class: "chat", role: "log", "aria-live": "polite", "aria-label": "Conversation" });
  const input = h("input", { class: "input", id: "pg-input", placeholder: "Ask the demo shop agent…", maxlength: "2000", autocomplete: "off", "aria-label": "Message" });
  const send = h("button", { class: "btn primary", type: "submit" }, "Send");
  const cancel = h("button", { class: "btn", type: "button", hidden: true, onclick: async () => { if (lastRun) { await api.post(`/playground/runs/${enc(lastRun)}/cancel`, {}); toast("Cancellation requested"); } } }, "Cancel");
  const runPanel = h("div", { class: "card drawer" }, h("h3", null, "Last run"), h("p", { class: "muted" }, "Send a message to see the run, its route and its evidence graph here."));
  const graphBox = h("div");

  function bubble(role, text, extra) { const b = h("div", { class: `bubble ${role}` }, text, extra || null); chat.appendChild(b); chat.scrollTop = chat.scrollHeight; return b; }

  async function submit(text, retry) {
    text = (text ?? input.value).trim();
    if (!text || busy) return;
    busy = true; send.disabled = true; input.value = "";
    const pending = retry ? retry.pending : (bubble("user", text), bubble("agent", "Working…"));
    if (retry) mount(pending, "Retrying the same request…");
    const key = retry ? retry.key : api.newKey();
    const body = retry ? retry.body : { session_id: session, text, ...opts, faults: { ...opts.faults } };
    try {
      const r = await api.post("/playground/messages", body, { idempotencyKey: key });
      if (r.meta && r.meta.operation_id) pending.dataset.operation = r.meta.operation_id;
      const d = r.data;
      session = d.session_id; sessionStorage.setItem(KEY, session);
      lastRun = d.run_id;
      if (d.status === "running") {
        cancel.hidden = false;
        mount(pending, "Still running… ", link(runHref(d.run_id), "open run"));
        await pollRun(d, pending);
      } else showResult(d, pending);
      opts.new_task = false; newTaskBox.checked = false;
    } catch (e) {
      const transient = !e.status || e.status >= 500 || e.retryable || e.code === "operation_timeout";
      mount(pending, h("span", { style: { color: "var(--red)" } }, `Error: ${e.message}`), e.requestId ? h("div", { class: "meta" }, `Request ${e.requestId}`) : null,
        transient ? h("div", { class: "row", style: { marginTop: "6px" } }, h("button", { class: "btn small", "data-testid": "pg-retry", onclick: () => submit(text, { key, body, pending }) }, "Retry"),
          h("span", { class: "meta" }, "Retries reuse the same request key, so the message is processed at most once.")) : null);
    } finally { busy = false; send.disabled = false; input.focus(); }
  }

  async function pollRun(d, pending) {
    for (let i = 0; i < 60 && ctx.isCurrent(); i++) {
      await new Promise((res) => setTimeout(res, 1000));
      const s = (await api.get(`/playground/runs/${enc(d.run_id)}`)).data;
      if (s.response) { cancel.hidden = true; return showResult(s.response, pending); }
      if (s.persisted_status && !["running"].includes(s.persisted_status)) { cancel.hidden = true; mount(pending, `Run ${s.persisted_status}. `, link(runHref(d.run_id), "open run")); return; }
    }
  }

  function executionRows(d) {
    if (!d.execution_id) return [];
    const b = d.budget || {};
    const lim = b.limits || {};
    const p = d.pending;
    return [["Workflow execution", h("span", null, h("code", { class: "id" }, shortId(d.execution_id)), ` · ${(d.execution_state || "").replace(/_/g, " ")} · revision ${d.execution_revision ?? "—"}`)],
      p ? ["Waiting for", h("span", { "data-testid": "pending-fields" }, (p.fields || []).join(", "))] : null,
      p && p.expires_ns ? ["Clarification expiry", h("span", { "data-testid": "clarification-expiry", title: "How long the question stays open. Waiting does not use the active deadline." }, new Date(p.expires_ns / 1e6).toLocaleString())] : null,
      lim.active_ms ? ["Active deadline", h("span", { "data-testid": "active-deadline", title: "Active execution time only; it pauses while waiting for your answer." }, `${b.active_ms ?? 0} of ${lim.active_ms} ms used`)] : null,
      d.resumed_at ? ["Resumed at", h("code", null, d.resumed_at)] : null];
  }

  function showResult(d, pending) {
    cancel.hidden = true;
    if (d.field_errors) {
      mount(pending, h("div", { "data-testid": "clarification-errors" }, "That doesn't answer the open question yet: ",
        Object.entries(d.field_errors).map(([f, m]) => h("div", null, h("strong", null, f), ` — ${m}`))),
        h("div", { class: "links" }, badge("waiting input", "amber"), link(taskHref(d.task_id), "task")));
      mount(runPanel, h("h3", null, "Waiting task"), kv([["Task", link(taskHref(d.task_id), shortId(d.task_id), { class: "id" })], ...executionRows(d)].filter(Boolean)));
      return;
    }
    mount(pending, d.answer_text || h("em", null, `(${d.status}${d.reason ? ": " + d.reason : ""})`),
      h("div", { class: "links" }, badge(d.status), d.continued_task ? badge("continued task", "blue") : null, d.mode ? badge(d.mode.replace(/_/g, " "), d.mode === "controlled_workflow" ? "green" : d.mode === "fallback" ? "amber" : "neutral") : null,
        link(runHref(d.run_id), "run"), link(taskHref(d.task_id), "task"), link(sessionHref(d.session_id), "session")));
    mount(runPanel, h("h3", null, "Last run"),
      kv([["Run", link(runHref(d.run_id), shortId(d.run_id), { class: "id" })], ["Task", h("span", null, link(taskHref(d.task_id), shortId(d.task_id), { class: "id" }), d.continued_task ? ` (message ${d.run_seq})` : "")],
        ["Family", d.family], ["Status", badge(d.status)], ["Route", d.route ? `${d.route.route}${d.route.reason ? " · " + d.route.reason : ""}` : d.mode || "agent"],
        d.workflow_id ? ["Workflow", `${d.workflow_id} v${d.workflow_version}`] : null, d.fallback_reason ? ["Fallback", d.fallback_reason] : null,
        ["Model calls", String(d.model_calls ?? "—")], ["Tool attempts", String(d.tool_attempts ?? "—")], d.blocked ? ["Blocked calls", String(d.blocked)] : null,
        ...executionRows(d), d.previous_execution ? ["Earlier question", `closed: ${d.previous_execution.reason}`] : null,
        ["Data", badge("fixture")], d.export_failures ? ["Telemetry export failures", String(d.export_failures)] : null].filter(Boolean)),
      d.idempotent_replay ? h("p", { class: "meta" }, "Replayed from an earlier identical request.") : null);
    loadGraph(d.run_id);
  }

  async function loadGraph(runId) {
    mount(graphBox, h("div", { class: "loading" }, "Assembling evidence graph…"));
    for (let i = 0; i < 8 && ctx.isCurrent(); i++) {
      try {
        const g = (await api.get(`/runs/${enc(runId)}/graph`)).data;
        if (g.graph && g.graph.completeness !== "incomplete" || i === 7) {
          mount(graphBox, h("p", { class: "meta clamp", title: g.graph.preview || null }, g.graph.preview || ""), graphView(fromRunGraph(g.graph), { title: "Last run graph" }).el);
          return;
        }
      } catch (e) { if (e.status !== 404) { mount(graphBox, fieldErrors(e)); return; } }
      await new Promise((res) => setTimeout(res, 400));
    }
  }

  const form = h("form", { class: "composer", onsubmit: (e) => { e.preventDefault(); submit(); } }, input, send, cancel);
  const newTaskBox = h("input", { type: "checkbox", id: "pg-new", onchange: (e) => (opts.new_task = e.target.checked) });
  const faultBoxes = cat.faults.map((f) => h("label", { class: "row", style: { gap: "6px" } }, h("input", { type: "checkbox", onchange: (e) => (opts.faults[f] = e.target.checked) }), f.replace(/_/g, " ")));
  const controls = h("section", { class: "card stack" }, h("h3", null, "Run options"),
    h("div", { class: "field" }, h("label", { for: "pg-strategy" }, "Agent strategy"), select(cat.strategies, opts.strategy, (v) => (opts.strategy = v), { id: "pg-strategy" }),
      h("span", { class: "meta" }, "Different strategies produce different execution variants for the same request.")),
    h("div", { class: "field" }, h("label", { for: "pg-customer" }, "Customer"), select(cat.customers, opts.customer_id, (v) => (opts.customer_id = v), { id: "pg-customer" })),
    h("label", { class: "row", style: { gap: "6px" } }, newTaskBox, h("span", { style: { flex: "1" } }, "Start a new task with the next message")),
    h("fieldset", { style: { border: "1px solid var(--line)", borderRadius: "8px", padding: "8px 10px" } }, h("legend", { class: "meta" }, "Inject a fault into the next run"), faultBoxes),
    h("label", { class: "row", style: { gap: "6px" } }, h("input", { type: "checkbox", onchange: (e) => (opts.skip_eligibility_check = e.target.checked) }), h("span", { style: { flex: "1" } }, "Refund: skip eligibility check (tests the policy gate)")),
    h("div", { class: "row" }, h("button", { class: "btn small", type: "button", onclick: () => { session = null; sessionStorage.removeItem(KEY); mount(chat); toast("New session"); } }, "New session"),
      session ? link(sessionHref(session), "Current session") : null));
  const chips = h("div", { class: "chips", style: { marginBottom: "8px" } }, SUGGESTIONS.map((s) => h("button", { class: "chip", type: "button", onclick: () => submit(s) }, s)));
  const catalog = h("details", { class: "card section" }, h("summary", null, `Synthetic catalog (${cat.products.length} products · ${cat.catalog_version})`),
    table([{ key: "name", label: "Product" }, { key: "category", label: "Category" }, { key: "price", label: "Price", num: true, render: (p) => `$${p.price}` }, { key: "in_stock", label: "Stock", render: (p) => (p.in_stock ? "in stock" : badge("out", "amber")) }], cat.products, { caption: "Fixture catalog" }));

  mount(ctx.root,
    pageHead("Playground", "Talk to the deterministic demo shop agent. Every message is traced, assembled into an evidence graph and evaluated — the same path real telemetry takes."),
    h("div", { class: "notice", style: { marginBottom: "12px" } }, cat.note + " · fixture model, no API key, no external calls. Refunds only change the sandbox world."),
    h("div", { class: "split" },
      h("div", { class: "stack" }, h("section", { class: "card" }, chips, chat, form), graphBox),
      h("div", { class: "stack" }, runPanel, controls)),
    catalog);
  if (session) bubble("agent", h("span", { class: "muted" }, "Continuing your previous session. Start a new session from Run options."));
  input.focus();
}
