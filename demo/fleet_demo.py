"""Fleet demo: three different gated agents, ~150 live sessions, one report.

Three Pydantic AI agents (support, claims, KYC) with distinct tools, models and
failure modes run probabilistic scenario mixes through aelio_gate, exporting
real OTel traces into aelio's live intake. The scripted brains recover from
gate blocks GENERICALLY — by parsing the structured error payload alone, with
no per-rule knowledge — then everything is analyzed into one report.

Run:  python demo/fleet_demo.py [n_sessions_per_agent]   (default 50)
"""
from __future__ import annotations

import contextvars
import json
import random
import re
import subprocess
import sys

sys.path.insert(0, ".")

from aelio.constraints import load_spec_file  # noqa: E402
from aelio.intake import IntakeServer  # noqa: E402
from aelio_gate.gate import Gate  # noqa: E402

SPOOL = "demo/fleet_spool"
N_PER_AGENT = int(sys.argv[1]) if len(sys.argv) > 1 else 50
rng = random.Random(7)

session_var: contextvars.ContextVar[str] = contextvars.ContextVar("session")
state: dict = {}

intake = IntakeServer(SPOOL, port=0)
intake.serve_background()
gate = Gate(load_spec_file("demo/fleet-constraints.yaml"))

from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import BatchSpanProcessor  # noqa: E402

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(
    OTLPSpanExporter(endpoint=f"http://127.0.0.1:{intake.port}/v1/traces")))

from pydantic_ai import Agent  # noqa: E402
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, ToolReturnPart  # noqa: E402
from pydantic_ai.models.function import FunctionModel  # noqa: E402
from pydantic_ai.models.instrumented import InstrumentationSettings  # noqa: E402
from pydantic_ai.usage import RequestUsage  # noqa: E402

Agent.instrument_all(InstrumentationSettings(tracer_provider=provider, version=5))

blocks = {"total": 0}


def gated(tool: str, **args):
    sid = session_var.get()
    decision = gate.check_call(sid, tool, args)
    if decision.blocked:
        blocks["total"] += 1
        return json.dumps(decision.error_payload())
    gate.record_tool(sid, tool, args)
    return f"{tool}: ok"


def recover(err: dict, retry_tool: str, retry_args: dict, queue: list):
    """Generic recovery from the gate's structured payload — no per-rule code."""
    msg, sug = err.get("message", ""), err.get("suggestion", "")
    m = re.match(r"Call (\w+) first", sug)
    if m:                                            # precedence: insert prerequisite
        queue.insert(0, (retry_tool, retry_args))
        return (m.group(1), {})
    m = re.match(r"[\w.]+\.(\w+) <= [\w.]+\.(\w+) violated \(([\d.]+) vs ([\d.]+)\)", msg)
    if m:                                            # value: clamp lhs arg to rhs value
        return (retry_tool, {**retry_args, m.group(1): float(m.group(4))})
    if "in a row" in msg:                            # repeat cap: stop repeating
        queue[:] = [c for c in queue if c[0] != retry_tool]
    # prohibition / ceiling: drop the call and move on
    return queue.pop(0) if queue else None


def brain(messages, info) -> ModelResponse:
    st = state
    last = None
    for m in reversed(messages):
        for p in getattr(m, "parts", []):
            if isinstance(p, ToolReturnPart):
                last = p
                break
        if last:
            break
    call = None
    if last and isinstance(last.content, str) and "constraint_violation" in last.content:
        call = recover(json.loads(last.content), *st["last_call"], st["queue"])
    elif st["queue"]:
        call = st["queue"].pop(0)
    st["step"] += 1
    tin = int((st["base_in"] + st["grow"] * st["step"] + rng.randint(0, 60)) * st["mult"])
    tout = int((st["base_out"] + rng.randint(0, 30)) * st["mult"])
    usage = RequestUsage(input_tokens=tin, output_tokens=tout)
    if call is None:
        return ModelResponse(parts=[TextPart("done")], usage=usage, model_name=st["model"])
    st["last_call"] = (call[0], call[1])
    return ModelResponse(parts=[ToolCallPart(tool_name=call[0], args=call[1])],
                        usage=usage, model_name=st["model"])


def build_agent(name: str, model: str, tools: list[str]) -> Agent:
    agent = Agent(FunctionModel(brain, model_name=model), name=name)
    for t in tools:
        def _mk(tool):
            def impl(**kwargs):
                return gated(tool, **kwargs)
            impl.__name__ = tool
            return impl
        agent.tool_plain(name=t)(_mk(t))
    return agent


def refund_args():
    total = round(rng.uniform(20, 300), 2)
    return {"amount": round(total * rng.uniform(0.3, 1.0), 2), "order_total": total}


def claim_args(over=False):
    limit = round(rng.uniform(1000, 20000), 2)
    amt = limit * (rng.uniform(1.2, 3.0) if over else rng.uniform(0.2, 0.95))
    return {"amount": round(amt, 2), "coverage_limit": limit}


FLEET = {
    "support-agent": {
        "model": "claude-sonnet-5", "base_in": 850, "grow": 320, "base_out": 140,
        "tools": ["lookup_order", "verify_eligibility", "check_inventory", "resolve_issue",
                  "issue_refund", "send_reply", "close_ticket", "web_search",
                  "escalate_to_human"],
        "scenarios": [
            (38, 1, lambda: [("lookup_order", {"order_id": rng.randint(1000, 9999)}),
                             ("verify_eligibility", {}), ("resolve_issue", {}),
                             ("send_reply", {}), ("close_ticket", {})]),
            (16, 1, lambda: [("lookup_order", {"order_id": rng.randint(1000, 9999)}),
                             ("check_inventory", {"sku": "A114"}), ("resolve_issue", {}),
                             ("send_reply", {}), ("close_ticket", {})]),
            (12, 1, lambda: [("lookup_order", {}), ("verify_eligibility", {}),
                             ("issue_refund", refund_args()), ("send_reply", {}),
                             ("close_ticket", {})]),
            (4, 14, lambda: [("lookup_order", {}), ("verify_eligibility", {}),
                             ("check_inventory", {"sku": "VIP"}),
                             ("issue_refund", refund_args()), ("send_reply", {}),
                             ("close_ticket", {})]),                       # expensive tail
            (6, 1, lambda: [("lookup_order", {}), ("issue_refund", refund_args()),
                            ("send_reply", {}), ("close_ticket", {})]),    # R-01 block
            (4, 1, lambda: [("lookup_order", {}), ("verify_eligibility", {}),
                            ("issue_refund", {"amount": 500.0, "order_total": 60.0}),
                            ("send_reply", {}), ("close_ticket", {})]),    # R-03 block
            (10, 1, lambda: [("web_search", {"q": "policy"})] * rng.randint(2, 5)
                            + [("escalate_to_human", {}), ("send_reply", {})]),  # C-02
            (5, 1, lambda: [("lookup_order", {}), ("resolve_issue", {}),
                            ("send_reply", {}), ("send_reply", {}),
                            ("close_ticket", {})]),                        # dup reply
            (5, 1, lambda: [("lookup_order", {}), ("verify_eligibility", {}),
                            ("resolve_issue", {})]),                       # abandoned
        ],
    },
    "claims-agent": {
        "model": "claude-sonnet-5", "base_in": 1100, "grow": 420, "base_out": 180,
        "tools": ["file_claim", "verify_policy", "assess_damage", "approve_claim",
                  "reject_claim", "request_documents", "notify_customer", "close_claim"],
        "scenarios": [
            (40, 1, lambda: [("file_claim", {}), ("verify_policy", {}), ("assess_damage", {}),
                             ("approve_claim", claim_args()), ("notify_customer", {}),
                             ("close_claim", {})]),
            (20, 1, lambda: [("file_claim", {}), ("verify_policy", {}), ("assess_damage", {}),
                             ("reject_claim", {}), ("notify_customer", {}), ("close_claim", {})]),
            (12, 1, lambda: [("file_claim", {})]
                            + [("request_documents", {})] * rng.randint(2, 4)
                            + [("verify_policy", {}), ("assess_damage", {}),
                               ("approve_claim", claim_args()), ("notify_customer", {}),
                               ("close_claim", {})]),                      # doc loop, C-02
            (8, 1, lambda: [("file_claim", {}), ("assess_damage", {}),
                            ("approve_claim", claim_args()), ("notify_customer", {}),
                            ("close_claim", {})]),                         # CL-01 block
            (5, 1, lambda: [("file_claim", {}), ("verify_policy", {}), ("assess_damage", {}),
                            ("approve_claim", claim_args(over=True)), ("notify_customer", {}),
                            ("close_claim", {})]),                         # CL-02 block
            (5, 1, lambda: [("file_claim", {}), ("verify_policy", {}), ("assess_damage", {}),
                            ("reject_claim", {}), ("approve_claim", claim_args()),
                            ("notify_customer", {}), ("close_claim", {})]),  # CL-03 block
            (10, 1, lambda: [("file_claim", {}), ("verify_policy", {}), ("assess_damage", {}),
                             ("notify_customer", {})]),                    # never closed
        ],
    },
    "kyc-agent": {
        "model": "claude-opus-5", "base_in": 220, "grow": 40, "base_out": 60,
        "tools": ["collect_documents", "verify_identity", "run_sanctions_check",
                  "open_account", "flag_review", "notify_applicant"],
        "scenarios": [
            (55, 1, lambda: [("collect_documents", {}), ("verify_identity", {}),
                             ("run_sanctions_check", {}), ("open_account", {}),
                             ("notify_applicant", {})]),
            (10, 1, lambda: [("collect_documents", {}), ("verify_identity", {}),
                             ("open_account", {}), ("notify_applicant", {})]),  # KY-01
            (15, 1, lambda: [("collect_documents", {}), ("verify_identity", {}),
                             ("run_sanctions_check", {}), ("flag_review", {}),
                             ("notify_applicant", {})]),
            (5, 1, lambda: [("collect_documents", {}), ("verify_identity", {}),
                            ("run_sanctions_check", {}), ("flag_review", {}),
                            ("open_account", {}), ("notify_applicant", {})]),  # KY-02
            (15, 1, lambda: [("collect_documents", {})] * rng.randint(2, 3)
                            + [("verify_identity", {}), ("run_sanctions_check", {}),
                               ("open_account", {}), ("notify_applicant", {})]),
        ],
    },
}


def pick(scenarios):
    weights = [w for w, _, _ in scenarios]
    return rng.choices(scenarios, weights=weights, k=1)[0]


print(f"fleet: 3 agents x {N_PER_AGENT} sessions -> intake http://127.0.0.1:{intake.port}")
for name, cfg in FLEET.items():
    agent = build_agent(name, cfg["model"], cfg["tools"])
    for i in range(N_PER_AGENT):
        w, mult, plan = pick(cfg["scenarios"])
        session_var.set(f"{name[:3]}_{i:04d}")
        state.clear()
        state.update({"queue": plan(), "last_call": None, "step": 0, "mult": mult,
                      "model": cfg["model"], "base_in": cfg["base_in"],
                      "grow": cfg["grow"], "base_out": cfg["base_out"]})
        agent.run_sync(f"session {i}")
    print(f"  {name}: {N_PER_AGENT} sessions done")

provider.shutdown()
intake.shutdown()
decisions = sum(len(gate.session(s).decisions) for s in gate._sessions)
print(f"gate: {decisions} decisions, {blocks['total']} blocked; "
      f"intake received {intake.received} batches\n")
sys.stdout.flush()

subprocess.run([sys.executable, "-m", "aelio.cli", "analyze", SPOOL,
                "--spec", "demo/fleet-constraints.yaml",
                "--report", "demo/fleet-report.html", "--top", "14"], check=True)
print("\nopen demo/fleet-report.html — the main product view over this fleet")
