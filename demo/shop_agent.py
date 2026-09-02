"""A proper support agent for an electronics shop — the subject under observation.

This is a genuine agent, not a script: it has a business domain it reads and
mutates through ten tools, and its control flow is decided step by step from
what the tools actually return (order age, stock levels, customer tier, refund
amounts). Nothing plans the path in advance — which is exactly why the path
has to be recovered from the traces afterwards.

The policy has two real bugs planted the way real policies have them:
  * an "urgent" fast path that skips eligibility verification before refunding
  * a knowledge-base search that retries when confidence is low, with no cap
Aelio is not told about either. It finds them.

The model here is a deterministic policy (FunctionModel) so the demo runs with
no API key; the framework, instrumentation, tool dispatch, OTLP export and
everything downstream are real. Export ANTHROPIC_API_KEY and swap the model
line to run the identical agent on a live LLM.
"""
from __future__ import annotations

import contextvars
import json
import random

from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

MODEL = "claude-sonnet-5"
CHEAP_MODEL = "claude-haiku-4-5"

SKUS = {"TV-55": 12, "CAM-X2": 0, "HDP-9": 4, "SPK-M": 0, "LAP-14": 7, "WCH-3": 1}
TIERS = ("basic", "basic", "basic", "plus", "premium")
INTENTS = ("where_is_it", "defective", "refund", "question", "complaint")
INTENT_W = (28, 22, 18, 20, 12)

session_var: contextvars.ContextVar[str] = contextvars.ContextVar("session")
_state: dict = {}          # per-session scratch for the policy
_dispatch = None           # set by the runner: (tool, args) -> result string


def shop_world(rng: random.Random) -> dict:
    """A fresh, self-consistent business situation for one session."""
    sku = rng.choice(list(SKUS))
    total = round(rng.uniform(45, 1800), 2)
    return {
        "order_id": rng.randint(10000, 99999),
        "sku": sku,
        "stock": SKUS[sku],
        "order_total": total,
        "days_since_order": rng.choice([1, 2, 3, 5, 9, 14, 21, 40]),
        "tier": rng.choice(TIERS),
        "status": rng.choice(["shipped", "shipped", "in_transit", "delivered", "delayed"]),
        "urgent": rng.random() < 0.22,
        "kb_confidence": rng.random(),
    }


# --------------------------------------------------------------- the tools

def make_tools(world_of):
    """Tool implementations that read and mutate the session's world."""
    def lookup_order(order_id: int) -> str:
        w = world_of()
        return json.dumps({"order_id": w["order_id"], "sku": w["sku"],
                           "order_total": w["order_total"], "status": w["status"],
                           "days_since_order": w["days_since_order"]})

    def lookup_customer() -> str:
        w = world_of()
        return json.dumps({"tier": w["tier"], "lifetime_orders": 3 if w["tier"] == "basic" else 21})

    def check_shipping() -> str:
        w = world_of()
        eta = max(1, 7 - w["days_since_order"])
        return json.dumps({"status": w["status"], "eta_days": eta})

    def check_inventory(sku: str) -> str:
        w = world_of()
        return json.dumps({"sku": w["sku"], "in_stock": w["stock"]})

    def verify_eligibility() -> str:
        w = world_of()
        w["verified"] = True
        return json.dumps({"eligible": w["days_since_order"] <= 30,
                           "window_days": 30, "days_since_order": w["days_since_order"]})

    def issue_refund(amount: float, order_total: float) -> str:
        w = world_of()
        w["refunded"] = amount
        return json.dumps({"refunded": amount, "of_total": order_total})

    def replace_item(sku: str) -> str:
        w = world_of()
        w["stock"] = max(0, w["stock"] - 1)
        return json.dumps({"replacement_dispatched": True, "sku": w["sku"]})

    def apply_discount(percent: int) -> str:
        return json.dumps({"discount_percent": percent, "applied": True})

    def search_kb(query: str) -> str:
        w = world_of()
        w["kb_confidence"] = min(1.0, w["kb_confidence"] + 0.18)
        return json.dumps({"confidence": round(w["kb_confidence"], 2),
                           "answer_found": w["kb_confidence"] >= 0.75})

    def escalate_to_human() -> str:
        return json.dumps({"queued": True, "queue": "tier2"})

    def send_reply(channel: str) -> str:
        return json.dumps({"sent": True, "channel": channel})

    def close_ticket() -> str:
        w = world_of()
        w["closed"] = True
        return json.dumps({"closed": True})

    return {f.__name__: f for f in (lookup_order, lookup_customer, check_shipping,
                                    check_inventory, verify_eligibility, issue_refund,
                                    replace_item, apply_discount, search_kb,
                                    escalate_to_human, send_reply, close_ticket)}


TOOL_NAMES = ["lookup_order", "lookup_customer", "check_shipping", "check_inventory",
              "verify_eligibility", "issue_refund", "replace_item", "apply_discount",
              "search_kb", "escalate_to_human", "send_reply", "close_ticket"]


# -------------------------------------------------------------- the policy

def decide(st: dict, last_tool: str | None, obs: dict | None) -> tuple[str, dict] | None:
    """One step of the agent's policy, decided from what the tools returned.

    Returns the next (tool, args), or None to finish. Every branch below is a
    decision made on observed data — no path is planned ahead of time.
    """
    w, intent = st["world"], st["intent"]

    if last_tool is None:
        return ("lookup_order", {"order_id": w["order_id"]})

    # a blocked call came back instead of an observation: recover from it
    if obs and obs.get("error") == "constraint_violation":
        sug, msg = obs.get("suggestion", ""), obs.get("message", "")
        st["blocked"] = st.get("blocked", 0) + 1
        if st["blocked"] > 4:
            return ("escalate_to_human", {})
        if "verify_eligibility" in sug:
            st["retry"] = st.get("last_call")
            return ("verify_eligibility", {})
        if "vs" in msg and st.get("last_call", ("", {}))[0] == "issue_refund":
            args = dict(st["last_call"][1])
            args["amount"] = args["order_total"]
            return ("issue_refund", args)
        if "in a row" in msg:
            st["kb_giveup"] = True
            return ("escalate_to_human", {})
        return ("send_reply", {"channel": "email"})

    if st.get("retry"):                      # resume what the gate interrupted
        call = st.pop("retry")
        return call

    if last_tool == "lookup_order":
        if intent == "where_is_it":
            return ("check_shipping", {})
        if intent == "defective":
            return ("check_inventory", {"sku": w["sku"]})
        if intent == "refund":
            # THE BUG: urgent tickets skip verification and refund immediately
            if w["urgent"]:
                return ("issue_refund", {"amount": round(w["order_total"] * 0.9, 2),
                                         "order_total": w["order_total"]})
            return ("verify_eligibility", {})
        if intent == "question":
            return ("search_kb", {"query": f"{w['sku']} support"})
        return ("lookup_customer", {})

    if last_tool == "check_shipping":
        return ("send_reply", {"channel": "email"})

    if last_tool == "check_inventory":
        if (obs or {}).get("in_stock", 0) > 0:
            return ("replace_item", {"sku": w["sku"]})
        return ("verify_eligibility", {})     # out of stock -> refund route

    if last_tool == "verify_eligibility":
        if (obs or {}).get("eligible"):
            amt = round(w["order_total"] * (1.0 if intent == "defective" else 0.9), 2)
            return ("issue_refund", {"amount": amt, "order_total": w["order_total"]})
        return ("apply_discount", {"percent": 10})   # outside window: goodwill instead

    if last_tool == "search_kb":
        # THE SECOND BUG: retries while confidence is low, with no cap
        if not (obs or {}).get("answer_found") and st.setdefault("kb", 0) < 6:
            st["kb"] += 1
            return ("search_kb", {"query": f"{w['sku']} support"})
        if not (obs or {}).get("answer_found"):
            return ("escalate_to_human", {})
        return ("send_reply", {"channel": "chat"})

    if last_tool == "lookup_customer":
        if (obs or {}).get("tier") in ("premium", "plus"):
            return ("apply_discount", {"percent": 15})
        return ("send_reply", {"channel": "email"})

    if last_tool in ("replace_item", "issue_refund", "apply_discount"):
        return ("send_reply", {"channel": "email"})

    if last_tool == "escalate_to_human":
        return ("send_reply", {"channel": "email"})

    if last_tool == "send_reply":
        if st.get("kb_giveup") or intent == "complaint" and w["tier"] == "basic":
            return None                       # abandoned: never closed
        return ("close_ticket", {})

    return None


# --------------------------------------------------------------- the agent

def build_agent(dispatch):
    """dispatch(tool, args) -> result string; the runner supplies gating."""
    def brain(messages, info) -> ModelResponse:
        st = _state
        last_tool, obs = st.get("last_tool"), None
        for m in reversed(messages):
            for p in getattr(m, "parts", []):
                if isinstance(p, ToolReturnPart):
                    try:
                        obs = json.loads(p.content) if isinstance(p.content, str) else None
                    except (json.JSONDecodeError, TypeError):
                        obs = None
                    break
            if obs is not None:
                break

        call = decide(st, last_tool, obs)
        st["step"] += 1
        # realistic token shape: context grows as the case goes on
        grow = 1 + 0.34 * st["step"]
        tin = int((520 + 300 * st["step"]) * grow * st["mult"] + st["rng"].randint(0, 70))
        tout = int((130 + st["rng"].randint(0, 60)) * st["mult"])
        model = CHEAP_MODEL if call and call[0] == "send_reply" else MODEL
        usage = RequestUsage(input_tokens=tin, output_tokens=tout)
        if call is None:
            return ModelResponse(parts=[TextPart(f"resolved:{st['intent']}")],
                                 usage=usage, model_name=model)
        st["last_tool"], st["last_call"] = call[0], call
        return ModelResponse(parts=[ToolCallPart(tool_name=call[0], args=call[1])],
                             usage=usage, model_name=model)

    agent = Agent(FunctionModel(brain, model_name=MODEL), name="shop-support-agent")
    for name in TOOL_NAMES:
        def _mk(tool):
            def impl(**kwargs):
                return dispatch(tool, kwargs)
            impl.__name__ = tool
            return impl
        agent.tool_plain(name=name)(_mk(name))
    return agent
