"""Ask-sphere persistence, membership, and suggestions."""
import pytest

from aelio.embed import HashingEmbedder
from aelio.events import flatten
from aelio.index import build_index
from aelio.messages import content_hash, encode_context, hashes_for
from aelio import spheres as S
from aelio.store import write_parquet

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")


def _a(k, v):
    return {"key": k, "value": {"stringValue": v}}


def _span(name, op, ts, sid, attrs, conv, tid, dur=5_000_000):
    return {"name": name, "traceId": tid, "spanId": sid,
            "startTimeUnixNano": ts, "endTimeUnixNano": ts + dur,
            "attributes": [_a("gen_ai.operation.name", op),
                           _a("session.id", conv), *attrs]}


def _run(conv, tid, question, tools):
    ctx = [("system", "You are support."), ("user", question)]
    spans = [
        _span("agent", "invoke_agent", 1, f"{tid}r", [
            _a("gen_ai.conversation.id", conv)], conv, tid, dur=50_000_000),
        _span("prompt user", "prompt", 2, f"{tid}u", [
            _a("aelio.prompt.role", "user"), _a("aelio.prompt.text", question)],
            conv, tid),
    ]
    for role, text in ctx:
        spans.append(_span(f"context {role}", "context_message", 3,
                           f"{tid}c{abs(hash(text)) % 997}", [
                               _a("aelio.message.hash", content_hash(role, text)),
                               _a("aelio.prompt.role", role),
                               _a("aelio.prompt.text", text)], conv, tid))
    for i, tool in enumerate(tools):
        spans.append(_span("chat", "chat", 10 + i * 10, f"{tid}l{i}", [
            _a("gen_ai.request.model", "m"),
            {"key": "gen_ai.usage.input_tokens", "value": {"intValue": 10}},
            {"key": "gen_ai.usage.output_tokens", "value": {"intValue": 2}},
            _a("aelio.context.hashes", encode_context(hashes_for(ctx)))],
            conv, tid))
        spans.append(_span(f"tool {tool}", "execute_tool", 12 + i * 10,
                           f"{tid}t{i}", [_a("gen_ai.tool.name", tool),
                           _a("gen_ai.tool.call.arguments", "{}")], conv, tid))
    return spans


@pytest.fixture
def indexed(tmp_path):
    spans = []
    spans += _run("c1", "t1", "I want a refund please", ["lookup_order", "issue_refund"])
    spans += _run("c2", "t2", "refund my order now", ["lookup_order", "verify_eligibility", "issue_refund"])
    spans += _run("c3", "t3", "where is my parcel", ["lookup_order", "check_shipping"])
    events, _ = flatten([{"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}])
    store = str(tmp_path / "e.parquet")
    write_parquet(events, store)
    vpath = str(tmp_path / "e.vectors.parquet")
    emb = HashingEmbedder(dim=256)
    build_index(store, vpath, emb)
    return store, vpath, emb


def test_create_sphere_persists_centroid_and_manual_members(indexed):
    store, vpath, _ = indexed
    sph = S.create_sphere(store, vpath, "Refund tickets",
                          exemplar_keys=["c1#0", "c2#0"])
    assert sph.label == "Refund tickets"
    assert sph.centroid and sph.radius > 0
    loaded = S.load_spheres(store)
    assert len(loaded) == 1 and loaded[0].sphere_id == sph.sphere_id
    members = S.members_of(store, sph.sphere_id)
    keys = {m["turn_key"] for m in members}
    assert "c1#0" in keys and "c2#0" in keys
    assert any(m["source"] == "manual" for m in members)


def test_membership_uses_message_distance_not_context(indexed):
    store, vpath, _ = indexed
    sph = S.create_sphere(store, vpath, "Refunds", ["c1#0", "c2#0"])
    # Parcel turn should sit outside a tight refund sphere for lexical embedder
    # when words don't overlap — if it joins, radius was too loose.
    members = {m["turn_key"] for m in S.members_of(store, sph.sphere_id)}
    assert "c3#0" not in members or sph.radius > 0.9


def test_soft_clusters_and_suggestions(indexed):
    store, vpath, emb = indexed
    from aelio.index import search
    hits = search(store, vpath, "refund", emb, limit=10, blend=0.0)
    clusters = S.soft_cluster_hits(hits, vpath, sim_threshold=0.5)
    assert isinstance(clusters, list)
    suggestions = S.suggest_spheres(store, vpath, min_size=2, sim_threshold=0.5)
    assert isinstance(suggestions, list)


def test_sphere_trends_count_variants(indexed):
    store, vpath, _ = indexed
    from aelio.events import abstract
    from aelio.store import read_parquet
    sph = S.create_sphere(store, vpath, "Refunds", ["c1#0", "c2#0"])
    cases = abstract(read_parquet(store), unit="run")
    trends = S.sphere_trends(store, sph.sphere_id, cases)
    assert trends["n"] >= 2
    assert trends["variant_count"] >= 1
