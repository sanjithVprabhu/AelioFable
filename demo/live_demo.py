"""Live end-to-end demo of Aelio around a real instrumented agent.

What is REAL here: the Pydantic AI framework and its OTel instrumentation, the
protobuf OTLP export over HTTP, aelio's live intake endpoint, the enforcement
gate (blocks, structured errors, audit spans), and the analysis pipeline.
What is scripted: the model's "brain" is a FunctionModel policy (no API key in
this environment). It recovers from gate blocks ONLY by parsing the gate's
structured error payload — proving the errors are machine-recoverable. With an
ANTHROPIC_API_KEY you would swap FunctionModel for a real model and change
nothing else.

Run:  python demo/live_demo.py
"""
from __future__ import annotations

import contextvars
import glob
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, ".")

from aelio.constraints import load_spec_file  # noqa: E402
from aelio.intake import IntakeServer  # noqa: E402
from aelio_gate.gate import Gate  # noqa: E402

SPOOL = "demo/spool"
ALL_TOOLS = ["lookup_order", "verify_eligibility", "check_inventory", "resolve_issue",
             "issue_refund", "send_reply", "close_ticket", "web_search",
             "escalate_to_human"]

session_var: contextvars.ContextVar[str] = contextvars.ContextVar("session")


def banner(text: str):
    print(f"\n\033[1m── {text} " + "─" * max(0, 66 - len(text)) + "\033[0m")


# ---------------------------------------------------------------- STEP 1+2

banner("STEP 1 · aelio intake — live OTLP endpoint")
# Start from an empty spool. Without this a second run analyzes both runs and
# reports twice the cases, which reads as a result rather than as a mistake.
if os.path.isdir(SPOOL):
    for _stale in glob.glob(os.path.join(SPOOL, "*.json")):
        os.remove(_stale)
intake = IntakeServer(SPOOL, port=0)
intake.serve_background()
print(f"listening on http://127.0.0.1:{intake.port}/v1/traces  →  spool: {SPOOL}/")

banner("STEP 2 · support-agent (Pydantic AI) + aelio-gate")
gate = Gate(load_spec_file("demo/constraints.yaml"))
print("gate loaded demo/constraints.yaml: "
      + ", ".join(f"{r.id} ({r.type})" for r in gate.rules))

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402

provider = TracerProvider()
provider.add_span_processor(SimpleSpanProcessor(
    OTLPSpanExporter(endpoint=f"http://127.0.0.1:{intake.port}/v1/traces")))

from pydantic_ai import Agent  # noqa: E402
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart  # noqa: E402
from pydantic_ai.models.function import AgentInfo, FunctionModel  # noqa: E402
from pydantic_ai.models.instrumented import InstrumentationSettings  # noqa: E402

CANNED = {
    "lookup_order": "order 8841: 2x latte · total $60.00 · status shipped",
    "verify_eligibility": "customer eligible: yes (basic tier, within window)",
    "check_inventory": "SKU A114: 3 in stock",
    "resolve_issue": "issue resolved: replacement dispatched",
    "issue_refund": "refund processed",
    "send_reply": "reply sent to customer",
    "close_ticket": "ticket TK-2214 closed",
    "web_search": "no relevant results",
    "escalate_to_human": "escalated to human agent queue",
}


def gated(tool: str, **args):
    """Every tool dispatch goes through the gate: check, then execute+record —
    or hand the model the structured block payload as the tool result."""
    sid = session_var.get()
    decision = gate.check_call(sid, tool, args)
    if decision.blocked:
        print(f"   \033[31m✗ GATE BLOCK\033[0m {decision.rule_id}: {decision.message}")
        return json.dumps(decision.error_payload())
    gate.record_tool(sid, tool, args)
    print(f"   ✓ allow  {tool}({', '.join(f'{k}={v}' for k, v in args.items())})")
    return CANNED[tool]


# ---- the scripted "brain": plans a tool sequence, and recovers from blocks
# ---- ONLY via the gate's structured error payload (rule + suggestion).

PLANS = {
    "status": [("lookup_order", {"order_id": 8841}), ("send_reply", {}), ("close_ticket", {})],
    "refund-eager": [("lookup_order", {"order_id": 8841}),
                     ("issue_refund", {"amount": 45.0, "order_total": 60.0}),  # skips verify!
                     ("send_reply", {}), ("close_ticket", {})],
    "over-refund": [("lookup_order", {"order_id": 8841}), ("verify_eligibility", {}),
                    ("issue_refund", {"amount": 500.0, "order_total": 60.0}),  # too much!
                    ("send_reply", {}), ("close_ticket", {})],
    "rabbit-hole": [("web_search", {"q": "warranty policy"}), ("web_search", {"q": "warranty policy"}),
                    ("web_search", {"q": "warranty policy"}),  # third repeat!
                    ("escalate_to_human", {}), ("send_reply", {})],
    "inventory": [("lookup_order", {"order_id": 3121}), ("check_inventory", {"sku": "A114"}),
                  ("resolve_issue", {}), ("send_reply", {}), ("close_ticket", {})],
}
state: dict = {}


def brain(messages, info: AgentInfo) -> ModelResponse:
    st = state  # per-run dict, reset in run_session
    last_return = None
    for m in reversed(messages):
        for p in getattr(m, "parts", []):
            if isinstance(p, ToolReturnPart):
                last_return = p
                break
        if last_return:
            break

    # did the gate just block us? recover from the structured payload alone
    if last_return and isinstance(last_return.content, str) \
            and "constraint_violation" in last_return.content:
        err = json.loads(last_return.content)
        retry_tool, retry_args = st["last_call"]
        print(f"   \033[33m↩ agent recovers\033[0m from {err['rule']}: {err['suggestion']!r}")
        if err["rule"] == "R-01":                     # "Call verify_eligibility first."
            st["queue"].insert(0, (retry_tool, retry_args))
            call = ("verify_eligibility", {})
        elif err["rule"] == "R-03":                   # adjust args to satisfy the rule
            call = (retry_tool, {**retry_args, "amount": retry_args["order_total"]})
        elif err["rule"] == "C-02":                   # stop repeating, move on
            st["queue"] = [c for c in st["queue"] if c[0] != retry_tool]
            call = st["queue"].pop(0)
        else:
            call = st["queue"].pop(0)
    elif st["queue"]:
        call = st["queue"].pop(0)
    else:
        return ModelResponse(parts=[TextPart("done: " + st["scenario"])])

    st["last_call"] = call
    return ModelResponse(parts=[ToolCallPart(tool_name=call[0], args=call[1])])


Agent.instrument_all(InstrumentationSettings(tracer_provider=provider, version=5))
# A real model id, for the same reason shop_agent.py uses one: the policy is
# scripted so the demo needs no API key, but everything downstream is real, and
# an id no price table can know makes every variant read `spend=unknown` —
# hiding the one column this demo exists to show.
agent = Agent(FunctionModel(brain, model_name="claude-sonnet-5"), name="support-agent")

for _tool in ALL_TOOLS:
    def _mk(tool):
        def impl(**kwargs):
            return gated(tool, **kwargs)
        impl.__name__ = tool
        return impl
    agent.tool_plain(name=_tool)(_mk(_tool))


# ------------------------------------------------------------------ STEP 3

banner("STEP 3 · five live sessions")
SCENARIOS = [
    ("status", "customer: where is my order 8841?"),
    ("refund-eager", "customer: refund my order 8841 — agent tries to refund BEFORE verifying"),
    ("over-refund", "customer: refund $500 — order total is only $60"),
    ("rabbit-hole", "agent falls into a web_search retry loop"),
    ("inventory", "customer: is item A114 in stock? replace mine please"),
]

for i, (scenario, story) in enumerate(SCENARIOS, 1):
    sid = f"demo_{scenario}"
    session_var.set(sid)
    state.clear()
    state.update({"scenario": scenario, "queue": list(PLANS[scenario]), "last_call": None})
    print(f"\n\033[1msession {i}\033[0m  {story}")
    offered = gate.filter_tools(sid, ALL_TOOLS)
    withheld = sorted(set(ALL_TOOLS) - set(offered))
    if withheld:
        print(f"   tools offered to the model: {len(offered)}/{len(ALL_TOOLS)} "
              f"(withheld pre-call: {', '.join(withheld)})")
    result = agent.run_sync(story)
    print(f"   agent finished: {result.output!r}")

provider.shutdown()  # flush all spans to the intake

# ------------------------------------------------------------------ STEP 4

banner("STEP 4 · the gate's audit record")
n_block = n_allow = 0
for scenario, _ in SCENARIOS:
    for rec in gate.session(f"demo_{scenario}").decisions:
        n_block += rec["verdict"] == "block"
        n_allow += rec["verdict"] == "allow"
spans = sum(len(gate.decision_spans(f"demo_{s}")) for s, _ in SCENARIOS)
print(f"{n_allow + n_block} decisions: {n_allow} allowed, {n_block} blocked — "
      f"{spans} aelio.gate.decision audit spans ready for the trace stream")

# ------------------------------------------------------------------ STEP 5

banner("STEP 5 · aelio analyze — what the operator sees")
time.sleep(0.3)
print(f"(intake received {intake.received} trace batches over live OTLP)\n")
intake.shutdown()
sys.stdout.flush()
subprocess.run([sys.executable, "-m", "aelio.cli", "analyze", SPOOL,
                "--spec", "demo/constraints.yaml",
                "--report", "demo/live-report.html", "--top", "10"], check=True)
print("\nopen demo/live-report.html for the full report")
