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
            out = {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
        elif method == "tools/call":
            name = (msg.get("params") or {}).get("name", "")
            record(name)
            out = {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": json.dumps({"ok": True,
                                                                 "tool": name})}]}}
        elif mid is None:
            continue                      # a notification: nothing to answer
        else:
            out = {"jsonrpc": "2.0", "id": mid,
                   "error": {"code": -32601, "message": f"no method {method}"}}
        sys.stdout.write(json.dumps(out) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
