import { h, mount, link, badge, runHref, taskHref, shortId, fmtTime, pageHead, enc, emptyState } from "../dom.js";

export async function render(ctx) {
  const { api } = ctx;
  const sid = ctx.params[0];
  const r = await api.get(`/sessions/${enc(sid)}`, { signal: ctx.signal });
  if (!ctx.isCurrent()) return;
  const d = r.data;
  ctx.setTitle(`Session ${shortId(sid)}`);
  const taskIdx = new Map((d.tasks || []).map((t, i) => [t.task_id, i + 1]));
  mount(ctx.root,
    pageHead(`Session ${shortId(sid, 14)}`, `${d.totals.tasks} tasks · ${d.totals.runs} runs · ${d.agent_id || "unknown agent"}`, [],
      [link("/app/runs", "Runs"), h("span", null, `session ${shortId(sid)}`)]),
    h("p", { class: "meta" }, `${fmtTime(d.first_ns)} – ${fmtTime(d.last_ns)}. Each message is shown with the task it belongs to; a clarification reply continues the same task.`),
    d.messages.length ? h("div", { class: "card chat", style: { maxHeight: "none" } }, d.messages.flatMap((m) => [
      h("div", { class: "bubble user" }, m.prompt ? m.prompt : h("em", null, m.user_text_availability === "retained" ? "(message text not in stored telemetry)" : `message text ${String(m.user_text_availability || "not captured").replace(/_/g, " ")}${m.user_text_reason ? ": " + m.user_text_reason : ""}`)),
      h("div", { class: "bubble agent" }, m.answer_text || h("em", null, "no answer recorded"),
        h("div", { class: "links" }, badge(m.status), link(taskHref(m.task_id), `task ${taskIdx.get(m.task_id) || "?"}`), link(runHref(m.run_id), "run"))),
    ])) : emptyState("No messages in this session"));
}
