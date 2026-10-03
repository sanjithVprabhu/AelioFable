// Workflow editor: one draft definition drives the forms, the graph and the YAML.
// The server parses YAML, validates unsaved drafts and lists the references
// available at each node (POST /workflows/check); capabilities come from
// GET /workflow-capabilities so the forms never hardcode node types or tools.
import { h, mount, badge, toast, fieldErrors, enc, dialog, codeBlock } from "../dom.js";
import { graphView } from "../graph.js";
import { fromWorkflow } from "./workflow.js";

const clone = (x) => JSON.parse(JSON.stringify(x));
const TARGET_KINDS = new Set(["target", "join"]);

export async function editor(ctx, w, body, wid) {
  const { api } = ctx;
  const caps = (await api.get("/workflow-capabilities", { signal: ctx.signal })).data;
  if (!ctx.isCurrent()) return;
  const types = Object.fromEntries(caps.node_types.map((t) => [t.type, t]));
  const editable = w.status === "draft";
  const storeKey = `aelio.wfdraft.${wid}@${w.version}`;
  let restored = false;
  let draft = clone(w.definition);
  try {
    const saved = JSON.parse(sessionStorage.getItem(storeKey) || "null");
    if (saved && saved.revision === w.revision && saved.draft) { draft = saved.draft; restored = true; }
  } catch { /* unreadable session copy: start from the saved version */ }
  let dirty = restored;
  let selected = null;
  let check = null;
  let yamlError = null;
  let yamlEditing = false;
  let checkTimer = null, yamlTimer = null, seq = 0;

  const status = h("span", { class: "meta", id: "wf-status", role: "status" });
  const errBox = h("div", { id: "wf-errors" });
  const graphBox = h("div", { class: "card flush wf-graph" });
  const listBox = h("nav", { class: "card stack wf-list", "aria-label": "Workflow nodes", id: "wf-node-list" });
  const panel = h("section", { class: "card stack wf-panel", id: "wf-panel", "aria-live": "polite" });
  const yaml = h("textarea", { id: "wf-yaml", class: "mono", style: { minHeight: "380px" }, spellcheck: "false", "aria-label": "Workflow YAML", "aria-describedby": "wf-yaml-state" });
  const yamlState = h("div", { id: "wf-yaml-state", class: "meta" });
  const saveBtn = h("button", { class: "btn primary", id: "wf-save", onclick: () => save() }, editable ? "Save draft" : "Save as new draft");
  const saveWhy = h("span", { class: "meta", id: "wf-save-why" });
  const validateBtn = h("button", { class: "btn", id: "wf-validate", onclick: () => validateSaved() }, "Validate saved version");
  const conflictBox = h("div");

  yaml.addEventListener("focus", () => (yamlEditing = true));
  yaml.addEventListener("blur", () => (yamlEditing = false));
  yaml.addEventListener("input", () => {
    clearTimeout(yamlTimer);
    yamlState.textContent = "Checking YAML…";
    status.dataset.state = "checking";
    yamlTimer = setTimeout(() => applyYaml(yaml.value), 450);
  });

  const addType = h("select", { class: "input", id: "wf-add-type", "aria-label": "New node type" }, caps.node_types.map((t) => h("option", { value: t.type }, t.type)));
  const addId = h("input", { class: "input", id: "wf-add-id", placeholder: "node id", "aria-label": "New node id", style: { width: "140px" } });
  const addBtn = h("button", { class: "btn", id: "wf-add", onclick: () => addNode(addType.value, addId.value.trim()) }, "Add node");

  mount(body,
    h("p", { class: "meta" }, editable ? "Editing the draft in place. Saving clears its validation." : `v${w.version} is ${w.status} and immutable — saving creates a new draft version.`),
    restored ? h("div", { class: "notice info", style: { marginBottom: "8px" } }, "Restored unsaved edits from this browser session. ",
      h("button", { class: "btn small", onclick: () => { sessionStorage.removeItem(storeKey); ctx.navigate(location.pathname + location.search, { replace: true }); } }, "Discard them")) : null,
    conflictBox,
    h("div", { class: "row", style: { marginBottom: "8px" } }, saveBtn, validateBtn, h("span", { class: "grow" }), addType, addId, addBtn),
    h("div", { class: "row", style: { marginBottom: "8px" } }, status, saveWhy),
    errBox,
    h("div", { class: "wf-editor" }, graphBox, listBox, panel),
    h("section", { class: "card stack section" }, h("h3", null, "YAML"),
      h("p", { class: "meta" }, "The same draft as the forms. Valid YAML updates the forms; invalid YAML keeps the last valid draft and is never saved."),
      yaml, yamlState,
      h("div", { class: "row" }, h("button", { class: "btn small", id: "wf-yaml-revert", onclick: () => { yamlError = null; yaml.value = check ? check.yaml : yaml.value; renderAll(); } }, "Revert YAML to the current draft"))));

  // --- draft sync ----------------------------------------------------------------------
  function commit() {
    dirty = true;
    try { sessionStorage.setItem(storeKey, JSON.stringify({ revision: w.revision, draft })); } catch { /* storage full: edits stay in memory */ }
    scheduleCheck();
    renderAll();
  }
  function scheduleCheck(now) {
    status.dataset.state = "checking";
    clearTimeout(checkTimer);
    checkTimer = setTimeout(runCheck, now ? 0 : 200);
  }
  async function runCheck() {
    const my = ++seq;
    try {
      const r = (await api.post("/workflows/check", { definition: draft })).data;
      if (my !== seq || !ctx.isCurrent()) return;
      check = r;
      if (!yamlEditing && !yamlError) yaml.value = r.yaml;
      status.dataset.state = "checked";
      renderAll();
    } catch (e) { if (ctx.isCurrent()) mount(errBox, fieldErrors(e)); }
  }
  async function applyYaml(text) {
    const my = ++seq;
    try {
      const r = (await api.post("/workflows/check", { yaml: text })).data;
      if (my !== seq || !ctx.isCurrent()) return;
      yamlError = null;
      draft = r.definition; check = r; dirty = true;
      try { sessionStorage.setItem(storeKey, JSON.stringify({ revision: w.revision, draft })); } catch { /* memory only */ }
      if (selected && !(draft.nodes || {})[selected]) selected = null;
      status.dataset.state = "checked";
      renderAll();
    } catch (e) {
      if (my !== seq || !ctx.isCurrent()) return;
      yamlError = e.message;
      status.dataset.state = "checked";
      renderAll();
    }
  }

  // --- rendering ---------------------------------------------------------------------
  function renderAll() {
    const active = document.activeElement && document.activeElement.id;
    const valid = check && check.validation;
    const errs = (valid && valid.errors) || [];
    const warns = (valid && valid.warnings) || [];
    status.textContent = `${dirty ? "Unsaved changes" : "No unsaved changes"} · ${valid ? (valid.valid ? "draft passes validation" : `${errs.length} validation problem${errs.length === 1 ? "" : "s"}`) : "checking…"}${check ? ` · content ${check.content_hash}` : ""}`;
    const why = yamlError ? "Fix or revert the YAML before saving." : !dirty ? "Nothing to save." : "";
    saveBtn.disabled = !!why; saveWhy.textContent = why;
    validateBtn.disabled = dirty;
    validateBtn.title = dirty ? "Save first: validation applies to the saved content, not unsaved edits." : "Validate the saved content";
    yamlState.textContent = yamlError ? `YAML not applied: ${yamlError}` : "YAML matches the draft.";
    yamlState.className = yamlError ? "err" : "meta";
    mount(errBox, errs.length ? h("div", { class: "err-summary", role: "alert", style: { marginBottom: "8px" } }, h("strong", null, `${errs.length} problems in this draft`),
      h("ul", null, errs.map((e) => h("li", null, h("button", { class: "linkish", onclick: () => focusField(e.node, e.field) }, e.node || "workflow"), ` · ${e.field || ""}: ${e.message}`)))) : null,
    warns.length ? h("div", { class: "notice", style: { marginBottom: "8px" } }, h("strong", null, "Preserved fields without effect: "), warns.map((x) => `${x.node || "workflow"}.${x.field}`).join(", ")) : null);
    renderList();
    renderGraph(errs);
    renderPanel(errs);
    if (active) { const el = document.getElementById(active); if (el && el !== document.activeElement) el.focus(); }
  }

  function renderList() {
    const ids = Object.keys(draft.nodes || {});
    const item = (id, label, sub) => h("button", { class: `wf-item${selected === id ? " on" : ""}`, id: `wf-item-${id || "workflow"}`, "aria-current": selected === id ? "true" : null,
      onclick: () => select(id), onkeydown: (ev) => navKey(ev, id) }, h("strong", null, label), sub ? h("span", { class: "sub" }, sub) : null);
    mount(listBox, h("h3", null, "Nodes"), item(null, "Workflow settings", "contract, limits, eligibility"),
      ids.map((id) => item(id, id, `${(draft.nodes[id] || {}).type || "?"}${id === draft.start ? " · start" : ""}`)));
  }
  function navKey(ev, id) {
    if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
    ev.preventDefault();
    const order = [null, ...Object.keys(draft.nodes || {})];
    const i = order.indexOf(id) + (ev.key === "ArrowDown" ? 1 : -1);
    if (i < 0 || i >= order.length) return;
    select(order[i]);
    const el = document.getElementById(`wf-item-${order[i] || "workflow"}`);
    if (el) el.focus();
  }

  let gv = null, syncing = false;
  function renderGraph(errs) {
    gv = graphView(fromWorkflow(draft, errs), { title: "Draft graph", onSelectNode: (n) => { if (!syncing) select(n.id); } });
    mount(graphBox, gv.el);
    if (selected) { syncing = true; gv.select(selected); syncing = false; }
  }
  function select(id) {
    selected = id;
    renderList();
    if (gv && id) { syncing = true; gv.select(id); syncing = false; }
    renderPanel(((check && check.validation) || {}).errors || []);
  }
  function focusField(node, field) {
    select(node && (draft.nodes || {})[node] ? node : null);
    const key = String(field || "").split(".")[0].split("[")[0];
    const el = panel.querySelector(`[data-field="${key}"] input, [data-field="${key}"] select, [data-field="${key}"] textarea, [data-field="${key}"] button`);
    if (el) el.focus();
  }

  // --- properties panel ---------------------------------------------------------------
  function renderPanel(errs) {
    if (!selected) return mount(panel, workflowForm(errs));
    const n = draft.nodes[selected];
    if (!n) return mount(panel, h("p", { class: "muted" }, "Select a node."));
    const mine = errs.filter((e) => e.node === selected);
    const reason = unsafe(n);
    mount(panel,
      h("div", { class: "row" }, h("h3", { style: { margin: 0 } }, selected), badge(n.type || "unknown", "neutral"), selected === draft.start ? badge("start", "blue") : null),
      types[n.type] ? h("p", { class: "meta" }, types[n.type].help) : null,
      nodeActions(selected),
      reason ? h("div", { class: "notice", role: "note" }, h("strong", null, "Edit this node in YAML. "), reason, " The form will not rewrite it, so nothing is lost.")
        : types[n.type].fields.map((f) => fieldRow(selected, n, f, mine)),
      unknownFields(n, types[n.type] ? types[n.type].fields.map((f) => f.name) : []),
      mine.filter((e) => !types[n.type] || !types[n.type].fields.some((f) => f.name === String(e.field || "").split(".")[0])).map((e) => h("div", { class: "err" }, `${e.field || "node"}: ${e.message}`)));
  }

  function unsafe(n) {
    if (!n || typeof n !== "object" || Array.isArray(n)) return "This node is not a mapping.";
    if (!types[n.type]) return `Unknown node type ${JSON.stringify(n.type)}.`;
    for (const k of ["arguments", "inputs"]) {
      const m = n[k];
      if (m === undefined) continue;
      if (typeof m !== "object" || Array.isArray(m) || m === null) return `${k} is not a mapping.`;
      for (const [a, v] of Object.entries(m)) if (!isBinding(v)) return `${k}.${a} is neither {ref} nor {value}.`;
    }
    for (const k of ["input", "result"]) if (n[k] !== undefined && !isBinding(n[k])) return `${k} is neither {ref} nor {value}.`;
    if (n.type === "branch" && n.condition !== undefined && !condShape(n.condition)) return "The condition uses a shape the builder cannot show.";
    if (n.retry !== undefined && (typeof n.retry !== "object" || Object.keys(n.retry).some((k) => k !== "max"))) return "retry has keys the form does not support.";
    for (const k of ["branches", "requires", "fields"]) if (n[k] !== undefined && !Array.isArray(n[k])) return `${k} is not a list.`;
    return null;
  }
  const isBinding = (v) => v && typeof v === "object" && !Array.isArray(v) && ((Object.keys(v).length === 1 && "ref" in v && typeof v.ref === "string") || (Object.keys(v).length === 1 && "value" in v));
  function condShape(c) {
    if (!c || typeof c !== "object" || Array.isArray(c)) return false;
    if (Array.isArray(c.all) || Array.isArray(c.any)) return Object.keys(c).length === 1 && (c.all || c.any).every(condShape);
    if ("not" in c) return Object.keys(c).length === 1 && condShape(c.not);
    return Object.keys(c).every((k) => ["fact", "op", "value"].includes(k));
  }

  function unknownFields(obj, known) {
    const extra = Object.keys(obj).filter((k) => k !== "type" && !known.includes(k));
    if (!extra.length) return null;
    return h("div", { class: "notice", "data-unknown": extra.join(",") }, h("strong", null, "Unsupported fields (read-only): "),
      "these are preserved exactly but have no effect. Change or remove them in YAML.",
      extra.map((k) => h("div", null, h("code", null, k), codeBlock(obj[k]))));
  }

  function nodeActions(id) {
    const rn = h("input", { class: "input", id: "wf-rename", value: id, "aria-label": "Rename node", style: { width: "140px" } });
    return h("div", { class: "row" },
      rn, h("button", { class: "btn small", id: "wf-rename-btn", onclick: () => rename(id, rn.value.trim()) }, "Rename"),
      h("button", { class: "btn small", id: "wf-set-start", disabled: draft.start === id, onclick: () => { draft.start = id; commit(); } }, draft.start === id ? "Start node" : "Set as start"),
      h("button", { class: "btn small danger", id: "wf-delete", onclick: () => remove(id) }, "Delete"));
  }

  function fieldRow(id, n, f, errs) {
    const label = f.name.replace(/_/g, " ") + (f.required ? " *" : "");
    const fid = `f-${f.name}`;
    const errsHere = errs.filter((e) => String(e.field || "").split(".")[0].split("[")[0] === f.name);
    const set = (v) => { if (v === undefined || v === "") delete n[f.name]; else n[f.name] = v; commit(); };
    let ctl;
    const refs = (check && check.references && check.references[id]) || [];
    switch (f.kind) {
      case "tool": ctl = sel(fid, caps.tools.map((t) => [t.name, `${t.name}${t.side_effect ? " (writes)" : ""}`]), n.tool, (v) => { n.tool = v; commit(); }, true); break;
      case "arguments": ctl = argumentsEditor(id, n, refs, errsHere); break;
      case "bindings": ctl = bindingsEditor(id, n, refs); break;
      case "retry": {
        const spec = caps.tools.find((t) => t.name === n.tool);
        const max = (n.retry && n.retry.max) || 0;
        ctl = h("div", null, sel(fid, caps.retry_max.map((r) => [String(r), String(r)]), String(max), (v) => { n.retry = { max: Number(v) }; commit(); }, true),
          spec && spec.side_effect ? h("div", { class: "meta" }, "Side-effecting tool: automatic retries are never allowed; use 0.") : h("div", { class: "meta" }, "0 disables retries. Retries are node policy, never back edges."));
        break;
      }
      case "timeout": ctl = h("div", null, num(fid, n.timeout_ms, (v) => set(v), 1), h("div", { class: "meta" }, `Optional; at most limits.deadline_ms (${(draft.limits || {}).deadline_ms ?? "unset"} ms). Blank uses the tool or provider default.`)); break;
      case "target": ctl = sel(fid, targetsFor(id), n[f.name] || "", (v) => set(v || undefined), f.required); break;
      case "join": ctl = sel(fid, Object.keys(draft.nodes).filter((k) => draft.nodes[k].type === "join").map((k) => [k, k]), n.join || "", (v) => set(v || undefined), true); break;
      case "prompt": ctl = sel(fid, caps.prompts.map((p) => [p.version, `${p.version} → ${p.output_schema}`]), n.prompt_version, (v) => { n.prompt_version = v; commit(); }, true); break;
      case "output_schema": ctl = sel(fid, caps.output_schemas.map((s) => [s, s]), n.output_schema, (v) => { n.output_schema = v; commit(); }, true); break;
      case "evaluator": ctl = h("div", null, sel(fid, caps.evaluators.map((e) => [e.version, e.version]), n.evaluator, (v) => { n.evaluator = v; commit(); }, true),
        h("div", { class: "meta" }, (caps.evaluators.find((e) => e.version === n.evaluator) || caps.evaluators[0]).unknown)); break;
      case "adapter": ctl = h("div", null, sel(fid, caps.adapters.map((a) => [a.name, a.name]), n.adapter, (v) => { n.adapter = v; commit(); }, true),
        h("div", { class: "meta" }, (caps.adapters.find((a) => a.name === n.adapter) || caps.adapters[0]).budget)); break;
      case "ref": ctl = bindingCtl(fid, n[f.name], refs, (v) => { n[f.name] = v; commit(); }); break;
      case "condition": ctl = condBuilder(n.condition || { all: [] }, (c) => { n.condition = c; commit(); }, fid); break;
      case "branches": ctl = listEditor(fid, n.branches || [], Object.keys(draft.nodes).filter((k) => k !== id && caps.parallel_branch_types.includes(draft.nodes[k].type)), (v) => { n.branches = v; commit(); }, "branch start node"); break;
      case "requires": ctl = listEditor(fid, n.requires || [], Object.keys(draft.nodes).filter((k) => k !== id), (v) => { n.requires = v; commit(); }, "required predecessor"); break;
      case "input_fields": {
        const props = ((caps.input_schemas[draft.input_schema] || {}).properties) || {};
        const have = new Set(n.fields || []);
        ctl = h("fieldset", { class: "stack", id: fid }, h("legend", { class: "sr" }, "Requested fields"), Object.entries(props).map(([k, s]) =>
          h("label", { class: "row" }, h("input", { type: "checkbox", checked: have.has(k), onchange: (ev) => { const next = new Set(n.fields || []); ev.target.checked ? next.add(k) : next.delete(k); n.fields = Object.keys(props).filter((p) => next.has(p)); commit(); } }),
            h("span", null, k), h("span", { class: "meta" }, [].concat(s.type).join(" | ")))),
        h("div", { class: "meta" }, `Answers are validated against ${draft.input_schema}; the task expires after limits.clarification_expiry_s or the workspace default.`));
        break;
      }
      case "text": ctl = txt(fid, n[f.name] || "", (v) => set(v || undefined)); break;
      case "bool": ctl = h("label", { class: "row" }, h("input", { type: "checkbox", id: fid, checked: !!n[f.name], onchange: (ev) => { n[f.name] = ev.target.checked; commit(); } }),
        h("span", { class: "meta" }, f.name === "transfer_completed_results" ? "Pass completed step outputs to the fallback agent (retained, scrubbed bindings only)" : "")); break;
      default: ctl = codeBlock(n[f.name]);
    }
    return h("div", { class: "field", "data-field": f.name }, h("label", { for: fid }, label), ctl,
      errsHere.map((e) => h("div", { class: "err", role: "alert" }, `${e.field}: ${e.message}`)));
  }

  function targetsFor(id) { return Object.keys(draft.nodes).filter((k) => k !== id).map((k) => [k, `${k} (${draft.nodes[k].type})`]); }

  function argumentsEditor(id, n, refs) {
    const spec = caps.tools.find((t) => t.name === n.tool);
    if (!spec) return h("div", { class: "meta" }, "Choose a registry tool to see its arguments.");
    const props = spec.input_schema.properties || {};
    const req = new Set(spec.input_schema.required || []);
    n.arguments = n.arguments || {};
    const rows = Object.entries(props).map(([k, s]) => h("div", { class: "wf-bind", "data-arg": k },
      h("div", null, h("code", null, k), req.has(k) ? " *" : "", h("span", { class: "meta" }, ` ${[].concat(s.type || "any").join(" | ")}`)),
      bindingCtl(`arg-${k}`, n.arguments[k], refs, (v) => { if (v === undefined) delete n.arguments[k]; else n.arguments[k] = v; commit(); }, !req.has(k))));
    const extra = Object.keys(n.arguments).filter((k) => !(k in props)).map((k) => h("div", { class: "wf-bind err" }, h("code", null, k), ` is not an argument of ${spec.name}. `,
      h("button", { class: "btn small", onclick: () => { delete n.arguments[k]; commit(); } }, "Remove")));
    return h("div", { class: "stack", id: `f-arguments` }, rows, extra,
      h("div", { class: "meta" }, `Output: ${Object.keys((spec.output_schema || {}).properties || {}).join(", ") || spec.output_schema.type || "object"}${spec.side_effect ? ` · writes ${spec.writes.join(", ") || "state"}${spec.idempotent ? " (idempotent)" : ""}` : " · read-only"}`));
  }

  function bindingsEditor(id, n, refs) {
    n.inputs = n.inputs || {};
    const name = h("input", { class: "input", id: "bind-new", placeholder: "input name", "aria-label": "New model input name", style: { width: "120px" } });
    return h("div", { class: "stack", id: "f-inputs" },
      Object.entries(n.inputs).map(([k, v]) => h("div", { class: "wf-bind", "data-input": k }, h("code", null, k),
        bindingCtl(`in-${k}`, v, refs, (nv) => { if (nv === undefined) delete n.inputs[k]; else n.inputs[k] = nv; commit(); }, true))),
      h("div", { class: "row" }, name, h("button", { class: "btn small", id: "bind-add", onclick: () => { const k = name.value.trim(); if (!k || n.inputs[k]) return; n.inputs[k] = { ref: "input" }; commit(); } }, "Add input")));
  }

  // Typed reference picker or literal JSON. Only references available at this node are offered.
  function bindingCtl(fid, value, refs, onChange, optional) {
    const mode = !value ? "unset" : "value" in value ? "literal" : "ref";
    const modes = [["ref", "Reference"], ["literal", "Literal"]];
    if (optional || mode === "unset") modes.unshift(["unset", optional ? "Not set" : "Choose…"]);
    const modeSel = sel(`${fid}-mode`, modes, mode, (m) => onChange(m === "unset" ? undefined : m === "ref" ? { ref: refs[0] || "input" } : { value: null }), true);
    let inner = null;
    if (mode === "ref") {
      const opts = refs.map((r) => [r, r]);
      const bad = value.ref && !refs.includes(value.ref);
      if (bad) opts.unshift([value.ref, `${value.ref} (not available here)`]);
      inner = h("div", null, sel(fid, opts, value.ref, (r) => onChange({ ref: r }), true),
        bad ? h("div", { class: "err" }, "This output has not definitely succeeded on every path here (for example a sibling branch before its join).") : null);
    } else if (mode === "literal") {
      const ta = h("input", { class: "input mono", id: fid, value: JSON.stringify(value.value), "aria-label": "Literal JSON value" });
      const err = h("div", { class: "err" });
      ta.addEventListener("change", () => { try { onChange({ value: JSON.parse(ta.value) }); } catch { err.textContent = "Not valid JSON: use \"text\", 3, true, null, [..] or {..}"; } });
      inner = h("div", null, ta, err);
    }
    return h("div", { class: "row wf-binding" }, modeSel, inner);
  }

  function condBuilder(cond, onChange, fid) {
    const facts = caps.conditions.facts, ops = caps.conditions.operators;
    const root = clone(cond);
    const emit = () => onChange(clone(root));
    function group(c, path, remove) {
      const kind = c.all ? "all" : c.any ? "any" : c.not ? "not" : null;
      if (!kind) return leaf(c, path, remove);
      const kids = kind === "not" ? [c.not] : c[kind];
      const setKind = (k) => {
        const list = kind === "not" ? [c.not] : c[kind];
        delete c.all; delete c.any; delete c.not;
        if (k === "not") c.not = list[0] || { fact: Object.keys(facts)[0], op: "known", value: true };
        else c[k] = list;
        emit();
      };
      return h("div", { class: "wf-cond", "data-path": path },
        h("div", { class: "row" }, sel(`${fid}${path}-kind`, [["all", "All of"], ["any", "Any of"], ["not", "Not"]], kind, setKind, true),
          kind !== "not" ? h("button", { class: "btn small", id: `${fid}${path}-add`, onclick: () => { c[kind].push({ fact: Object.keys(facts)[0], op: "eq", value: true }); emit(); } }, "Add condition") : null,
          kind !== "not" ? h("button", { class: "btn small", onclick: () => { c[kind].push({ all: [{ fact: Object.keys(facts)[0], op: "eq", value: true }] }); emit(); } }, "Add group") : null,
          remove ? h("button", { class: "btn small", onclick: remove, "aria-label": "Remove group" }, "Remove") : null),
        kids.map((k, i) => group(k, `${path}-${i}`, kind === "not" ? null : () => { c[kind].splice(i, 1); emit(); })));
    }
    function leaf(c, path, remove) {
      const kindOf = facts[c.fact] || "string";
      const valueCtl = () => {
        if (c.op === "known" || kindOf === "boolean" && c.op !== "in") return sel(`${fid}${path}-val`, [["true", "true"], ["false", "false"]], String(c.value === undefined ? true : c.value), (v) => { c.value = v === "true"; emit(); }, true);
        if (c.op === "in") return txt(`${fid}${path}-val`, (c.value || []).join(", "), (v) => { c.value = v.split(",").map((x) => x.trim()).filter(Boolean).map((x) => (kindOf === "number" ? Number(x) : kindOf === "boolean" ? x === "true" : x)); emit(); });
        if (kindOf === "number") return num(`${fid}${path}-val`, c.value, (v) => { c.value = v; emit(); });
        return txt(`${fid}${path}-val`, c.value ?? "", (v) => { c.value = v; emit(); });
      };
      return h("div", { class: "row wf-cond-leaf", "data-path": path },
        sel(`${fid}${path}-fact`, Object.entries(facts).map(([k, t]) => [k, `${k} (${t})`]), c.fact, (v) => { c.fact = v; emit(); }, true),
        sel(`${fid}${path}-op`, ops.map((o) => [o, o]), c.op, (v) => { c.op = v; if (v === "in") c.value = []; else if (v === "known") c.value = true; emit(); }, true),
        valueCtl(),
        remove ? h("button", { class: "btn small", onclick: remove, "aria-label": "Remove condition" }, "×") : null);
    }
    return h("div", { class: "stack", id: fid }, group(root, "", null), h("div", { class: "meta" }, caps.conditions.truth));
  }

  function workflowForm(errs) {
    const top = errs.filter((e) => !e.node);
    const err = (field) => top.filter((e) => String(e.field || "").split(".")[0] === field).map((e) => h("div", { class: "err", role: "alert" }, `${e.field}: ${e.message}`));
    const row = (field, label, ctl) => h("div", { class: "field", "data-field": field }, h("label", { for: `wf-${field}` }, label), ctl, err(field));
    const lim = draft.limits = draft.limits || {};
    const fam = draft.family = draft.family || {};
    const compat = draft.compatibility = draft.compatibility || {};
    const known = ["schema_version", "id", "version", "name", "family", "input_schema", "output_schema", "compatibility", "eligibility", "limits", "start", "nodes", "unresolved", "source", "description"];
    return h("div", { class: "stack" }, h("h3", { style: { margin: 0 } }, "Workflow settings"),
      row("name", "Name", txt("wf-name", draft.name || "", (v) => { draft.name = v; commit(); })),
      row("family", "Family id / version", h("div", { class: "row" }, txt("wf-family", fam.id || "", (v) => { fam.id = v; commit(); }),
        num("wf-family-version", fam.version, (v) => { fam.version = v; commit(); }, 1))),
      row("input_schema", "Input schema", sel("wf-input_schema", Object.keys(caps.input_schemas).map((s) => [s, s]), draft.input_schema, (v) => { draft.input_schema = v; commit(); }, true)),
      row("output_schema", "Output schema", sel("wf-output_schema", caps.output_schemas.map((s) => [s, s]), draft.output_schema, (v) => { draft.output_schema = v; commit(); }, true)),
      row("compatibility", "Tool schema compatibility", h("div", { class: "row" }, h("code", null, compat.tool_schema_version || "unset"),
        compat.tool_schema_version !== caps.tool_schema_version ? h("button", { class: "btn small", id: "wf-compat", onclick: () => { compat.tool_schema_version = caps.tool_schema_version; commit(); } }, `Use deployed ${caps.tool_schema_version}`) : h("span", { class: "meta" }, "matches the deployed registry"))),
      row("start", "Start node", sel("wf-start", Object.keys(draft.nodes || {}).map((k) => [k, k]), draft.start, (v) => { draft.start = v; commit(); }, true)),
      row("limits", "Limits", h("div", { class: "grid cols-2" }, Object.entries(caps.limits.fields).map(([k, min]) =>
        h("div", { class: "field" }, h("label", { for: `lim-${k}` }, k.replace(/_/g, " ")), num(`lim-${k}`, lim[k], (v) => { if (v === undefined) delete lim[k]; else lim[k] = v; commit(); }, min))),
        h("div", { class: "field" }, h("label", { for: "lim-clarification_expiry_s" }, "clarification expiry s (optional)"),
          num("lim-clarification_expiry_s", lim.clarification_expiry_s, (v) => { if (v === undefined) delete lim.clarification_expiry_s; else lim.clarification_expiry_s = v; commit(); }, caps.limits.clarification_expiry_s[0])))),
      row("eligibility", "Eligibility at task entry", condShape(draft.eligibility || {}) ? condBuilder(draft.eligibility || { all: [] }, (c) => { draft.eligibility = c; commit(); }, "wf-elig")
        : h("div", { class: "notice" }, "This eligibility condition can only be edited in YAML.")),
      draft.unresolved && draft.unresolved.length ? h("div", { class: "notice" }, h("strong", null, "Unresolved requirements: "),
        h("ul", null, draft.unresolved.map((u, i) => h("li", null, `${u.node || ""} ${u.field || ""}: ${u.message} `,
          h("button", { class: "btn small", onclick: () => { draft.unresolved.splice(i, 1); if (!draft.unresolved.length) delete draft.unresolved; commit(); } }, "Mark resolved"))))) : null,
      unknownFields(draft, known));
  }

  // --- structural edits ---------------------------------------------------------------
  function skeleton(type) {
    const fb = Object.keys(draft.nodes || {}).find((k) => draft.nodes[k].type === "fallback");
    const s = {
      tool: { type, tool: caps.tools[0].name, arguments: {}, retry: { max: 0 }, ...(fb ? { on_error: fb } : {}) },
      model: { type, prompt_version: caps.prompts[0].version, output_schema: caps.output_schemas[0], inputs: {}, ...(fb ? { on_error: fb } : {}) },
      branch: { type, condition: { all: [{ fact: Object.keys(caps.conditions.facts)[0], op: "eq", value: true }] } },
      parallel: { type, branches: [] }, join: { type, requires: [] },
      validate: { type, evaluator: caps.evaluators[0].version, input: { ref: "input" } },
      wait_input: { type, fields: [] }, finish: { type, result: { ref: "input" } },
      fallback: { type, adapter: caps.adapters[0].name, transfer_completed_results: false },
    };
    return s[type] || { type };
  }
  function addNode(type, id) {
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(id)) return toast("Node ids are letters, digits and underscores, starting with a letter", "error");
    draft.nodes = draft.nodes || {};
    if (draft.nodes[id]) return toast(`A node named ${id} already exists`, "error");
    draft.nodes[id] = skeleton(type);
    if (!draft.start) draft.start = id;
    addId.value = "";
    selected = id;
    commit();
  }
  async function impactOf(id) { return (await api.post("/workflows/check/impact", { definition: draft, node: id })).data; }
  const impactList = (items) => items.length ? h("ul", null, items.map((i) => h("li", null, `${i.node || "workflow"} · ${i.field}${i.ref ? ` (${i.ref})` : ""}`))) : h("p", { class: "meta" }, "Nothing else refers to this node.");
  async function rename(id, to) {
    if (to === id) return;
    if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(to) || draft.nodes[to]) return toast(draft.nodes[to] ? `${to} already exists` : "Invalid node id", "error");
    status.dataset.state = "checking";
    const items = await impactOf(id);
    const ok = await dialog(`Rename ${id} to ${to}`, h("div", null, h("p", null, "These references will be updated to the new name:"), impactList(items)),
      [{ label: "Cancel", value: false }, { label: "Rename", primary: true, value: true }]);
    if (!ok) { status.dataset.state = "checked"; return; }
    const nodes = {};
    for (const [k, n] of Object.entries(draft.nodes)) nodes[k === id ? to : k] = renameIn(n, id, to);
    draft.nodes = nodes;
    if (draft.start === id) draft.start = to;
    selected = to;
    commit();
  }
  function renameIn(n, from, to) {
    const out = clone(n);
    for (const f of ["next", "on_error", "on_pass", "on_fail", "on_true", "on_false", "on_unknown", "resume", "join"]) if (out[f] === from) out[f] = to;
    for (const f of ["branches", "requires"]) if (Array.isArray(out[f])) out[f] = out[f].map((x) => (x === from ? to : x));
    const walk = (o) => {
      if (Array.isArray(o)) return o.forEach(walk);
      if (!o || typeof o !== "object") return;
      if (Object.keys(o).length === 1 && o.ref === `nodes.${from}.output`) o.ref = `nodes.${to}.output`;
      else Object.values(o).forEach(walk);
    };
    walk(out);
    return out;
  }
  async function remove(id) {
    status.dataset.state = "checking";
    const items = await impactOf(id);
    const ok = await dialog(`Delete ${id}`, h("div", null,
      items.length ? h("p", null, "These references will be left pointing at the missing node and will show as validation errors until you change them:") : null, impactList(items)),
      [{ label: "Cancel", value: false }, { label: "Delete", danger: true, value: true }]);
    if (!ok) { status.dataset.state = "checked"; return; }
    delete draft.nodes[id];
    selected = null;
    commit();
  }

  // --- save / validate -----------------------------------------------------------------
  async function save(expected) {
    if (yamlError) return;
    saveBtn.disabled = true;
    mount(conflictBox);
    try {
      const rev = expected !== undefined ? expected : (editable ? w.revision : null);
      const res = (await api.patch(`/workflows/${enc(wid)}`, { definition: draft, expected_revision: rev })).data;
      sessionStorage.removeItem(storeKey);
      dirty = false;
      toast(editable ? `Draft saved · content ${res.content_hash}` : `Saved as new draft v${res.version}`);
      ctx.navigate(`/app/workflows/${enc(wid)}?version=${res.version}&tab=edit`, { replace: true });
    } catch (e) {
      saveBtn.disabled = false;
      if (e.code === "revision_conflict") {
        mount(conflictBox, h("div", { class: "err-summary", role: "alert", id: "wf-conflict", style: { marginBottom: "8px" } },
          h("strong", null, "Someone else saved this draft since you opened it."),
          h("p", null, "Your edits are still here and in this browser session. Choose how to continue:"),
          h("div", { class: "row" },
            h("button", { class: "btn", id: "wf-conflict-reload", onclick: () => { sessionStorage.removeItem(storeKey); ctx.navigate(location.pathname + location.search, { replace: true }); } }, "Discard mine and load theirs"),
            h("button", { class: "btn danger", id: "wf-conflict-overwrite", onclick: async () => {
              const latest = (await api.get(`/workflows/${enc(wid)}`, { query: { version: w.version } })).data;
              save(latest.revision);
            } }, "Replace theirs with mine"))));
      } else mount(conflictBox, fieldErrors(e));
    }
  }
  async function validateSaved() {
    validateBtn.disabled = true;
    try {
      const v = (await api.post(`/workflows/${enc(wid)}/validate?version=${w.version}`, {})).data;
      toast(v.valid ? `Saved content ${v.content_hash} is valid` : `${v.errors.length} validation errors`, v.valid ? "" : "error");
      ctx.navigate(`/app/workflows/${enc(wid)}?version=${w.version}&tab=edit`, { replace: true });
    } catch (e) { mount(conflictBox, fieldErrors(e)); validateBtn.disabled = false; }
  }

  // --- small controls ------------------------------------------------------------------
  function sel(id, options, value, onChange, required) {
    const opts = required ? options : [["", "(none)"], ...options];
    if (value && !opts.some(([v]) => v === value)) opts.unshift([value, `${value} (missing)`]);
    if (!value && required) opts.unshift(["", "Choose…"]);
    const s = h("select", { class: "input", id }, opts.map(([v, l]) => h("option", { value: v, selected: v === (value ?? "") }, l)));
    s.addEventListener("change", () => onChange(s.value));
    return s;
  }
  function num(id, value, onChange, min = 0) {
    const i = h("input", { class: "input", type: "number", id, min: String(min), value: value ?? "" });
    i.addEventListener("change", () => onChange(i.value === "" ? undefined : Math.trunc(Number(i.value))));
    return i;
  }
  function txt(id, value, onChange) {
    const i = h("input", { class: "input", id, value });
    i.addEventListener("change", () => onChange(i.value));
    return i;
  }
  function listEditor(id, items, choices, onChange, what) {
    const add = sel(`${id}-add`, choices.filter((c) => !items.includes(c)).map((c) => [c, c]), "", (v) => { if (v) onChange([...items, v]); }, false);
    add.setAttribute("aria-label", `Add ${what}`);
    return h("div", { class: "stack", id }, items.map((x, i) => h("div", { class: "row" }, h("code", null, x),
      h("button", { class: "btn small", "aria-label": `Remove ${x}`, onclick: () => onChange(items.filter((_, j) => j !== i)) }, "Remove"))), add);
  }

  yaml.value = w.yaml;
  renderAll();
  scheduleCheck(true);
}
