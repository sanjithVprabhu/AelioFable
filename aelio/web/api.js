// API client: same-origin JSON, CSRF header on mutations, idempotency keys,
// structured error envelopes, abortable requests and live events.

let csrf = null;
let config = null;

export class ApiError extends Error {
  constructor(status, body) {
    const e = (body && body.error) || {};
    super(e.message || `HTTP ${status}`);
    this.status = status;
    this.code = e.code || "http_error";
    this.fields = e.fields || {};
    this.retryable = !!e.retryable;
    this.requestId = e.request_id || null;
  }
}

export function newKey() {
  if (crypto.randomUUID) return crypto.randomUUID();
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
}

export async function loadConfig() {
  const r = await request("GET", "/config");
  config = r.data;
  csrf = config.csrf_token;
  return config;
}

export function getConfig() { return config; }

export async function request(method, path, { body, signal, idempotencyKey, query, raw } = {}) {
  let url = path.startsWith("/api/") || path.startsWith("/v1/") ? path : "/api/v1" + path;
  if (query) {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(query)) if (v !== undefined && v !== null && v !== "") q.set(k, v);
    const s = q.toString();
    if (s) url += (url.includes("?") ? "&" : "?") + s;
  }
  const headers = { Accept: "application/json" };
  if (method !== "GET") {
    if (!csrf && path !== "/config") await loadConfig();
    headers["X-Aelio-CSRF"] = csrf;
  }
  if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
  let payload;
  if (body instanceof FormData) payload = body;
  else if (body !== undefined) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  const res = await fetch(url, { method, headers, body: payload, signal, credentials: "same-origin" });
  if (raw) return res;
  let data = null;
  const text = await res.text();
  if (text) { try { data = JSON.parse(text); } catch { data = { error: { message: text.slice(0, 200) } }; } }
  if (res.status === 403 && data && data.error && data.error.code === "csrf") {
    await loadConfig();
    headers["X-Aelio-CSRF"] = csrf;
    const again = await fetch(url, { method, headers, body: payload, signal, credentials: "same-origin" });
    const t2 = await again.text();
    const d2 = t2 ? JSON.parse(t2) : null;
    if (!again.ok) throw new ApiError(again.status, d2);
    return d2;
  }
  if (!res.ok) throw new ApiError(res.status, data);
  return data;
}

const sleep = (ms) => new Promise((res) => setTimeout(res, ms));

// One logical mutation: the same Idempotency-Key is reused across network
// failures and 5xx retries, so a retry can never become a second effect. A 202
// with an operation is polled; the finished response is then replayed by the
// server for the same key and body.
export async function mutate(method, path, body, opts = {}) {
  const key = opts.idempotencyKey || newKey();
  const retries = opts.retries ?? 3;
  for (let attempt = 0; ; attempt++) {
    let r;
    try {
      r = await request(method, path, { ...opts, body, idempotencyKey: key });
    } catch (e) {
      const transient = !(e instanceof ApiError) || e.status >= 500 || e.retryable;
      if (!transient || attempt >= retries || (opts.signal && opts.signal.aborted)) throw e;
      await sleep(300 * 2 ** attempt);
      continue;
    }
    const oid = r && r.meta && r.meta.operation_id;
    const pending = r && r.meta && r.meta.poll && r.data && (r.data.state === "pending" || r.data.state === "running");
    if (!pending || opts.noPoll) return r;
    await waitOperation(oid, opts);
    opts = { ...opts, noPoll: true };
  }
}

export async function waitOperation(oid, { signal, timeoutMs = 120000 } = {}) {
  const until = Date.now() + timeoutMs;
  for (let i = 0; Date.now() < until; i++) {
    if (signal && signal.aborted) throw new DOMException("aborted", "AbortError");
    const op = (await request("GET", `/operations/${encodeURIComponent(oid)}`, { signal })).data;
    if (!["pending", "running"].includes(op.state)) return op;
    await sleep(Math.min(2000, 250 + i * 150));
  }
  throw new ApiError(504, { error: { code: "operation_timeout", message: "The operation is still running; check it again later." } });
}

export const get = (p, opts) => request("GET", p, opts);
export const post = (p, body, opts = {}) => mutate("POST", p, body, opts);
export const patch = (p, body, opts = {}) => mutate("PATCH", p, body, opts);

// --- live events: SSE with automatic polling fallback -------------------------------------
const listeners = new Set();
let statusCb = () => {};
let es = null;
let cursor = 0;
let pollTimer = null;
let mode = "connecting";

export function onLive(fn) { listeners.add(fn); return () => listeners.delete(fn); }
export function onLiveStatus(fn) { statusCb = fn; fn(mode); }

function emit(ev) { for (const fn of listeners) { try { fn(ev); } catch (e) { console.error(e); } } }
function setMode(m) { mode = m; statusCb(m); }

export function startLive() {
  if (!("EventSource" in window)) return startPolling();
  try {
    es = new EventSource(cursor ? `/api/v1/events?cursor=${cursor}` : "/api/v1/events");
  } catch { return startPolling(); }
  let failures = 0;
  es.addEventListener("hello", (m) => { failures = 0; setMode("live"); const d = JSON.parse(m.data); cursor = cursor || d.cursor; });
  es.addEventListener("reset", () => emit({ type: "reset" }));
  for (const t of ["runs.updated", "tasks.updated", "families.updated", "control.changed", "job.progress", "job.status"]) {
    es.addEventListener(t, (m) => { if (m.lastEventId) cursor = +m.lastEventId; emit({ type: t, ...JSON.parse(m.data) }); });
  }
  es.onmessage = (m) => { if (m.lastEventId) cursor = +m.lastEventId; try { emit(JSON.parse(m.data)); } catch { /* ignore */ } };
  es.onerror = () => {
    failures += 1;
    setMode("reconnecting");
    if (failures >= 3) { es.close(); es = null; startPolling(); }
  };
}

function startPolling() {
  setMode("polling");
  clearInterval(pollTimer);
  pollTimer = setInterval(async () => {
    try {
      const r = await get("/events/poll", { query: cursor ? { cursor } : {} });
      if (r.data.expired) emit({ type: "reset" });
      for (const e of r.data.events) emit(e);
      cursor = r.data.cursor;
      setMode("polling");
    } catch { setMode("offline"); }
  }, 4000);
}
