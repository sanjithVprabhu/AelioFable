"""A plain OpenAI Responses API agent with SQLite-backed function tools.

Deliberately not an agent framework.  The official OpenAI SDK performs model
and tool selection; ``aelio.instrumentation`` provides the thin OTel bridge so
the full behavior is visible without capturing conversation content.
"""
from __future__ import annotations

import json
import os
import uuid

from aelio.instrumentation import (agent_run, llm_call, record_answer,
                                   record_prompt, record_response)
from . import tools

MODEL = os.environ.get("SHOP_MODEL", "gpt-4o-mini")
MAX_STEPS = int(os.environ.get("SHOP_MAX_STEPS", "10"))
RECORD_PROMPTS = os.environ.get("AELIO_RECORD_PROMPTS", "1").lower() not in {
    "0", "false", "no", "off"}

SYSTEM = """You are a support agent for an electronics shop.

Use the tools to answer. Rules you should follow:
- Look up an order before acting on it.
- Verify eligibility before issuing any refund.
- Never refund more than the order total.
- If the policy knowledge base does not answer after two tries, escalate.
- Open a ticket for anything you cannot resolve, and close it when resolved.

Be brief. When you have the answer, reply in one or two sentences."""


class Conversation:
    """One chat session = one Aelio case."""

    def __init__(self, session_id: str | None = None, gate=None):
        self.id = session_id or f"chat_{uuid.uuid4().hex[:12]}"
        # Local conversation state is sent with store=False. This keeps the
        # demo independent of server-side response retention and makes every
        # tool-call item visible in one inspectable list.
        self.items: list[dict] = []
        self.gate = gate
        self.turns = 0

    def _client(self):
        from openai import OpenAI
        return OpenAI()

    def send(self, text: str) -> dict:
        """Run one user turn to completion. Returns the reply and a trace of
        what the agent did, for the chat UI to show."""
        self.turns += 1
        self.items.append({"role": "user", "content": text})
        steps: list[dict] = []
        client = self._client()

        with agent_run(self.id, "shop-support") as root:
            if RECORD_PROMPTS:
                if self.turns == 1:
                    record_prompt(self.id, SYSTEM, role="developer")
                record_prompt(self.id, text, role="user")
            reply = "(no reply)"
            for _ in range(MAX_STEPS):
                available = tools.OPENAI_TOOLS
                if self.gate is not None:
                    names = self.gate.filter_tools(
                        self.id, [tool["name"] for tool in tools.OPENAI_TOOLS])
                    available = [tool for tool in tools.OPENAI_TOOLS
                                 if tool["name"] in names]

                # Record the exact context + tool set the model was offered so
                # Aelio can reconstruct turn-start state and sphere timelines.
                messages_for_ctx = (
                    [{"role": "system", "content": SYSTEM}, *self.items])
                with llm_call(self.id, MODEL, messages=messages_for_ctx,
                              tools=available) as llm_span:
                    resp = client.responses.create(
                        model=MODEL,
                        instructions=SYSTEM,
                        input=self.items,
                        tools=available,
                        tool_choice="auto",
                        parallel_tool_calls=True,
                        store=False,
                    )
                    tin, tout = record_response(llm_span, resp)
                if self.gate is not None:
                    self.gate.record_llm(self.id, tin, tout)

                output_items = [item.model_dump(exclude_none=True)
                                for item in resp.output]
                self.items.extend(output_items)
                calls = [item for item in resp.output
                         if getattr(item, "type", None) == "function_call"]
                if not calls:
                    reply = resp.output_text or "(no reply)"
                    break

                for tc in calls:
                    name = tc.name
                    try:
                        args = json.loads(tc.arguments or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    result = tools.call(name, args, gate=self.gate, session=self.id)
                    blocked = isinstance(result, dict) and \
                        result.get("error") == "constraint_violation"
                    steps.append({"tool": name, "args": args, "result": result,
                                  "blocked": blocked})
                    self.items.append({
                        "type": "function_call_output",
                        "call_id": tc.call_id,
                        "output": json.dumps(result, default=str)[:4000],
                    })
            else:
                reply = "I couldn't finish that within the step limit."

            if RECORD_PROMPTS:
                # The other half of the conversation. Without it a trajectory
                # is a tool sequence, and only what the customer said is
                # searchable — never what the agent actually told them.
                record_answer(self.id, reply)

            root.set_attribute("aelio.outcome",
                               "resolved" if steps or reply else "abandoned")

        return {"session": self.id, "reply": reply, "steps": steps,
                "turn": self.turns}
