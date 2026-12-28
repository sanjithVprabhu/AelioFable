// Console entry: shell wiring, routing, global scope (agent/time range), theme, live status.
import * as api from "./api.js";
import { h, mount, errorState, loading, toast } from "./dom.js";

const ROUTES = [
  [/^\/app\/?$/, "overview"], [/^\/app\/overview$/, "overview"],
  [/^\/app\/opportunities$/, "opportunities"],
  [/^\/app\/flow-reviews$/, "flowreviews"],
  [/^\/app\/flow-reviews\/([0-9a-f]{64})$/, "flowreview"],
  [/^\/app\/families$/, "families"], [/^\/app\/families\/([^/]+)$/, "family"],
  [/^\/app\/variants\/([^/]+)$/, "variant"], [/^\/app\/compare$/, "compare"],
  [/^\/app\/runs$/, "runs"], [/^\/app\/runs\/([^/]+)$/, "run"],
  [/^\/app\/tasks\/([^/]+)$/, "task"], [/^\/app\/sessions\/([^/]+)$/, "session"],
  [/^\/app\/experiments$/, "experiments"], [/^\/app\/experiments\/([^/]+)$/, "experiment"],
  [/^\/app\/workflows$/, "workflows"], [/^\/app\/workflows\/([^/]+)$/, "workflow"],
  [/^\/app\/policies$/, "policies"], [/^\/app\/playground$/, "playground"],
  [/^\/app\/connections$/, "connections"], [/^\/app\/settings$/, "settings"],
];
const NAV_FOR = { family: "families", variant: "families", compare: "families", run: "runs", task: "runs", session: "runs", experiment: "experiments", workflow: "workflows", flowreview: "flowreviews" };
const TITLES = { overview: "Overview", opportunities: "Opportunities", flowreviews: "Flow reviews", flowreview: "Flow review", families: "Families", family: "Family", variant: "Variant", compare: "Compare variants", runs: "Runs", run: "Run", task: "Task", session: "Session", experiments: "Experiments", experiment: "Experiment", workflows: "Workflows", workflow: "Workflow", policies: "Policies", playground: "Playground", connections: "Connections", settings: "Settings" };

const main = document.getElementById("main");
let current = null; // {name, cleanup, ctrl}
let renderSeq = 0;
let unloading = false;

export function navigate(url, { replace = false } = {}) {
  if (replace) history.replaceState(null, "", url); else history.pushState(null, "", url);
  route();
}

export function scopeFilters() {
  const p = new URLSearchParams(location.search);
  const f = {};
  if (p.get("agent")) f.agent = p.get("agent");
  if (p.get("range")) f.since = String(Math.floor((Date.now() - Number(p.get("range")) * 1000) * 1e6));
  return f;
}

export function setQuery(changes, { replace = true } = {}) {
  const p = new URLSearchParams(location.search);
  for (const [k, v] of Object.entries(changes)) { if (v === null || v === undefined || v === "") p.delete(k); else p.set(k, v); }
  const s = p.toString();
  const url = location.pathname + (s ? "?" + s : "");
  if (replace) history.replaceState(null, "", url); else history.pushState(null, "", url);
}

// Carry agent/range across navigation links.
function withScope(href) {
  const cur = new URLSearchParams(location.search);
  const u = new URL(href, location.origin);
  for (const k of ["agent", "range"]) if (cur.get(k) && !u.searchParams.has(k)) u.searchParams.set(k, cur.get(k));
  return u.pathname + u.search;
}

async function route() {
  const seq = ++renderSeq;
  const path = location.pathname.replace(/\/+$/, "") || "/app";
  let name = null, params = [];
  for (const [re, n] of ROUTES) { const m = path.match(re); if (m) { name = n; params = m.slice(1).map(decodeURIComponent); break; } }
  if (current) { try { current.cleanup && current.cleanup(); } catch { /* ignore */ } current.ctrl.abort(); }
  const ctrl = new AbortController();
  current = { name, cleanup: null, ctrl };
  const navKey = NAV_FOR[name] || name;
  for (const a of document.querySelectorAll("[data-nav]")) {
    if (a.dataset.nav === navKey) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  closeDrawer();
  if (!name) {
    document.title = "Not found · Aelio";
    mount(main, h("div", { class: "state" }, h("h1", null, "Page not found"), h("p", null, "This address is not part of the console."), h("a", { class: "btn", href: "/app/overview", "data-link": "" }, "Go to overview")));
    return;
  }
  document.title = `${TITLES[name]} · Aelio`;
  mount(main, loading());
  try {
    const mod = await import(`./screens/${name}.js`);
    if (seq !== renderSeq) return;
    const ctx = {
      root: main, params, query: new URLSearchParams(location.search), signal: ctrl.signal, api,
      navigate, setQuery, scope: scopeFilters(),
      setTitle: (t) => { document.title = `${t} · Aelio`; },
      onCleanup: (fn) => { const prev = current.cleanup; current.cleanup = () => { prev && prev(); fn(); }; },
      onLive: (fn) => { const off = api.onLive(fn); ctx.onCleanup(off); },
      isCurrent: () => seq === renderSeq,
    };
    await mod.render(ctx);
    if (seq === renderSeq && !location.hash) main.focus({ preventScroll: true });
  } catch (err) {
    if (err.name === "AbortError" || seq !== renderSeq || unloading) return;
    if (err.status !== 404) console.error(err);
    mount(main, errorState(err, () => route()));
  }
}

// --- shell -------------------------------------------------------------------------------
document.addEventListener("click", (e) => {
  const a = e.target.closest("a[data-link]");
  if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || a.target === "_blank") return;
  const href = a.getAttribute("href");
  if (!href || !href.startsWith("/app")) return;
  e.preventDefault();
  navigate(withScope(href));
});
window.addEventListener("popstate", route);
window.addEventListener("beforeunload", () => { unloading = true; });
window.addEventListener("pageshow", () => { unloading = false; });

const rail = document.getElementById("rail"), scrim = document.getElementById("scrim"), menuBtn = document.getElementById("menuBtn");
function closeDrawer() { rail.classList.remove("open"); scrim.hidden = true; menuBtn.setAttribute("aria-expanded", "false"); }
menuBtn.addEventListener("click", () => {
  const open = !rail.classList.contains("open");
  rail.classList.toggle("open", open); scrim.hidden = !open; menuBtn.setAttribute("aria-expanded", String(open));
  if (open) rail.querySelector("a").focus();
});
scrim.addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && rail.classList.contains("open")) { closeDrawer(); menuBtn.focus(); } });

document.getElementById("themeBtn").addEventListener("click", () => {
  const t = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", t);
  try { localStorage.setItem("aelio.theme", t); } catch { /* storage unavailable */ }
});

const agentSel = document.getElementById("agentSel"), rangeSel = document.getElementById("rangeSel");
function syncScopeControls() {
  const p = new URLSearchParams(location.search);
  rangeSel.value = p.get("range") || "";
  if ([...agentSel.options].some((o) => o.value === (p.get("agent") || ""))) agentSel.value = p.get("agent") || "";
}
agentSel.addEventListener("change", () => { setQuery({ agent: agentSel.value, cursor: null }); route(); });
rangeSel.addEventListener("change", () => { setQuery({ range: rangeSel.value, cursor: null }); route(); });
window.addEventListener("popstate", syncScopeControls);

async function refreshShell() {
  try {
    const [agents, ov] = await Promise.all([api.get("/agents"), api.get("/overview")]);
    const keep = agentSel.value;
    mount(agentSel, h("option", { value: "" }, "All agents"), agents.data.map((a) => h("option", { value: a.agent_id }, `${a.agent_id} (${a.n})`)));
    agentSel.value = keep;
    syncScopeControls();
    const s = ov.data.scope;
    const b = document.getElementById("dataBadge");
    b.className = "badge " + (s.runs === 0 ? "neutral" : s.fixture_data && !s.live_data ? "fixture" : s.fixture_data ? "amber" : "green");
    b.textContent = s.runs === 0 ? "No data yet" : s.fixture_data && !s.live_data ? "Fixture data" : s.fixture_data ? "Fixture + live data" : "Live data";
    b.title = s.fixture_data ? "Includes synthetic fixture data from the deterministic demo; not production evidence" : "Telemetry from connected agents";
  } catch { /* shell badges are best-effort */ }
}

api.onLiveStatus((m) => {
  const el = document.getElementById("connStatus");
  el.className = "conn " + (m === "live" || m === "polling" ? "ok" : m === "offline" ? "down" : "");
  el.querySelector(".txt").textContent = { live: "Live", polling: "Polling", reconnecting: "Reconnecting", offline: "Offline", connecting: "Connecting" }[m] || m;
});
let shellTimer = null;
api.onLive((e) => {
  if (e.type === "runs.updated" || e.type === "reset") { clearTimeout(shellTimer); shellTimer = setTimeout(refreshShell, 1500); }
  if (e.type === "job.status" && (e.status === "succeeded" || e.status === "failed")) toast(`Job ${e.status}: ${e.job_id}`, e.status === "failed" ? "error" : "");
});

(async function boot() {
  try { await api.loadConfig(); } catch (err) { mount(main, errorState(err, () => location.reload())); return; }
  syncScopeControls();
  refreshShell();
  api.startLive();
  route();
})();
