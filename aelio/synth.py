"""M0 synthetic trace generator.

Emits OTel-shaped OTLP/JSON spans (GenAI semantic conventions) for a support
process with seven tools, two legitimate branches, and deviations planted at
known rates. Returns the ground truth alongside, so downstream components are
tested against planted facts rather than eyeballed output.
"""
from __future__ import annotations

import json
import os
import random
from dataclasses import dataclass, field

AGENT = "support-agent"
PROVIDER = "anthropic"
MODEL = "claude-sonnet-5"

PATHS: dict[str, list[str]] = {
    "A": ["lookup_order", "verify_eligibility", "resolve_issue", "send_reply", "close_ticket"],
    "B": ["lookup_order", "check_inventory", "resolve_issue", "send_reply", "close_ticket"],
    "C": ["lookup_order", "verify_eligibility", "issue_refund", "send_reply", "close_ticket"],
    "skip": ["lookup_order", "verify_eligibility", "resolve_issue", "close_ticket"],
    "reorder": ["lookup_order", "resolve_issue", "verify_eligibility", "send_reply", "close_ticket"],
    "cata": ["lookup_order", "issue_refund", "send_reply", "close_ticket"],
    "exp": ["lookup_order", "verify_eligibility", "check_inventory", "issue_refund",
            "send_reply", "close_ticket"],
}
# loop = path A with resolve_issue repeated 3-7 times consecutively.

RATES = {"cata": 0.001, "skip": 0.02, "loop": 0.05, "reorder": 0.03, "exp": 0.04}
BASE_SPLIT = {"A": 0.60, "B": 0.25, "C": 0.15}  # of the non-deviant remainder

BASE_IN, GROW_IN, BASE_OUT = 900, 350, 150
EXP_MULT = 18                       # token multiplier for the expensive variant
LOOP_IN, LOOP_OUT = 2200, 300       # exact tokens per extra loop repeat (known price)


@dataclass
class Truth:
    """Ground truth for one generated batch."""
    n: int
    seed: int
    counts: dict[str, int] = field(default_factory=dict)
    loop_extra_in: int = 0
    loop_extra_out: int = 0
    case_category: dict[str, str] = field(default_factory=dict)


def _pick_category(u: float) -> str:
    acc = 0.0
    for cat, p in RATES.items():
        acc += p
        if u < acc:
            return cat
    rest = 1.0 - acc
    u2 = (u - acc) / rest
    acc2 = 0.0
    for cat, p in BASE_SPLIT.items():
        acc2 += p
        if u2 < acc2:
            return cat
    return "A"


def _attr(key: str, value) -> dict:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    return {"key": key, "value": {"stringValue": str(value)}}


def _hex(rng: random.Random, nbytes: int) -> str:
    return "".join(rng.choice("0123456789abcdef") for _ in range(nbytes * 2))


def _tool_args(tool: str, rng: random.Random) -> str:
    if tool == "issue_refund":
        total = round(rng.uniform(20, 400), 2)
        # planted value invariant: refund.amount <= order.total, always held here
        return json.dumps({"type": rng.choice(["full", "partial"]),
                           "amount": round(total * rng.uniform(0.3, 1.0), 2),
                           "order_total": total})
    if tool == "lookup_order":
        return json.dumps({"order_id": rng.randint(1000, 9999)})
    return json.dumps({})


def generate(n: int, seed: int = 42) -> tuple[list[list[dict]], Truth]:
    """Generate n cases. Returns (cases, truth); each case is a list of span dicts."""
    rng = random.Random(seed)
    truth = Truth(n=n, seed=seed)
    cases: list[list[dict]] = []
    t0 = 1_756_700_000_000_000_000  # fixed epoch base, ns

    for i in range(n):
        cat = _pick_category(rng.random())
        truth.counts[cat] = truth.counts.get(cat, 0) + 1
        session = f"ses_{seed}_{i:06d}"
        truth.case_category[session] = cat

        if cat == "loop":
            repeats = rng.randint(3, 7)
            steps = (PATHS["A"][:2] + ["resolve_issue"] * repeats + PATHS["A"][3:])
        else:
            steps = list(PATHS[cat])

        mult = EXP_MULT if cat == "exp" else 1
        trace_id = _hex(rng, 16)
        root_id = _hex(rng, 8)
        ts = t0 + i * 1_000_000_000
        spans: list[dict] = []
        cursor = ts
        outcome = "resolved" if "close_ticket" in steps else "abandoned"

        loop_seen = 0
        for si, tool in enumerate(steps):
            is_loop_extra = cat == "loop" and tool == "resolve_issue" and loop_seen > 0
            if tool == "resolve_issue":
                loop_seen += 1
            if is_loop_extra:
                tin, tout = LOOP_IN, LOOP_OUT
                truth.loop_extra_in += LOOP_IN
                truth.loop_extra_out += LOOP_OUT
            else:
                tin = (BASE_IN + GROW_IN * si + rng.randint(0, 80)) * mult
                tout = (BASE_OUT + rng.randint(0, 40)) * mult

            llm_start, llm_end = cursor, cursor + 1_200_000_000
            spans.append({
                "traceId": trace_id, "spanId": _hex(rng, 8), "parentSpanId": root_id,
                "name": f"chat {MODEL}",
                "startTimeUnixNano": str(llm_start), "endTimeUnixNano": str(llm_end),
                "attributes": [
                    _attr("gen_ai.operation.name", "chat"),
                    _attr("gen_ai.provider.name", PROVIDER),
                    _attr("gen_ai.request.model", MODEL),
                    _attr("gen_ai.usage.input_tokens", tin),
                    _attr("gen_ai.usage.output_tokens", tout),
                ],
            })
            tool_start, tool_end = llm_end + 100_000_000, llm_end + 900_000_000
            spans.append({
                "traceId": trace_id, "spanId": _hex(rng, 8), "parentSpanId": root_id,
                "name": f"execute_tool {tool}",
                "startTimeUnixNano": str(tool_start), "endTimeUnixNano": str(tool_end),
                "attributes": [
                    _attr("gen_ai.operation.name", "execute_tool"),
                    _attr("gen_ai.tool.name", tool),
                    _attr("gen_ai.tool.call.arguments", _tool_args(tool, rng)),
                ],
            })
            cursor = tool_end + 100_000_000

        spans.insert(0, {
            "traceId": trace_id, "spanId": root_id, "parentSpanId": "",
            "name": f"invoke_agent {AGENT}",
            "startTimeUnixNano": str(ts), "endTimeUnixNano": str(cursor),
            "attributes": [
                _attr("gen_ai.operation.name", "invoke_agent"),
                _attr("gen_ai.agent.name", AGENT),
                _attr("session.id", session),
                _attr("aelio.outcome", outcome),
            ],
        })
        cases.append(spans)
    return cases, truth


def to_otlp_docs(cases: list[list[dict]], batch: int = 500) -> list[dict]:
    docs = []
    for i in range(0, len(cases), batch):
        spans = [s for case in cases[i:i + batch] for s in case]
        docs.append({"resourceSpans": [{
            "resource": {"attributes": [_attr("service.name", AGENT)]},
            "scopeSpans": [{"scope": {"name": "aelio-synth"}, "spans": spans}],
        }]})
    return docs


def write_otlp(cases: list[list[dict]], out_dir: str, batch: int = 500) -> list[str]:
    os.makedirs(out_dir, exist_ok=True)
    paths = []
    for bi, doc in enumerate(to_otlp_docs(cases, batch)):
        p = os.path.join(out_dir, f"traces-{bi:04d}.json")
        with open(p, "w") as f:
            json.dump(doc, f)
        paths.append(p)
    return paths
