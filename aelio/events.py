"""Span trees -> flat ordered event logs -> abstracted cases.

Follows the ABM event model (agent_start, call_llm, execute_tool, agent_finish)
and reads OTel GenAI semantic conventions in BOTH attribute generations
(gen_ai.provider.name vs gen_ai.system, input_tokens vs prompt_tokens).
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field

from .pricing import step_cost

LOOP_MARK = " ⟲"  # appended to an activity when consecutive repeats collapse


def attr_value(span: dict, *keys: str):
    """First matching attribute value across OTLP JSON encodings."""
    for a in span.get("attributes", []):
        if a.get("key") in keys:
            v = a.get("value", {})
            if not isinstance(v, dict):      # already-plain value
                return v
            for k in ("stringValue", "string_value"):
                if k in v:
                    return v[k]
            for k in ("intValue", "int_value"):
                if k in v:
                    return int(v[k])
            for k in ("doubleValue", "double_value"):
                if k in v:
                    return float(v[k])
            for k in ("boolValue", "bool_value"):
                if k in v:
                    return v[k]
    return None


@dataclass
class Event:
    case_id: str
    kind: str            # agent_start | call_llm | execute_tool | agent_finish | prompt
    activity: str        # tool name for execute_tool, else kind
    ts: int
    in_tokens: int | None = None
    out_tokens: int | None = None
    cached_tokens: int | None = None
    provider: str | None = None
    model: str | None = None
    args: str | None = None
    outcome: str | None = None


@dataclass
class Quality:
    spans_total: int = 0
    llm_spans: int = 0
    llm_spans_with_usage: int = 0
    tool_spans: int = 0
    unmapped_spans: int = 0
    orphan_spans: int = 0

    @property
    def usage_complete_ratio(self) -> float | None:
        if self.llm_spans == 0:
            return None
        return self.llm_spans_with_usage / self.llm_spans


def iter_spans(doc: dict):
    for rs in doc.get("resourceSpans") or doc.get("resource_spans") or []:
        for ss in rs.get("scopeSpans") or rs.get("scope_spans") or []:
            yield from ss.get("spans", [])


def _operation(span: dict) -> str | None:
    op = attr_value(span, "gen_ai.operation.name")
    if op:
        return str(op)
    name = span.get("name", "")
    for prefix in ("invoke_agent", "chat", "execute_tool", "text_completion"):
        if name.startswith(prefix):
            return "chat" if prefix == "text_completion" else prefix
    return None


def flatten(docs: list[dict]) -> tuple[list[Event], Quality]:
    """OTLP JSON documents -> flat event log ordered by (case, time)."""
    q = Quality()
    spans = [s for d in docs for s in iter_spans(d)]
    q.spans_total = len(spans)

    trace_session: dict[str, str] = {}
    trace_outcome: dict[str, str] = {}
    for s in spans:
        if _operation(s) == "invoke_agent":
            sid = attr_value(s, "session.id", "gen_ai.conversation.id") or s.get("traceId", "?")
            trace_session[s.get("traceId", "?")] = str(sid)
            oc = attr_value(s, "aelio.outcome")
            if oc:
                trace_outcome[s.get("traceId", "?")] = str(oc)

    events: list[Event] = []
    for s in spans:
        tid = s.get("traceId", "?")
        case = trace_session.get(tid)
        if case is None:
            q.orphan_spans += 1
            case = tid
        op = _operation(s)
        start = int(s.get("startTimeUnixNano", 0))
        end = int(s.get("endTimeUnixNano", start))
        if op == "invoke_agent":
            events.append(Event(case, "agent_start", "agent_start", start))
            events.append(Event(case, "agent_finish", "agent_finish", end,
                                outcome=trace_outcome.get(tid)))
        elif op == "chat":
            tin = attr_value(s, "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens")
            tout = attr_value(s, "gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens")
            cached = attr_value(s, "gen_ai.usage.cached_input_tokens",
                                "gen_ai.usage.cache_read_input_tokens")
            provider = attr_value(s, "gen_ai.provider.name", "gen_ai.system")
            model = attr_value(s, "gen_ai.response.model", "gen_ai.request.model")
            q.llm_spans += 1
            if tin is not None and tout is not None:
                q.llm_spans_with_usage += 1
            events.append(Event(case, "call_llm", "call_llm", start,
                                in_tokens=tin, out_tokens=tout, cached_tokens=cached,
                                provider=str(provider) if provider else None,
                                model=str(model) if model else None))
        elif op == "execute_tool":
            tool = attr_value(s, "gen_ai.tool.name") or s.get("name", "tool").split(" ")[-1]
            q.tool_spans += 1
            events.append(Event(case, "execute_tool", str(tool), start,
                                args=attr_value(s, "gen_ai.tool.call.arguments")))
        else:
            q.unmapped_spans += 1
    events.sort(key=lambda e: (e.case_id, e.ts, 0 if e.kind == "agent_start" else 1))
    return events, q


@dataclass
class Case:
    case_id: str
    path: tuple[str, ...]          # abstracted activity sequence (loops collapsed)
    raw_path: tuple[str, ...]      # un-collapsed tool sequence
    tokens_in: int = 0
    tokens_out: int = 0
    cached: int = 0
    cost: float | None = 0.0       # None once any step was unpriced
    llm_steps: int = 0
    llm_token_series: list[int] = field(default_factory=list)
    repeats: int = 0               # extra consecutive repeats collapsed away
    outcome: str | None = None
    events: list[Event] = field(default_factory=list)

    @property
    def tokens(self) -> int:
        return self.tokens_in + self.tokens_out


def abstract(events: list[Event]) -> list[Case]:
    """Group events into cases and abstract each into a variant path.

    Abstraction decisions (what M0 tests): activity = tool name; call_llm does
    not enter the path; consecutive repeats of one activity collapse into a
    single `activity ⟲` element so retry loops form one variant per shape,
    not one variant per repeat count.
    """
    by_case: dict[str, list[Event]] = {}
    for e in events:
        by_case.setdefault(e.case_id, []).append(e)

    cases: list[Case] = []
    for cid, evs in by_case.items():
        raw: list[str] = []
        c = Case(cid, (), ())
        c.events = evs
        for e in evs:
            if e.kind == "call_llm":
                c.llm_steps += 1
                tin = e.in_tokens or 0
                tout = e.out_tokens or 0
                c.tokens_in += tin
                c.tokens_out += tout
                c.cached += e.cached_tokens or 0
                c.llm_token_series.append(tin + tout)
                if c.cost is not None:
                    sc = step_cost(e.provider, e.model, tin, tout)
                    c.cost = None if sc is None else c.cost + sc
            elif e.kind == "execute_tool":
                raw.append(e.activity)
            elif e.kind == "agent_finish" and e.outcome:
                c.outcome = e.outcome
        collapsed: list[str] = []
        for act in raw:
            base = collapsed[-1].removesuffix(LOOP_MARK) if collapsed else None
            if base == act:
                if not collapsed[-1].endswith(LOOP_MARK):
                    collapsed[-1] = act + LOOP_MARK
                c.repeats += 1
            else:
                collapsed.append(act)
        c.raw_path = tuple(raw)
        c.path = tuple(collapsed)
        cases.append(c)
    return cases


def median(xs):  # small helpers shared by variants/findings
    return statistics.median(xs) if xs else 0


def p95(xs):
    if not xs:
        return 0
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(0.95 * len(s))) )]
