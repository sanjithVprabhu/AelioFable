#!/usr/bin/env python3
"""A minimal MCP tool server over stdio, for testing the gate end to end.

Records every tool it actually executed to the path in AELIO_TEST_CALLS, so a
test can assert that a blocked call never reached it.
"""
import json
import os
import sys

TOOLS = [
    {"name": "lookup_order", "description": "Look up an order"},
    {"name": "verify_eligibility", "description": "Check refund eligibility"},
    {"name": "issue_refund", "description": "Refund an order"},
    {"name": "close_ticket", "description": "Close the ticket"},
    {"name": "escalate_to_human", "description": "Escalate"},
]
CALLS = os.environ.get("AELIO_TEST_CALLS")
# Richer inventory (schemas, annotations, a page cursor) to prove observe mode
# forwards it byte-for-byte.
RICH_TOOLS = [dict(t, inputSchema={"type": "object", "properties": {
    "order_id": {"type": "string"}}}, annotations={"readOnlyHint": i % 2 == 0})
    for i, t in enumerate(TOOLS)]


def outcome(name, mode, params):
    """The tool result; `mode` (an argument) picks a failure shape for tests."""
    order = (params.get("arguments") or {}).get("order_id")
    if mode in ("eligible", "ineligible"):
        body = {"order_id": order, "eligible": mode == "eligible"}
        return {"structuredContent": body,
                "content": [{"type": "text", "text": json.dumps(body)}]}
    if mode == "is_error":
        return {"isError": True, "content": [{"type": "text", "text": "lookup failed"}]}
    if mode == "prose":
        return {"content": [{"type": "text", "text": "Looks eligible to me!"}]}
    if mode == "malformed":
        return {"content": [{"type": "text", "text": "{\"eligible\": tru"}]}
    return {"content": [{"type": "text", "text": json.dumps({"ok": True, "tool": name})}]}


def record(name):
    if CALLS:
        with open(CALLS, "a") as f:
            f.write(name + "\n")


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        method, mid = msg.get("method"), msg.get("id")
        if method == "initialize":
            out = {"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": "2025-06-18",
                "serverInfo": {"name": "fake-shop", "version": "1.0"}}}
        elif method == "tools/list":
            result = {"tools": TOOLS}
            if os.environ.get("AELIO_TEST_RICH_LIST"):
                result = {"tools": RICH_TOOLS, "nextCursor": "page-2"}
            out = {"jsonrpc": "2.0", "id": mid, "result": result}
        elif method == "tools/call":
            params = msg.get("params") or {}
            name = params.get("name", "")
            record(name)
            mode = (params.get("arguments") or {}).get("mode")
            out = {"jsonrpc": "2.0", "id": mid, "result": outcome(name, mode, params)}
            if mode == "rpc_error":
                out = {"jsonrpc": "2.0", "id": mid,
                       "error": {"code": -32000, "message": "upstream failure"}}
        elif mid is None:
            continue                      # a notification: nothing to answer
        else:
            out = {"jsonrpc": "2.0", "id": mid,
                   "error": {"code": -32601, "message": f"no method {method}"}}
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
