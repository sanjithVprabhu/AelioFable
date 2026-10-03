import { h } from "../dom.js";

// Re-render on matching live events. auto=true reloads (debounced); otherwise a
// "new data" bar lets the operator choose, so tables don't jump under the cursor.
export function liveRefresh(ctx, reload, { auto = false, types = ["runs.updated", "tasks.updated", "families.updated", "reset"], match } = {}) {
  let timer = null;
  let bar = null;
  ctx.onLive((e) => {
    if (!types.includes(e.type)) return;
    if (match && !match(e)) return;
    if (auto) { clearTimeout(timer); timer = setTimeout(() => ctx.isCurrent() && reload(), 1200); return; }
    if (bar && bar.isConnected) return;
    bar = h("div", { class: "stale-bar", role: "status" }, "New data is available.",
      h("button", { class: "btn small", onclick: () => { bar.remove(); reload(); } }, "Refresh"));
    ctx.root.prepend(bar);
  });
  ctx.onCleanup(() => clearTimeout(timer));
}

export function scopeQuery(ctx, extra = {}) {
  return { ...ctx.scope, ...extra };
}
