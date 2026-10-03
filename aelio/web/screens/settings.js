import { h, mount, kv, badge, link, pageHead, toast, fieldErrors, select, table, fmtTime, progressBar, dialog, shortId } from "../dom.js";

const LABELS = {
  "retention.profile": ["Content retention", "redacted keeps structure only; messages keeps prompts and answers; full also keeps tool payloads. Applies to future capture only."],
  "retention.argument_allowlist": ["Retained tool arguments", "Argument names kept under the redacted profile (comma separated)."],
  "execution.max_model_calls": ["Max model calls per run", "Demo agent limit, 1–100."],
  "execution.max_tool_attempts": ["Max tool attempts per run", "Demo agent limit, 1–100."],
  "theme.default": ["Default theme", "Used when the browser has no saved preference."],
  "intake.require_token": ["Require intake token", "When on, /v1/traces, /v1/logs and /v1/metrics need Authorization: Bearer <token> (reveal it on Connections)."],
};

export async function render(ctx) {
  const { api } = ctx;
  const [s, diag, cfg] = [(await api.get("/settings", { signal: ctx.signal })).data, (await api.get("/diagnostics", { signal: ctx.signal })).data, api.getConfig()];
  if (!ctx.isCurrent()) return;
  const err = h("div");
  const rows = Object.entries(s).filter(([, v]) => v.editable).map(([k, v]) => {
    const [label, hint] = LABELS[k] || [k, ""];
    let input;
    if (k === "retention.profile") input = select(["redacted", "messages", "full"], v.value, () => {}, { id: k });
    else if (k === "theme.default") input = select(["system", "light", "dark"], v.value, () => {}, { id: k });
    else if (typeof v.value === "boolean") input = select([["false", "Off"], ["true", "On"]], String(v.value), () => {}, { id: k });
    else if (Array.isArray(v.value)) input = h("input", { class: "input", id: k, value: v.value.join(", "), style: { width: "100%" } });
    else input = h("input", { class: "input", id: k, type: "number", min: "1", max: "100", value: v.value });
    const save = h("button", { class: "btn small", onclick: async () => {
      let value = input.value;
      if (Array.isArray(v.value)) value = value.split(",").map((x) => x.trim()).filter(Boolean);
      else if (typeof v.value === "number") value = Number(value);
      else if (typeof v.value === "boolean") value = value === "true";
      try {
        await api.patch("/settings", { changes: { [k]: value }, expected_revisions: { [k]: v.revision } });
        toast(`${label} saved`); ctx.navigate("/app/settings", { replace: true });
      } catch (e) { mount(err, fieldErrors(e)); }
    } }, "Save");
    return h("div", { class: "field", style: { marginBottom: "14px" } }, h("label", { for: k }, label), h("div", { class: "row" }, input, save), h("span", { class: "meta" }, hint));
  });
  const reindexOut = h("div");
  const reindex = h("button", { class: "btn", onclick: async () => {
    reindex.disabled = true;
    try {
      const j = (await api.post("/maintenance/reindex", {}, { idempotencyKey: api.newKey() })).data;
      const poll = setInterval(async () => {
        const jj = (await api.get(`/jobs/${j.job_id}`)).data;
        mount(reindexOut, h("p", { class: "meta" }, `Reindex ${jj.status}: ${jj.progress.done}/${jj.progress.total}`), progressBar(jj.progress.done, jj.progress.total || 1));
        if (!["pending", "running"].includes(jj.status)) { clearInterval(poll); reindex.disabled = false; }
      }, 700);
      ctx.onCleanup(() => clearInterval(poll));
    } catch (e) { mount(reindexOut, fieldErrors(e)); reindex.disabled = false; }
  } }, "Rebuild derived views");
  const [jobs, audit] = [(await api.get("/jobs")).data, (await api.get("/audit", { query: { limit: 50 } })).data];
  const search = await searchSection(ctx);
  mount(ctx.root,
    pageHead("Settings", "Workspace configuration. Every change is versioned and recorded in the audit log."),
    err,
    h("div", { class: "grid cols-2" },
      h("section", { class: "card" }, h("h2", null, "Capture & limits"), rows),
      h("section", { class: "card" }, h("h2", null, "Workspace"),
        kv([["Path", h("code", null, s["workspace.path"].value)], ["Schema version", String(s["workspace.schema_version"].value)], ["Catalog revision", String(diag.revision)],
          ["Pricing table", s["pricing.table"] ? s["pricing.table"].value : "—"], ["Family index", s["families.index"] ? s["families.index"].value : "—"],
          ["Provider", cfg ? `${cfg.provider.mode} — ${cfg.provider.note}` : "fixture"], ["Paid provider requests", String(diag.provider.paid_requests)],
          ["Version", cfg ? cfg.version : "—"], ["Uptime", `${Math.round(diag.uptime_s)} s`]]),
        h("div", { class: "section" }, h("h3", null, "Maintenance"), h("p", { class: "meta" }, "Re-assembles all runs from stored telemetry. Raw events are never modified."), reindex, reindexOut),
        h("div", { class: "section" }, h("h3", null, "Diagnostics"), kv([["Ingest lag", `${diag.ingest_lag_ms} ms`], ["Failed batches", String(diag.failed_batches)], ["Active jobs", String(diag.active_jobs)],
          ["Recovery on start", JSON.stringify(diag.recovery)]])))),
    search,
    h("section", { class: "card section" }, h("h2", null, "Background jobs"), table([
      { key: "job_id", label: "Job", render: (j) => h("span", { class: "id" }, j.job_id) }, { key: "kind", label: "Kind" }, { key: "status", label: "Status", render: (j) => badge(j.status) },
      { key: "progress", label: "Progress", render: (j) => `${j.progress.done}/${j.progress.total}` }, { key: "created_ns", label: "Created", render: (j) => fmtTime(j.created_ns) },
      { key: "error", label: "Error", render: (j) => j.error || "—" }], jobs.slice(0, 30), { caption: "Background jobs", empty: "No jobs yet" })),
    h("section", { class: "card section" }, h("h2", null, "Audit log"), h("p", { class: "meta" }, "The 50 most recent recorded changes. Full history: GET /api/v1/audit."), table([
      { key: "created_ns", label: "When", render: (a) => fmtTime(a.created_ns) }, { key: "action", label: "Action", render: (a) => h("code", null, a.action) },
      { key: "entity", label: "Entity", render: (a) => h("span", { class: "id" }, `${a.entity_type} ${a.entity_id}`) }, { key: "actor", label: "Actor" },
      { key: "after_ref", label: "Change", render: (a) => a.after_ref ? h("code", { class: "clamp", title: a.after_ref }, a.after_ref) : "—" }], audit, { caption: "Audit log", empty: "No recorded changes yet" })));
}

// Content search: indexing is an explicit operator action; nothing indexes on page load.
async function searchSection(ctx) {
  const { api } = ctx;
  const [backends, indexes] = [(await api.get("/search/backends")).data, (await api.get("/search/indexes")).data];
  const out = h("div");
  const progress = h("div", { id: "search-progress" });
  const start = async (backend, budget) => {
    try {
      const r = (await api.post("/search/indexes", { backend, ...(budget ? { max_texts: budget } : {}) })).data;
      toast(`${backend} index ${r.index.index_id} started`);
      const poll = setInterval(async () => {
        const ix = (await api.get(`/search/indexes/${r.index.index_id}`)).data;
        const j = ix.job_id ? (await api.get(`/jobs/${ix.job_id}`)).data : null;
        mount(progress, h("p", { class: "meta" }, `Index ${ix.index_id} ${ix.status}${j ? ` · job ${j.status} ${j.progress.done}/${j.progress.total}` : ""}${ix.error ? ` · ${ix.error}` : ""}`),
          j ? progressBar(j.progress.done, j.progress.total || 1) : null);
        if (!["building", "pending"].includes(ix.status)) { clearInterval(poll); ctx.navigate("/app/settings", { replace: true }); }
      }, 700);
      ctx.onCleanup(() => clearInterval(poll));
    } catch (e) { mount(progress, fieldErrors(e)); }
  };
  const lex = backends.lexical, sem = backends.semantic;
  const semBudget = h("input", { class: "input", type: "number", min: "1", value: "500", id: "sem-budget", style: { width: "110px" }, "aria-label": "Maximum texts to send" });
  const semBtn = h("button", { class: "btn", id: "search-build-semantic", disabled: !sem.available, onclick: async () => {
    const ok = await dialog("Build a semantic index", h("div", { class: "stack" },
      h("p", null, "Retained, already-scrubbed run text will be sent to the configured embedding provider. This may be billed by the provider."),
      h("p", { class: "meta" }, `At most ${semBudget.value} texts are sent; if more runs qualify, nothing is published.`)),
      [{ label: "Cancel", value: false }, { label: "Send and build", primary: true, value: true }]);
    if (ok) start("semantic", Number(semBudget.value));
  } }, "Build semantic index");
  const q = h("input", { class: "input", id: "search-q", placeholder: "Search retained run content", style: { minWidth: "240px" } });
  const usable = ["lexical", "semantic"].filter((b) => backends[b].published);
  let backend = usable[0] || "lexical";
  const go = async () => {
    try {
      const r = await api.post("/search", { q: q.value, backend, limit: 20 });
      const m = r.meta;
      mount(out, h("p", { class: "meta", id: "search-meta" }, `${m.label} · ${m.state}${m.message ? ` — ${m.message}` : ""} · coverage ${m.coverage.runs_with_retained_content}/${m.coverage.runs} runs retained${m.coverage.runs_redacted_only ? `, ${m.coverage.runs_redacted_only} redacted-only` : ""}${m.query_sent_to_provider ? " · query sent to provider" : ""}`),
        r.data.length ? table([
          { key: "score", label: "Score", num: true, render: (x) => x.score.toFixed(3) },
          { key: "run_id", label: "Run", render: (x) => link(x.links.run, shortId(x.run_id), { class: "id" }) },
          { key: "family_id", label: "Family", render: (x) => x.family_id || "unclassified" },
          { key: "snippet", label: "Snippet", render: (x) => (x.snippet ? h("span", { class: "clamp", title: x.snippet }, x.snippet) : h("span", { class: "muted" }, x.snippet_availability)) },
          { key: "prov", label: "Provenance", render: (x) => h("span", { class: "meta" }, `rev ${x.provenance.run_revision} · ${x.provenance.retention_profile} · ${x.provenance.redaction_version} · ${x.provenance.model}`) },
        ], r.data, { caption: "Search results" }) : null);
    } catch (e) { mount(out, fieldErrors(e)); }
  };
  return h("section", { class: "card section", id: "search-settings" }, h("h2", null, "Content search"),
    h("p", { class: "meta" }, "Off until you build an index. Page views never index or send text anywhere. Similarity is a retrieval hint, never a family assignment or policy fact."),
    h("div", { class: "grid cols-2" },
      h("div", { class: "stack" }, h("h3", null, "Lexical"), h("p", { class: "meta" }, lex.label),
        kv([["Available", lex.available ? "yes (offline, no egress)" : lex.reason], ["Published", lex.published ? `${lex.published.docs} docs · ${fmtTime(lex.published.published_ns)}` : "none"]]),
        h("div", null, h("button", { class: "btn", id: "search-build-lexical", disabled: !lex.available, onclick: () => start("lexical") }, "Build lexical index"))),
      h("div", { class: "stack" }, h("h3", null, "Semantic"), h("p", { class: "meta" }, sem.label),
        kv([["Available", sem.available ? "yes" : h("span", { id: "semantic-why" }, sem.reason || "not configured")], ["Published", sem.published ? `${sem.published.docs} docs · ${sem.published.model}` : "none"]]),
        sem.available ? null : h("p", { class: "meta" }, "To enable: set OPENAI_API_KEY (and optionally AELIO_EMBED_MODEL) in the server environment, restart, then build explicitly here."),
        h("div", { class: "row" }, semBudget, semBtn))),
    progress,
    indexes.length ? table([
      { key: "index_id", label: "Index", render: (x) => h("span", { class: "id" }, x.index_id) }, { key: "backend", label: "Backend" },
      { key: "status", label: "Status", render: (x) => badge(x.status) }, { key: "docs", label: "Docs", num: true },
      { key: "stats", label: "Coverage", render: (x) => (x.stats && x.stats.eligible !== undefined ? `${x.stats.indexed}/${x.stats.eligible} runs${x.stats.skipped_redacted ? ` · ${x.stats.skipped_redacted} redacted-only skipped` : ""}` : "—") },
      { key: "retention_profile", label: "Retention" }, { key: "created_ns", label: "Started", render: (x) => fmtTime(x.created_ns) },
      { key: "error", label: "Error", render: (x) => x.error || "—" }], indexes.slice(0, 10), { caption: "Search indexes" }) : null,
    h("div", { class: "row section" }, q, usable.length > 1 ? select(usable.map((b) => [b, b]), backend, (v) => (backend = v), { "aria-label": "Search backend" }) : h("span", { class: "meta" }, backends[backend].label),
      h("button", { class: "btn primary", id: "search-go", onclick: go }, "Search")),
    out);
}
