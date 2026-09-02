"""Transport-agnostic MCP-style proxy core.

`handle()` speaks JSON-RPC-shaped dicts for the two methods that matter —
tools/list (filtered pre-call) and tools/call (checked post-request) — and
forwards allowed calls to an injected backend. Wire it to stdio or HTTP by
feeding it parsed messages; the enforcement logic lives here either way, so a
transport adapter stays a thin shell.
"""
from __future__ import annotations

import json
from typing import Callable

from .gate import Gate

Backend = Callable[[str, dict], dict]     # (tool_name, arguments) -> result dict


class GateProxy:
    def __init__(self, gate: Gate, list_tools: Callable[[], list[str]],
                 call_tool: Backend):
        self.gate = gate
        self._list_tools = list_tools
        self._call_tool = call_tool

    def handle(self, session_id: str, request: dict) -> dict:
        method = request.get("method")
        rid = request.get("id")
        if method == "tools/list":
            tools = self.gate.filter_tools(session_id, self._list_tools())
            return {"jsonrpc": "2.0", "id": rid,
                    "result": {"tools": [{"name": t} for t in tools]}}
        if method == "tools/call":
            params = request.get("params") or {}
            tool = params.get("name", "")
            args = params.get("arguments") or {}
            decision = self.gate.check_call(session_id, tool, args)
            if decision.blocked:
                # structured, recoverable: the model reads this and adapts
                return {"jsonrpc": "2.0", "id": rid, "result": {
                    "isError": True,
                    "content": [{"type": "text",
                                 "text": json.dumps(decision.error_payload())}]}}
            result = self._call_tool(tool, args)
            self.gate.record_tool(session_id, tool, args)
            return {"jsonrpc": "2.0", "id": rid, "result": result}
        return {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"method {method!r} not proxied"}}
