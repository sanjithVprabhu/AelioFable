"""The browser demo's business, OpenAI, and persistent analytics boundaries."""
import json
from types import SimpleNamespace

import pytest

from aelio.synth import generate, to_otlp_docs
from demo.shopapp import db, tools


def test_responses_tools_are_strict_and_flat():
    assert len(tools.OPENAI_TOOLS) == len(tools.REGISTRY)
    assert all(set(("type", "name", "description", "parameters", "strict"))
               <= set(tool) for tool in tools.OPENAI_TOOLS)
    assert all("function" not in tool for tool in tools.OPENAI_TOOLS)
    refund = next(tool for tool in tools.OPENAI_TOOLS if tool["name"] == "issue_refund")
    assert "order_total" in refund["parameters"]["required"]


def test_sqlite_tools_read_and_write_real_state(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "shop.db"))
    db.seed(force=True)
    order = tools.lookup_order(88401)
    assert order["id"] == 88401 and order["total"] > 0
    eligibility = tools.verify_eligibility(88401)
    assert eligibility["eligible"] is True
    result = tools.issue_refund(88401, order["total"], order["total"])
    assert result["refunded"] == order["total"]
    assert tools.lookup_order(88401)["status"] == "refunded"


class _Item:
    type = "function_call"
    name = "lookup_order"
    arguments = '{"order_id":88401}'
    call_id = "call_1"

    def model_dump(self, exclude_none=True):
        return {"type": self.type, "name": self.name,
                "arguments": self.arguments, "call_id": self.call_id}


class _Response:
    def __init__(self, output, text=""):
        self.output = output
        self.output_text = text
        self.model = "gpt-test"
        self.id = "resp-test"
        self.usage = SimpleNamespace(input_tokens=10, output_tokens=4,
                                     input_tokens_details=None)


def test_openai_responses_loop_executes_tool_then_answers(tmp_path, monkeypatch):
    from demo.shopapp.agent import Conversation
    import aelio.instrumentation as instr
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "shop.db"))
    db.seed(force=True)

    replies = iter([_Response([_Item()]), _Response([], "Order 88401 is shipped.")])
    calls = []
    llm_kwargs = []

    class Responses:
        def create(self, **kwargs):
            calls.append(kwargs)
            return next(replies)

    real_llm = instr.llm_call

    def capturing_llm(session_id, model, provider="openai", messages=None, tools=None):
        llm_kwargs.append({"messages": messages, "tools": tools})
        return real_llm(session_id, model, provider=provider,
                        messages=messages, tools=tools)

    fake = SimpleNamespace(responses=Responses())
    monkeypatch.setattr(Conversation, "_client", lambda self: fake)
    monkeypatch.setattr(instr, "llm_call", capturing_llm)
    # agent imported llm_call by name — patch the binding on the agent module too
    import demo.shopapp.agent as agent_mod
    monkeypatch.setattr(agent_mod, "llm_call", capturing_llm)

    convo = Conversation("test-session")
    result = convo.send("Where is order 88401?")

    assert result["reply"] == "Order 88401 is shipped."
    assert [step["tool"] for step in result["steps"]] == ["lookup_order"]
    assert any(item.get("type") == "function_call_output" for item in convo.items)
    assert calls[0]["store"] is False and calls[0]["tools"] == tools.OPENAI_TOOLS
    assert llm_kwargs and llm_kwargs[0]["messages"] is not None
    assert llm_kwargs[0]["tools"] is not None
    assert any(m.get("role") == "system" for m in llm_kwargs[0]["messages"]
               if isinstance(m, dict))


def test_accepted_batch_is_persisted_and_dashboard_reads_store(tmp_path, monkeypatch):
    pytest.importorskip("pyarrow")
    import demo.shopapp.server as server

    spool, store = tmp_path / "spool", tmp_path / "store"
    spool.mkdir()
    store.mkdir()
    monkeypatch.setattr(server, "SPOOL", spool)
    monkeypatch.setattr(server, "STORE", store)
    monkeypatch.setattr(server, "MANIFEST", store / "manifest.json")
    monkeypatch.setattr(server, "_stored_batches", set())

    cases, _ = generate(3, seed=902)
    doc = to_otlp_docs(cases)[0]
    root = doc["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    doc["resourceSpans"][0]["scopeSpans"][0]["spans"].append({
        "traceId": root["traceId"], "spanId": "e" * 16,
        "parentSpanId": root["spanId"], "name": "prompt user",
        "startTimeUnixNano": root["startTimeUnixNano"],
        "endTimeUnixNano": root["startTimeUnixNano"],
        "attributes": [
            {"key": "gen_ai.operation.name",
             "value": {"stringValue": "prompt"}},
            {"key": "aelio.prompt.role", "value": {"stringValue": "user"}},
            {"key": "aelio.prompt.text",
             "value": {"stringValue": "Where is my order?"}},
        ],
    })
    raw = spool / "traces-1-000001.json"
    raw.write_text(json.dumps(doc))
    server._persist_doc(doc, str(raw))
    server._persist_doc(doc, str(raw))

    stats = server.build_stats()
    assert stats["cases"] == 3
    assert stats["variants"]
    assert stats["prompts"] == 1
    assert any(p["text"] == "Where is my order?"
               for s in stats["sessions"] for p in s["prompts"])
    assert stats["store"]["parts"] == 1, "the manifest must make ingestion idempotent"
    assert stats["store"]["engine"] == "Parquet + DuckDB"

    detail = server.build_variant_detail(stats["variants"][0]["id"])
    assert detail is not None
    assert detail["nodes"][0]["kind"] == "start"
    assert detail["nodes"][-1]["kind"] == "end"
    assert all(edge["direction"] in {"forward", "retry"}
               for edge in detail["edges"])


def test_dashboard_exposes_clickable_variant_graph_and_prompts():
    from demo.shopapp.ui import DASH_HTML
    assert "openVariant(v.id)" in DASH_HTML
    assert "directed execution graph" in DASH_HTML
    assert "Member runs — click to open timeline" in DASH_HTML
    assert 'data-tab="console"' in DASH_HTML
    assert "/dashboard/console" in DASH_HTML


def test_analysis_console_renders_seven_screens(tmp_path, monkeypatch):
    pytest.importorskip("pyarrow")
    import demo.shopapp.server as server

    spool, store = tmp_path / "spool", tmp_path / "store"
    spool.mkdir()
    store.mkdir()
    monkeypatch.setattr(server, "SPOOL", spool)
    monkeypatch.setattr(server, "STORE", store)
    monkeypatch.setattr(server, "MANIFEST", store / "manifest.json")
    monkeypatch.setattr(server, "LEDGER", store / "actions.jsonl")
    monkeypatch.setattr(server, "_stored_batches", set())
    monkeypatch.setattr(server, "_analysis_cache", None)

    cases, _ = generate(4, seed=44)
    doc = to_otlp_docs(cases)[0]
    raw = spool / "traces-1-000001.json"
    raw.write_text(json.dumps(doc))
    server._persist_doc(doc, str(raw))

    html = server.build_analysis_console(force=True)
    for screen in ("overview", "cost", "reliability", "behaviour",
                   "policy", "sessions", "actions"):
        assert f'id="s-{screen}"' in html
        assert f'data-screen="{screen}"' in html
