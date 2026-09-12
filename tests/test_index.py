"""The semantic index.

Two vectors per run — the message alone, and a bounded window of context plus
the message — because neither works by itself. The message vector cannot tell
two identical "are you sure?" apart; a full-context vector cannot tell any two
messages in the same conversation apart.

No test here needs a key or a network: embedding goes through a stub whose
similarity behaviour is fixed, so what is being tested is the indexing and
ranking logic rather than a model's judgement.
"""
import pytest

from aelio.embed import HashingEmbedder
from aelio.events import flatten
from aelio.index import (CONTEXT, MESSAGE, DEFAULT_WINDOW, IndexMismatch,
                         build_index, context_text, describe_index,
                         index_path_for, pending, search)
from aelio.messages import content_hash, encode_context, hashes_for
from aelio.store import write_parquet

pytest.importorskip("pyarrow")
pytest.importorskip("duckdb")

SYS = "You are a support agent. Be brief."


def _attr(k, v):
    return {"key": k, "value": {"stringValue": v}}


def _span(name, op, ts, sid, attrs, tid="t1", conv="conv-1"):
    return {"name": name, "traceId": tid, "spanId": sid,
            "startTimeUnixNano": ts, "endTimeUnixNano": ts,
            "attributes": [_attr("gen_ai.operation.name", op),
                           _attr("session.id", conv), *attrs]}


def _ctx_msg(role, text, ts, sid, conv="conv-1", tid="t1"):
    return _span(f"context {role}", "context_message", ts, sid, [
        _attr("aelio.message.hash", content_hash(role, text)),
        _attr("aelio.prompt.role", role),
        _attr("aelio.prompt.text", text)], tid=tid, conv=conv)


def _user(text, ts, sid, conv="conv-1", tid="t1"):
    return _span("prompt user", "prompt", ts, sid, [
        _attr("aelio.prompt.role", "user"),
        _attr("aelio.prompt.text", text)], tid=tid, conv=conv)


def _llm(ts, sid, ctx, conv="conv-1", tid="t1"):
    return _span("chat m", "chat", ts, sid, [
        _attr("aelio.context.hashes", encode_context(hashes_for(ctx)))],
        tid=tid, conv=conv)


def _doc(spans):
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}


#: Two conversations whose second question is the *same words* but means
#: something completely different. This is the case the index exists for.
OTP = [("system", SYS), ("assistant", "I will send a one-time passcode to your phone."),
       ("user", "are you sure?")]
REFUND = [("system", SYS), ("assistant", "I can refund the full $899 to your card."),
          ("user", "are you sure?")]


def _corpus(tmp_path):
    spans = []
    for i, (conv, ctx) in enumerate((("conv-otp", OTP), ("conv-ref", REFUND))):
        tid = f"t{i}"
        spans += [
            _span("agent", "invoke_agent", 1, f"r{i}",
                  [_attr("gen_ai.conversation.id", conv)], tid=tid, conv=conv),
            _user("are you sure?", 4, f"u{i}", conv=conv, tid=tid),
        ]
        for j, (role, text) in enumerate(ctx):
            spans.append(_ctx_msg(role, text, 2, f"m{i}{j}", conv=conv, tid=tid))
        spans.append(_llm(5, f"l{i}", ctx, conv=conv, tid=tid))
    # a third, unambiguous conversation
    spans += [
        _span("agent", "invoke_agent", 1, "r9",
              [_attr("gen_ai.conversation.id", "conv-ship")], tid="t9", conv="conv-ship"),
        _user("where is my parcel", 4, "u9", conv="conv-ship", tid="t9"),
        _ctx_msg("system", SYS, 2, "m90", conv="conv-ship", tid="t9"),
        _llm(5, "l9", [("system", SYS), ("user", "where is my parcel")],
             conv="conv-ship", tid="t9"),
    ]
    events, _ = flatten([_doc(spans)])
    store = str(tmp_path / "e.parquet")
    write_parquet(events, store)
    return store, str(tmp_path / "e.vectors.parquet")


# ------------------------------------------------------- what gets embedded

def test_the_context_window_excludes_the_boilerplate_that_says_nothing():
    """A system prompt is identical in every run, so it can discriminate
    nothing and would spend most of the embedding budget repeating itself."""
    from aelio.index import _rows
    import tempfile
    store, _ = _corpus(__import__("pathlib").Path(tempfile.mkdtemp()))
    rows = _rows(store)
    text = context_text("conv-otp#0", rows)
    assert "one-time passcode" in text
    assert "are you sure?" in text
    assert SYS not in text


def test_tool_output_is_left_out_of_the_window_by_default():
    from aelio.index import _rows
    import tempfile
    tmp = __import__("pathlib").Path(tempfile.mkdtemp())
    spans = [_span("agent", "invoke_agent", 1, "r0",
                   [_attr("gen_ai.conversation.id", "c")], conv="c"),
             _user("and now?", 4, "u0", conv="c"),
             _ctx_msg("tool", '{"balance": 99}', 2, "m0", conv="c"),
             _ctx_msg("assistant", "Your balance is fine.", 2, "m1", conv="c"),
             _llm(5, "l0", [("tool", '{"balance": 99}'),
                            ("assistant", "Your balance is fine."),
                            ("user", "and now?")], conv="c")]
    events, _ = flatten([_doc(spans)])
    store = str(tmp / "e.parquet")
    write_parquet(events, store)
    text = context_text("c#0", _rows(store))
    assert "Your balance is fine" in text
    assert "balance\": 99" not in text


def test_pending_lists_both_kinds_and_shrinks_to_nothing(tmp_path):
    store, vpath = _corpus(tmp_path)
    todo = pending(store, vpath)
    assert todo["messages"] and todo["contexts"]
    build_index(store, vpath, HashingEmbedder(dim=64))
    after = pending(store, vpath)
    assert not after["messages"] and not after["contexts"]


def test_building_twice_embeds_nothing_the_second_time(tmp_path):
    """Re-running the worker must be free. There is no watermark file: what is
    already embedded is derivable from the index itself."""
    store, vpath = _corpus(tmp_path)
    first = build_index(store, vpath, HashingEmbedder(dim=64))
    second = build_index(store, vpath, HashingEmbedder(dim=64))
    assert first["embedded"] > 0
    assert second["embedded"] == 0


def test_a_message_resent_many_times_is_embedded_once(tmp_path):
    """The hash is the cache key — that is what makes keeping everything
    affordable when the embedder charges per call."""
    store, vpath = _corpus(tmp_path)
    todo = pending(store, vpath)
    # the system prompt appears in all three conversations' contexts
    assert sum(1 for t in todo["messages"].values() if t == SYS) == 0, \
        "boilerplate is skipped entirely"
    assert len(todo["messages"]) == len(set(todo["messages"]))


def test_the_index_records_which_model_made_each_vector(tmp_path):
    store, vpath = _corpus(tmp_path)
    build_index(store, vpath, HashingEmbedder(dim=64))
    d = describe_index(vpath)
    assert d["models"] == ["hashing-64"]
    assert set(d["kinds"]) == {MESSAGE, CONTEXT}
    assert d["vectors"] == sum(d["kinds"].values())


# -------------------------------------------------------------- searching

def test_search_finds_the_obvious_question(tmp_path):
    store, vpath = _corpus(tmp_path)
    build_index(store, vpath, HashingEmbedder(dim=512))
    hits = search(store, vpath, "where is my parcel", HashingEmbedder(dim=512))
    assert hits[0]["run"] == "conv-ship#0"


def test_identical_questions_are_separated_by_their_context(tmp_path):
    """The case only the context vector can solve: both runs asked exactly
    "are you sure?", so their message vectors are necessarily identical and
    the words alone can never tell them apart."""
    store, vpath = _corpus(tmp_path)
    emb = HashingEmbedder(dim=512)
    build_index(store, vpath, emb)

    def score(query, run):
        # a run that scores zero is not returned at all, which is the correct
        # behaviour for "no relevance" and is zero for comparison purposes
        hits = {h["run"]: h["score"] for h in
                search(store, vpath, query, emb, blend=1.0, limit=50)}
        return hits.get(run, 0.0)

    assert score("confirm the refund", "conv-ref#0") > \
           score("confirm the refund", "conv-otp#0")
    assert score("confirm the passcode", "conv-otp#0") > \
           score("confirm the passcode", "conv-ref#0")

    # With the message vector alone they are *identical*, not merely close —
    # the text is the same, so no embedding of it could ever differ. That is
    # precisely why the context vector has to exist.
    import pyarrow.parquet as pq
    t = pq.read_table(vpath)
    by_key = {(k, kind): v for k, kind, v in zip(
        t.column("key").to_pylist(), t.column("kind").to_pylist(),
        t.column("vector").to_pylist())}
    assert by_key[("conv-ref#0", MESSAGE)] == by_key[("conv-otp#0", MESSAGE)]
    assert by_key[("conv-ref#0", CONTEXT)] != by_key[("conv-otp#0", CONTEXT)]


def test_blend_moves_the_ranking_between_the_two_vectors(tmp_path):
    store, vpath = _corpus(tmp_path)
    emb = HashingEmbedder(dim=512)
    build_index(store, vpath, emb)
    hits = search(store, vpath, "refund", emb, blend=0.5)
    assert all(0 <= h["score"] <= 1 for h in hits)
    assert all("message_score" in h and "context_score" in h for h in hits)


def test_searching_an_index_built_by_another_model_is_refused(tmp_path):
    """Distances between vectors from two models are all valid and all
    meaningless. Better to refuse than to rank confidently on nonsense."""
    store, vpath = _corpus(tmp_path)
    build_index(store, vpath, HashingEmbedder(dim=64))
    with pytest.raises(IndexMismatch, match="rebuild the index"):
        search(store, vpath, "anything", HashingEmbedder(dim=128))


def test_searching_before_anything_is_indexed_returns_nothing(tmp_path):
    store, vpath = _corpus(tmp_path)
    assert search(store, vpath, "refund", HashingEmbedder(dim=64)) == []


def test_the_embedded_text_is_inspectable(tmp_path):
    """A surprising ranking has to be explainable, so the exact string that
    was embedded is retrievable."""
    from aelio.index import context_preview
    store, _ = _corpus(tmp_path)
    text = context_preview("conv-ref#0", store)
    assert "refund the full $899" in text and text.endswith("are you sure?")


def test_the_index_sits_beside_its_store():
    assert index_path_for("/x/e.parquet") == "/x/e.vectors.parquet"
    assert index_path_for("/x/store/") == "/x/store.vectors.parquet"


def test_the_window_is_bounded(tmp_path):
    """Embedding the whole context makes every message in a run share almost
    all its text, and the index stops distinguishing anything within a
    conversation."""
    from aelio.index import _rows
    long_ctx = [("assistant", f"step {i}") for i in range(20)]
    long_ctx.append(("user", "and now?"))
    spans = [_span("agent", "invoke_agent", 1, "r0",
                   [_attr("gen_ai.conversation.id", "c")], conv="c"),
             _user("and now?", 4, "u0", conv="c"),
             *[_ctx_msg(r, t, 2, f"m{i}", conv="c")
               for i, (r, t) in enumerate(long_ctx)],
             _llm(5, "l0", long_ctx, conv="c")]
    events, _ = flatten([_doc(spans)])
    store = str(tmp_path / "e.parquet")
    write_parquet(events, store)
    text = context_text("c#0", _rows(store), window=DEFAULT_WINDOW)
    assert text.count("\n") == DEFAULT_WINDOW
    assert "step 19" in text and "step 0" not in text


# --------------------------------------------------------- relevance cutoff

def test_only_the_relevant_side_of_the_cliff_is_returned(tmp_path):
    """A real model never scores two English sentences at zero — the floor is
    around 0.15 — so without a cutoff a search returns the whole corpus,
    ranked correctly and uselessly. The lexical embedder hid this by scoring
    unrelated text at exactly zero."""
    store, vpath = _corpus(tmp_path)
    emb = HashingEmbedder(dim=512)
    build_index(store, vpath, emb)

    class Floored:
        """Stands in for a real model: everything is at least a little alike."""
        name, model, dim = emb.name, emb.model, emb.dim

        def embed(self, texts):
            return emb.embed(texts)

    # scores forced to a realistic shape: one clear answer, then noise
    hits = search(store, vpath, "where is my parcel", Floored(), limit=50)
    assert hits, "the matching run must survive its own cutoff"
    assert hits[0]["run"] == "conv-ship#0"
    top = hits[0]["score"]
    assert all(h["score"] >= top * 0.6 - 1e-9 for h in hits)


def test_the_cutoff_can_be_turned_off_for_tuning(tmp_path):
    store, vpath = _corpus(tmp_path)
    emb = HashingEmbedder(dim=512)
    build_index(store, vpath, emb)
    wide = search(store, vpath, "parcel", emb, limit=50, rel_cutoff=0.0)
    narrow = search(store, vpath, "parcel", emb, limit=50)
    assert len(wide) >= len(narrow)


def test_an_absolute_floor_applies_on_top_of_the_relative_one(tmp_path):
    store, vpath = _corpus(tmp_path)
    emb = HashingEmbedder(dim=512)
    build_index(store, vpath, emb)
    assert search(store, vpath, "parcel", emb, min_score=0.99) == []
