"""The console API.

Driven over real HTTP against a real store — the endpoints are what a browser
will call, so testing the Python underneath them would leave the part that
breaks untested.
"""
import json
import urllib.request

import pytest

from aelio.console import Console, ConsoleServer
from aelio.embed import HashingEmbedder
from aelio.events import flatten
from aelio.index import build_index
from aelio.messages import content_hash, encode_context, hashes_for
from aelio.store import write_parquet

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

SYS = "You are a support agent."


def _a(k, v):
    return {"key": k, "value": {"stringValue": v}}


def _span(name, op, ts, sid, attrs, conv, tid, dur=5_000_000):
    return {"name": name, "traceId": tid, "spanId": sid,
            "startTimeUnixNano": ts, "endTimeUnixNano": ts + dur,
            "attributes": [_a("gen_ai.operation.name", op),
                           _a("session.id", conv), *attrs]}


def _run_spans(conv, tid, question, answer, tools):
    ctx = [("system", SYS), ("user", question)]
    spans = [
        _span("agent", "invoke_agent", 1, f"{tid}r", [
            _a("gen_ai.conversation.id", conv)], conv, tid, dur=90_000_000),
        _span("prompt user", "prompt", 2, f"{tid}u", [
            _a("aelio.prompt.role", "user"), _a("aelio.prompt.text", question)],
            conv, tid),
        _span("prompt assistant", "prompt", 80, f"{tid}a", [
            _a("aelio.prompt.role", "assistant"), _a("aelio.prompt.text", answer)],
            conv, tid),
    ]
    for role, text in ctx:
        spans.append(_span(f"context {role}", "context_message", 3,
                           f"{tid}c{abs(hash(text)) % 997}", [
                               _a("aelio.message.hash", content_hash(role, text)),
                               _a("aelio.prompt.role", role),
                               _a("aelio.prompt.text", text)], conv, tid))
    for i, tool in enumerate(tools):
        spans.append(_span("chat m", "chat", 10 + i * 20, f"{tid}l{i}", [
            _a("gen_ai.request.model", "claude-sonnet-5"),
            {"key": "gen_ai.usage.input_tokens", "value": {"intValue": 900}},
            {"key": "gen_ai.usage.output_tokens", "value": {"intValue": 80}},
            _a("aelio.context.hashes", encode_context(hashes_for(ctx)))],
            conv, tid, dur=8_000_000))
        spans.append(_span(f"execute_tool {tool}", "execute_tool",
                           15 + i * 20, f"{tid}t{i}", [
                               _a("gen_ai.tool.name", tool),
                               _a("gen_ai.tool.call.arguments", '{"order_id":1}')],
                           conv, tid, dur=3_000_000))
    return spans


GOOD = ["lookup_order", "verify_eligibility", "issue_refund"]
BAD = ["lookup_order", "issue_refund"]


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("console")
    spans = []
    spans += _run_spans("c1", "t1", "I want a refund", "Refunded.", GOOD)
    spans += _run_spans("c2", "t2", "refund my order please", "Refunded.", GOOD)
    spans += _run_spans("c3", "t3", "urgent refund now", "Refunded.", BAD)
    spans += _run_spans("c4", "t4", "where is my parcel", "In transit.",
                        ["lookup_order", "check_shipping"])
    events, _ = flatten([{"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}])
    store = str(tmp / "e.parquet")
    write_parquet(events, store)
    vpath = str(tmp / "e.vectors.parquet")
    emb = HashingEmbedder(dim=512)
    build_index(store, vpath, emb)

    srv = ConsoleServer(Console(store, vpath, emb), port=0)
    srv.serve_background()
    yield srv
    srv.shutdown()


def get(srv, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}{path}",
                                timeout=10) as r:
        return r.status, json.loads(r.read())


# ------------------------------------------------------------- the page

def test_the_page_is_served_and_self_contained(served):
    with urllib.request.urlopen(f"http://127.0.0.1:{served.port}/", timeout=10) as r:
        body = r.read().decode()
    assert r.status == 200
    assert "<title>Aelio Console</title>" in body
    assert "/api/search" in body and "/api/turn" in body
    assert "/api/spheres" in body
    assert "http://" not in body.split("<script>")[0], "no external assets"


def test_healthz(served):
    assert get(served, "/healthz")[1]["status"] == "ok"


# ------------------------------------------------------------ overview

def test_overview_ranks_every_behaviour_with_its_cost_and_latency(served):
    _, d = get(served, "/api/overview")
    assert d["runs"] == 4 and d["variants"] == 3 and d["indexed"] is True
    assert d["turns"] == 4 and d["conversations"] >= 1
    assert "glossary" in d and d["glossary"]["turn"]
    paths = [b["path"] for b in d["behaviours"]]
    assert GOOD in paths and BAD in paths
    top = d["behaviours"][0]
    for key in ("variant", "share", "spend", "tokens_med", "turns_med",
                "latency_p50_ms", "latency_p95_ms", "failed_runs", "tools"):
        assert key in top, key
    assert top["latency_p50_ms"] > 0
    assert top["tools"][0]["per_run"] > 0


def test_shares_sum_to_one(served):
    _, d = get(served, "/api/overview")
    assert sum(b["share"] for b in d["behaviours"]) == pytest.approx(1.0, abs=1e-6)


# -------------------------------------------------------------- search

def test_search_returns_the_cross_tab(served):
    _, d = get(served, "/api/search?q=refund+my+money")
    assert d["matched"] >= 2
    assert d["cells"], "a question with no cells is a broken join"
    assert "spheres" in d and "ungrouped_turns" in d and "soft_clusters" in d
    assert "matched" in d["summary"].lower() or "sphere" in d["summary"].lower()
    cell = d["cells"][0]
    assert cell["questions"] and cell["runs_matched"] >= 1
    assert "path" in cell and "latency_p50_ms" in cell


def test_index_mismatch_is_a_soft_error_not_500(tmp_path):
    """Wrong embedder must not 500 the browser — surface a readable error."""
    spans = _run_spans("c1", "t1", "refund please", "ok", GOOD)
    events, _ = flatten([{"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}])
    store = str(tmp_path / "e.parquet")
    write_parquet(events, store)
    vpath = str(tmp_path / "e.vectors.parquet")
    emb = HashingEmbedder(dim=64)
    build_index(store, vpath, emb)
    # Serve with a different hashing dim → IndexMismatch
    srv = ConsoleServer(Console(store, vpath, HashingEmbedder(dim=128)), port=0)
    srv.serve_background()
    try:
        status, d = get(srv, "/api/search?q=refund")
        assert status == 200
        assert d["cells"] == [] and "rebuild the index" in (d.get("error") or "")
    finally:
        srv.shutdown()


def test_one_question_answered_two_ways_is_flagged_divergent(served):
    _, d = get(served, "/api/search?q=refund")
    if d["matched"] >= 2 and len(d["cells"]) > 1:
        assert d["divergent"] is True
        paths = [c["path"] for c in d["cells"]]
        assert GOOD in paths and BAD in paths


def test_an_empty_query_is_not_an_error(served):
    status, d = get(served, "/api/search?q=")
    assert status == 200 and "cells" in d


def test_search_without_an_index_says_so_rather_than_failing(tmp_path):
    spans = _run_spans("c1", "t1", "hello", "hi", ["lookup_order"])
    events, _ = flatten([{"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}])
    store = str(tmp_path / "e.parquet")
    write_parquet(events, store)
    srv = ConsoleServer(Console(store, str(tmp_path / "missing.parquet"),
                                HashingEmbedder(dim=32)), port=0)
    srv.serve_background()
    try:
        _, d = get(srv, "/api/search?q=anything")
        assert d["cells"] == [] and "aelio index" in d["error"]
        # and the overview still works, so the console is usable un-indexed
        _, o = get(srv, "/api/overview")
        assert o["indexed"] is False and o["runs"] == 1
    finally:
        srv.shutdown()


# ----------------------------------------------------------- run detail

def test_a_run_opens_with_its_conversation_and_every_step(served):
    _, d = get(served, "/api/search?q=refund+my+money")
    run_id = d["cells"][0]["sample_runs"][0]
    _, r = get(served, f"/api/run?id={urllib.parse.quote(run_id)}")
    assert r["run"] == run_id
    assert r["question"] and r["answer"]
    assert r["turns"], "a run with no turns is a broken timeline"
    kinds = {s["kind"] for t in r["turns"] for s in t["steps"]}
    assert "call_llm" in kinds and "execute_tool" in kinds
    tool = next(s for t in r["turns"] for s in t["steps"]
                if s["kind"] == "execute_tool")
    assert tool["args"] and tool["latency_ms"] > 0


def test_a_model_step_carries_the_context_it_was_sent(served):
    _, d = get(served, "/api/overview")
    run_id = d["behaviours"][0]["sample_runs"][0]
    _, r = get(served, f"/api/run?id={urllib.parse.quote(run_id)}")
    llm = next(s for t in r["turns"] for s in t["steps"] if s["kind"] == "call_llm")
    roles = [role for role, _ in llm["context"]]
    assert "system" in roles and "user" in roles


def test_an_unknown_run_reports_rather_than_crashes(served):
    _, r = get(served, "/api/run?id=nope%230")
    assert "error" in r and "nope" in r["error"]


def test_a_bad_request_returns_a_readable_error(served):
    """A console that 500s with an empty body cannot be debugged from the
    browser it is being read in."""
    try:
        urllib.request.urlopen(
            f"http://127.0.0.1:{served.port}/api/search?q=x&blend=notanumber",
            timeout=10)
        raise AssertionError("expected an error status")
    except urllib.error.HTTPError as e:
        assert e.code == 500
        assert "ValueError" in json.loads(e.read())["error"]


def test_unknown_paths_404(served):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{served.port}/nope", timeout=10)
        raise AssertionError("expected 404")
    except urllib.error.HTTPError as e:
        assert e.code == 404


def test_the_console_names_the_embedder_that_built_the_index(served):
    """A lexical index ranks by shared words and cannot match a paraphrase.
    Whoever is reading rankings has to be told that, in the UI, not in a
    README they will never open."""
    _, d = get(served, "/api/overview")
    ix = d["index"]
    assert ix["ready"] is True
    assert ix["models"] == ["hashing-512"]
    assert ix["semantic"] is False
    assert "cannot match a paraphrase" in ix["note"]
    assert "--embedder openai" in ix["note"]


def test_an_unindexed_console_reports_no_index_rather_than_pretending(tmp_path):
    spans = _run_spans("c1", "t1", "hello", "hi", ["lookup_order"])
    events, _ = flatten([{"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}])
    store = str(tmp_path / "e.parquet")
    write_parquet(events, store)
    srv = ConsoleServer(Console(store, str(tmp_path / "none.parquet")), port=0)
    srv.serve_background()
    try:
        _, d = get(srv, "/api/overview")
        assert d["index"] == {"ready": False, "models": [], "semantic": False}
    finally:
        srv.shutdown()


# ------------------------------------------------ turn / spheres / nested

def test_turn_timeline_includes_prompt_spans(served):
    _, d = get(served, "/api/overview")
    turn_id = d["behaviours"][0]["sample_runs"][0]
    _, r = get(served, f"/api/turn?id={urllib.parse.quote(turn_id)}")
    assert r["turn"] == turn_id
    assert r["conversation_id"]
    assert r.get("spans"), "timeline must list spans"
    kinds = {s["kind"] for s in r["spans"]}
    assert "prompt" in kinds and "call_llm" in kinds and "execute_tool" in kinds
    assert r["tokens_in"] >= 0 and r["tokens_out"] >= 0


def test_create_and_open_named_sphere(served):
    _, d = get(served, "/api/search?q=refund")
    keys = [h["turn"] for h in d.get("hits") or []][:2]
    if len(keys) < 2:
        keys = [c["sample_runs"][0] for c in d.get("cells") or [] if c.get("sample_runs")][:2]
    assert len(keys) >= 2
    body = json.dumps({"label": "Refund tickets", "exemplar_keys": keys}).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{served.port}/api/spheres",
        data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        created = json.loads(resp.read())
    assert "sphere" in created and created["sphere"]["sphere_id"]
    sid = created["sphere"]["sphere_id"]
    _, detail = get(served, f"/api/spheres/{urllib.parse.quote(sid)}")
    assert detail["label"] == "Refund tickets"
    assert len(detail["members"]) >= 2
    assert "variants" in detail and "trends" in detail


def test_conversation_lists_turns_with_state(served):
    _, d = get(served, "/api/overview")
    turn_id = d["behaviours"][0]["sample_runs"][0]
    conv = turn_id.rsplit("#", 1)[0]
    _, c = get(served, f"/api/conversation?id={urllib.parse.quote(conv)}")
    assert c["conversation_id"] == conv
    assert c["n_turns"] >= 1
    assert c["turns"][0]["turn"]


def test_nested_search_filters_by_conversation(served):
    _, d = get(served, "/api/search?q=refund")
    hit = (d.get("hits") or [None])[0]
    if not hit:
        pytest.skip("no refund hits")
    conv = hit["conversation_id"]
    _, nested = get(served, f"/api/search?q=refund&conversation={urllib.parse.quote(conv)}")
    assert nested.get("conversation_filter") == conv
    for h in nested.get("hits") or []:
        assert h["conversation_id"] == conv


def test_sphere_suggestions_endpoint(served):
    _, d = get(served, "/api/spheres/suggest")
    assert "suggestions" in d
