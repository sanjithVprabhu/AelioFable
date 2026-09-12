"""Content-addressed conversation messages.

The harness resends the whole conversation every turn. Storing that literally
writes the system prompt down once per turn; storing each distinct message once
under a hash, with an ordered hash list per model call, is the same bytes
without the repetition.

The test this phase rests on is `test_a_turn_is_reconstructed_exactly`. Dedup
that loses a message, reorders one, or silently merges two different ones would
corrupt every downstream claim while looking like a space saving.
"""
import json
import os
import urllib.request

import pytest

from aelio.convert import read_folder
from aelio.events import flatten
from aelio.intake import IntakeServer
from aelio.messages import (content_hash, decode_context, dedup_ratio,
                            encode_context, hashes_for, normalize, reconstruct)

SYS = "You are a shop support agent. Be brief and use tools before answering. " * 8
USER = "I want a refund for order 8841"

#: One run, four turns, exactly as a harness resends it.
TURNS = [
    [("system", SYS), ("user", USER)],
    [("system", SYS), ("user", USER), ("assistant", "call lookup_order"),
     ("tool", '{"total": 60}')],
    [("system", SYS), ("user", USER), ("assistant", "call lookup_order"),
     ("tool", '{"total": 60}'), ("assistant", "call verify_eligibility"),
     ("tool", '{"eligible": true}')],
    [("system", SYS), ("user", USER), ("assistant", "call lookup_order"),
     ("tool", '{"total": 60}'), ("assistant", "call verify_eligibility"),
     ("tool", '{"eligible": true}'), ("assistant", "call issue_refund"),
     ("tool", '{"refunded": 60}')],
]


# --------------------------------------------------------------- identity

def test_the_same_message_hashes_the_same_every_time():
    assert content_hash("user", USER) == content_hash("user", USER)


def test_role_is_part_of_the_identity():
    """The same words from the user and from the assistant are not the same
    message, and merging them would corrupt the conversation on rebuild."""
    assert content_hash("user", "ok") != content_hash("assistant", "ok")


def test_hashes_are_wide_enough_to_not_collide_in_practice():
    """A collision here substitutes one customer's message for another's."""
    assert len(content_hash("user", "x")) == 32          # 128 bits


def test_unfamiliar_message_shapes_are_kept_not_dropped():
    """Every framework spells a message differently. A capture layer that
    throws on an unknown shape takes the agent down with it."""
    assert normalize([{"role": "user", "content": "hi"}]) == [("user", "hi")]
    assert normalize([("user", "hi")]) == [("user", "hi")]
    assert normalize([{"type": "function_call_output", "output": "42"}]) == \
        [("function_call_output", "42")]
    assert normalize([{"role": "user", "content": [{"text": "a"}]}])[0][0] == "user"
    assert normalize(["bare string"]) == [("unknown", "bare string")]
    assert normalize(None) == []


def test_structured_content_hashes_stably_regardless_of_key_order():
    a = normalize([{"role": "tool", "content": {"b": 2, "a": 1}}])
    b = normalize([{"role": "tool", "content": {"a": 1, "b": 2}}])
    assert a == b


# ------------------------------------------------------- the core property

def test_a_turn_is_reconstructed_exactly():
    """The property everything else rests on: hashes plus stored bodies rebuild
    what was sent, in order, byte for byte."""
    bodies = {}
    for turn in TURNS:
        for role, text in turn:
            bodies[content_hash(role, text)] = (role, text)

    for turn in TURNS:
        rebuilt = reconstruct(hashes_for(turn), bodies)
        assert rebuilt == turn


def test_order_is_preserved_even_when_a_message_repeats():
    ctx = [("user", "again"), ("assistant", "ok"), ("user", "again")]
    hashes = hashes_for(ctx)
    assert hashes[0] == hashes[2] and hashes[0] != hashes[1]
    bodies = {content_hash(r, t): (r, t) for r, t in ctx}
    assert reconstruct(hashes, bodies) == ctx


def test_a_withheld_body_keeps_its_slot_in_the_conversation():
    """A message withheld by policy must not silently shorten the context —
    the position and role stay, only the payload is gone."""
    ctx = [("user", "hi"), ("tool", "SECRET"), ("assistant", "done")]
    hashes = hashes_for(ctx)
    bodies = {h: ctx[i] for i, h in enumerate(hashes) if i != 1}
    rebuilt = reconstruct(hashes, bodies)
    assert len(rebuilt) == 3
    assert rebuilt[1] == ("unknown", "")
    assert rebuilt[0] == ctx[0] and rebuilt[2] == ctx[2]


def test_the_context_list_round_trips_through_a_span_attribute():
    hashes = hashes_for(TURNS[2])
    assert decode_context(encode_context(hashes)) == hashes
    assert decode_context(None) == [] and decode_context("not json") == []


# ------------------------------------------------------------ the saving

def test_dedup_beats_two_to_one_on_a_real_shaped_run():
    contexts = [hashes_for(t) for t in TURNS]
    assert dedup_ratio(contexts) > 2.0
    slots = sum(len(c) for c in contexts)
    distinct = len({h for c in contexts for h in c})
    assert slots == 20 and distinct == 8


def test_the_system_prompt_is_stored_once_however_many_turns_resend_it():
    contexts = [hashes_for(t) for t in TURNS]
    sys_hash = content_hash("system", SYS)
    assert sum(c.count(sys_hash) for c in contexts) == 4, "sent four times"
    assert len({h for c in contexts for h in c if h == sys_hash}) == 1


# ------------------------------------------------- through the real intake

def _post(port, doc):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/traces",
                                 data=json.dumps(doc).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=10).status


def _ctx_span(role, text, ts, sid):
    return {"name": f"context {role}", "traceId": "a" * 32, "spanId": sid,
            "startTimeUnixNano": str(ts), "endTimeUnixNano": str(ts),
            "attributes": [
                {"key": "gen_ai.operation.name",
                 "value": {"stringValue": "context_message"}},
                {"key": "session.id", "value": {"stringValue": "conv-1"}},
                {"key": "aelio.message.hash",
                 "value": {"stringValue": content_hash(role, text)}},
                {"key": "aelio.prompt.role", "value": {"stringValue": role}},
                {"key": "aelio.prompt.text", "value": {"stringValue": text}}]}


def _doc(spans):
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}


def test_a_body_already_spooled_is_not_written_again(tmp_path):
    """The saving has to be on disk, not merely in memory — so it happens at
    the intake, before anything is written."""
    srv = IntakeServer(str(tmp_path), port=0, retention="messages")
    srv.serve_background()
    try:
        for i in range(4):                       # four turns resending it
            _post(srv.port, _doc([_ctx_span("system", SYS, i, f"s{i}")]))
        blob = "".join(open(os.path.join(srv.out_dir, n)).read()
                       for n in os.listdir(srv.out_dir))
        assert blob.count("Be brief and use tools") == 8, "the body, stored once"
        assert srv.bodies_deduped == 3
        assert blob.count(content_hash("system", SYS)) == 4, "every slot kept"
    finally:
        srv.shutdown()


def test_context_messages_do_not_open_new_runs(tmp_path):
    """The trap this design exists to avoid: context resends the original user
    message every turn, and if those read as prompts the segmenter would turn
    one question into as many runs as it took turns to answer."""
    srv = IntakeServer(str(tmp_path), port=0, retention="messages")
    srv.serve_background()
    try:
        spans = [{"name": "prompt user", "traceId": "a" * 32, "spanId": "p1",
                  "startTimeUnixNano": "1", "endTimeUnixNano": "1",
                  "attributes": [
                      {"key": "gen_ai.operation.name", "value": {"stringValue": "prompt"}},
                      {"key": "session.id", "value": {"stringValue": "conv-1"}},
                      {"key": "aelio.prompt.role", "value": {"stringValue": "user"}},
                      {"key": "aelio.prompt.text", "value": {"stringValue": USER}}]}]
        # the same user message resent as context on three later turns
        for i in range(3):
            spans.append(_ctx_span("user", USER, 10 + i, f"c{i}"))
        _post(srv.port, _doc(spans))
        events = read_folder(srv.out_dir).events
        assert {e.run_index for e in events} == {0}, "one question, one run"
        kinds = {e.kind for e in events}
        assert "message" in kinds and "prompt" in kinds
    finally:
        srv.shutdown()


def test_tool_payloads_are_withheld_by_default_but_their_slots_survive(tmp_path):
    """D1: storing the context and storing tool payloads are separate
    decisions. Withheld, the hash and role remain, so the context shape is
    intact and only the payload is gone."""
    srv = IntakeServer(str(tmp_path), port=0, retention="messages")
    srv.serve_background()
    try:
        assert srv.retention == "messages"
        _post(srv.port, _doc([
            _ctx_span("user", "refund please", 1, "s1"),
            _ctx_span("tool", '{"card": "4111111111111111"}', 2, "s2")]))
        blob = "".join(open(os.path.join(srv.out_dir, n)).read()
                       for n in os.listdir(srv.out_dir))
        assert "refund please" in blob
        assert "4111111111111111" not in blob
        assert content_hash("tool", '{"card": "4111111111111111"}') in blob
    finally:
        srv.shutdown()


def test_tool_payloads_can_be_switched_on(tmp_path):
    srv = IntakeServer(str(tmp_path), port=0, retention="messages",
                       tool_payloads=True)
    srv.serve_background()
    try:
        assert srv.retention == "messages+tools"
        _post(srv.port, _doc([_ctx_span("tool", '{"total": 60}', 1, "s1")]))
        blob = "".join(open(os.path.join(srv.out_dir, n)).read()
                       for n in os.listdir(srv.out_dir))
        assert '{\\"total\\": 60}' in blob or '"total": 60' in blob
    finally:
        srv.shutdown()


def test_the_model_call_carries_the_hash_list_it_was_sent():
    hashes = hashes_for(TURNS[3])
    span = {"name": "chat gpt", "traceId": "a" * 32, "spanId": "L1",
            "startTimeUnixNano": "5", "endTimeUnixNano": "6",
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
                {"key": "session.id", "value": {"stringValue": "conv-1"}},
                {"key": "aelio.context.hashes",
                 "value": {"stringValue": encode_context(hashes)}}]}
    events, _ = flatten([_doc([span])])
    (llm,) = [e for e in events if e.kind == "call_llm"]
    assert decode_context(llm.context_hashes) == hashes
    assert len(hashes) == 8


def test_context_survives_the_store(tmp_path):
    pytest.importorskip("pyarrow")
    from aelio.store import read_parquet, write_parquet
    hashes = hashes_for(TURNS[1])
    events, _ = flatten([_doc([
        {"name": "chat gpt", "traceId": "a" * 32, "spanId": "L1",
         "startTimeUnixNano": "5", "endTimeUnixNano": "6",
         "attributes": [
             {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
             {"key": "aelio.context.hashes",
              "value": {"stringValue": encode_context(hashes)}}]},
        _ctx_span("user", USER, 1, "m1")])])
    path = str(tmp_path / "e.parquet")
    write_parquet(events, path)
    back = read_parquet(path)
    llm = next(e for e in back if e.kind == "call_llm")
    msg = next(e for e in back if e.kind == "message")
    assert decode_context(llm.context_hashes) == hashes
    assert msg.content_hash == content_hash("user", USER)
    assert msg.message == USER


# ------------------------------------------------------------ tool schemas

SCHEMA = ('{"name": "issue_refund", "parameters": {"type": "object", '
          '"properties": {"amount": {"type": "number"}}}}')


def _schema_span(name, body, ts, sid):
    from aelio.messages import content_hash as ch
    return {"name": f"tool_schema {name}", "traceId": "a" * 32, "spanId": sid,
            "startTimeUnixNano": str(ts), "endTimeUnixNano": str(ts),
            "attributes": [
                {"key": "gen_ai.operation.name",
                 "value": {"stringValue": "tool_schema"}},
                {"key": "session.id", "value": {"stringValue": "conv-1"}},
                {"key": "gen_ai.tool.name", "value": {"stringValue": name}},
                {"key": "aelio.message.hash",
                 "value": {"stringValue": ch("schema", body)}},
                {"key": "aelio.tool.schema", "value": {"stringValue": body}}]}


def test_a_schema_repeated_on_every_turn_is_stored_once(tmp_path):
    srv = IntakeServer(str(tmp_path), port=0)          # default: redacted
    srv.serve_background()
    try:
        for i in range(6):
            _post(srv.port, _doc([_schema_span("issue_refund", SCHEMA, i, f"s{i}")]))
        blob = "".join(open(os.path.join(srv.out_dir, n)).read()
                       for n in os.listdir(srv.out_dir))
        assert blob.count('properties') == 1, "the schema body, stored once"
        assert srv.bodies_deduped == 5
    finally:
        srv.shutdown()


def test_a_schema_survives_even_the_redacted_profile(tmp_path):
    """A schema describes what the agent could be asked to do. It contains
    nothing a customer said, so the privacy reason for dropping it never
    applied — and content-addressing removes the size reason."""
    srv = IntakeServer(str(tmp_path), port=0)
    srv.serve_background()
    try:
        assert srv.retention == "redacted"
        _post(srv.port, _doc([_schema_span("issue_refund", SCHEMA, 1, "s1")]))
        events = read_folder(srv.out_dir).events
        (schema,) = [e for e in events if e.kind == "tool_schema"]
        assert schema.activity == "schema:issue_refund"
        assert schema.message == SCHEMA
    finally:
        srv.shutdown()


def test_the_model_call_records_which_tools_it_was_offered():
    """The set changes when the gate withholds a tool: a turn where the agent
    could not have called `issue_refund` is not a turn where it chose not to."""
    span = {"name": "chat m", "traceId": "a" * 32, "spanId": "L1",
            "startTimeUnixNano": "5", "endTimeUnixNano": "6",
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
                {"key": "aelio.tools.available",
                 "value": {"stringValue": encode_context(["h1", "h2"])}}]}
    events, _ = flatten([_doc([span])])
    (llm,) = [e for e in events if e.kind == "call_llm"]
    assert decode_context(llm.tool_hashes) == ["h1", "h2"]
