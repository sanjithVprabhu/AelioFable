"""MCP prerequisites are successful, task- and resource-scoped facts; observe never edits."""
from aelio.constraints import Rule
from aelio_gate.gate import Gate
from aelio_gate.server import StdioGateServer

RULE = Rule("verify_first", "precedence", {"require": "verify_eligibility",
                                           "before": "issue_refund"})
TOOLS = [{"name": "verify_eligibility", "inputSchema": {"type": "object"}},
         {"name": "issue_refund", "inputSchema": {"type": "object"}, "annotations": {"x": 1}}]


def test_observe_mode_forwards_the_full_tool_inventory():
    server = StdioGateServer(Gate([RULE]), [], observe=True)
    server.on_client_message({"id": 1, "method": "tools/list",
                              "params": {"_meta": {"aelio/session": "S"}}})
    listed = server.on_upstream_message({"id": 1, "result": {"tools": TOOLS,
                                                             "nextCursor": "c2"}}, {})
    assert listed["result"]["tools"] == TOOLS
    assert listed["result"]["nextCursor"] == "c2"


def test_failed_verification_never_authorizes_a_refund():
    gate = Gate([RULE])
    server = StdioGateServer(gate, [])
    server.on_upstream_message(
        {"id": 2, "result": {"isError": True,
                             "content": [{"type": "text", "text": "verification failed"}]}},
        {2: ("S", "verify_eligibility", {"order_id": "1"})})
    assert gate.check_call("S", "issue_refund", {"order_id": "1"}).verdict == "block"
    assert gate.check_call("S", "issue_refund", {"order_id": "2"}).verdict == "block"
