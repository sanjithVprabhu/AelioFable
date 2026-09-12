"""Runs and turns.

Two nested units, and conflating them loses both. A **run** is one user prompt
and everything it caused — the root trace in a harness that emits one per
prompt. A **turn** is one iteration of the harness loop inside it: a model
request and the tool calls it produced. One prompt takes as many turns as the
agent needs.

A session where somebody asks three unrelated things is three runs, and
averaging them into one case hid all three — the limitation the backlog records
as "mid-session topic change pollutes a case".

The property that makes this safe to ship is in the middle: a trace with no
captured user message stays entirely on run 0, so run-keyed and session-keyed
analysis agree exactly. Message capture changes what the numbers mean; its
absence cannot.
"""
import pytest

from aelio.events import abstract, flatten
from aelio.query import case_summaries
from aelio.store import read_parquet, write_parquet
from aelio.variants import variant_table


def _attr(key, value):
    return {"key": key, "value": {"stringValue": value}}


def _span(name, op, ts, *, attrs=(), tid="t1", sid=None):
    return {"name": name, "traceId": tid, "spanId": sid or f"s{ts}",
            "startTimeUnixNano": ts, "endTimeUnixNano": ts,
            "attributes": [_attr("gen_ai.operation.name", op),
                           _attr("session.id", "conv-1"), *attrs]}


def _user(text, ts):
    return _span(f"prompt user {ts}", "prompt", ts,
                 attrs=[_attr("aelio.prompt.role", "user"),
                        _attr("aelio.prompt.text", text)])


def _answer(text, ts):
    return _span(f"prompt assistant {ts}", "prompt", ts,
                 attrs=[_attr("aelio.prompt.role", "assistant"),
                        _attr("aelio.prompt.text", text)])


def _tool(name, ts):
    return _span(f"execute_tool {name}", "execute_tool", ts,
                 attrs=[_attr("gen_ai.tool.name", name)])


def _doc(spans):
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}


#: One conversation, three questions, three different behaviours.
THREE_TURNS = _doc([
    _span("agent", "invoke_agent", 1,
          attrs=[_attr("gen_ai.conversation.id", "conv-1")], sid="root"),
    _user("where is my order?", 2), _tool("lookup_order", 3),
    _tool("check_shipping", 4), _answer("It ships tomorrow.", 5),
    _user("actually refund it", 6), _tool("verify_eligibility", 7),
    _tool("issue_refund", 8), _answer("Refunded.", 9),
    _user("is the watch waterproof?", 10), _tool("search_kb", 11),
    _answer("Yes, to 50m.", 12),
])


# ------------------------------------------------------------ segmentation

def test_a_run_opens_on_each_user_message():
    events, _ = flatten([THREE_TURNS])
    by_turn = {}
    for e in events:
        by_turn.setdefault(e.run_index, []).append(e.activity)
    assert set(by_turn) == {0, 1, 2}
    assert "lookup_order" in by_turn[0] and "issue_refund" in by_turn[1]
    assert "search_kb" in by_turn[2]


def test_the_first_user_message_opens_run_zero_not_run_one():
    """Anything before the first question — a developer prompt, a warm-up —
    belongs to the first run, not to a phantom run of its own."""
    events, _ = flatten([_doc([
        _span("prompt dev", "prompt", 1,
              attrs=[_attr("aelio.prompt.role", "developer"),
                     _attr("aelio.prompt.text", "You are a support agent.")]),
        _user("hello", 2), _tool("lookup_order", 3),
    ])])
    assert {e.run_index for e in events} == {0}


def test_run_numbering_restarts_per_conversation():
    other = _doc([{**s, "traceId": "t2",
                   "attributes": [a if a["key"] != "session.id"
                                  else _attr("session.id", "conv-2")
                                  for a in s["attributes"]]}
                  for s in THREE_TURNS["resourceSpans"][0]["scopeSpans"][0]["spans"]])
    events, _ = flatten([THREE_TURNS, other])
    per_conv = {}
    for e in events:
        per_conv.setdefault(e.case_id, set()).add(e.run_index)
    assert per_conv == {"conv-1": {0, 1, 2}, "conv-2": {0, 1, 2}}


# --------------------------------------------------------- what it changes

def test_one_session_becomes_three_cases():
    events, _ = flatten([THREE_TURNS])
    assert len(abstract(events, unit="session")) == 1
    turns = abstract(events, unit="run")
    assert len(turns) == 3
    assert sorted(c.case_id for c in turns) == \
        ["conv-1#0", "conv-1#1", "conv-1#2"]


def test_the_three_questions_have_three_different_paths():
    """The point of the whole change: as one case these average into a single
    meaningless path, and every one of the three behaviours disappears."""
    turns = {c.case_id: c.path for c in
             abstract(flatten([THREE_TURNS])[0], unit="run")}
    assert turns["conv-1#0"] == ("lookup_order", "check_shipping")
    assert turns["conv-1#1"] == ("verify_eligibility", "issue_refund")
    assert turns["conv-1#2"] == ("search_kb",)

    (session,) = abstract(flatten([THREE_TURNS])[0], unit="session")
    assert len(session.path) == 5, "one path that is not any of the three"


def test_each_run_becomes_its_own_variant():
    turns = abstract(flatten([THREE_TURNS])[0], unit="run")
    rows = variant_table(turns)
    assert len(rows) == 3
    assert all(r.n == 1 for r in rows)


def test_session_remains_the_default_so_existing_numbers_do_not_move():
    events, _ = flatten([THREE_TURNS])
    assert [c.case_id for c in abstract(events)] == \
           [c.case_id for c in abstract(events, unit="session")]


def test_an_unknown_unit_is_refused():
    events, _ = flatten([THREE_TURNS])
    with pytest.raises(ValueError, match="unknown unit"):
        abstract(events, unit="conversation")


# ------------------------------------------- the property that makes it safe

NO_CAPTURE = _doc([
    _span("agent", "invoke_agent", 1,
          attrs=[_attr("gen_ai.conversation.id", "conv-1")], sid="root"),
    _tool("lookup_order", 2), _tool("send_reply", 3),
])


def test_without_captured_messages_run_and_session_agree_exactly():
    """Every trace that predates message capture — which is all of them —
    analyses identically under both units. Capture changes what the numbers
    mean; its absence cannot."""
    events, _ = flatten([NO_CAPTURE])
    assert {e.run_index for e in events} == {0}
    by_session = abstract(events, unit="session")
    by_turn = abstract(events, unit="run")
    assert len(by_session) == len(by_turn) == 1
    assert by_session[0].path == by_turn[0].path
    assert [r.path for r in variant_table(by_session)] == \
           [r.path for r in variant_table(by_turn)]


# -------------------------------------------------------- through the store

def test_run_index_round_trips_and_the_sql_path_agrees(tmp_path):
    """The aggregate path has to segment identically, or the drift monitor
    reads the disagreement as a behaviour nobody has seen before."""
    pytest.importorskip("duckdb")
    events, _ = flatten([THREE_TURNS])
    path = str(tmp_path / "e.parquet")
    write_parquet(events, path)

    assert {e.run_index for e in read_parquet(path)} == {0, 1, 2}

    for unit in ("session", "run"):
        objects = abstract(events, unit=unit)
        sql = case_summaries(path, unit=unit)
        assert {c.case_id: c.path for c in sql} == \
               {c.case_id: c.path for c in objects}, unit


def test_a_store_written_before_segmentation_reads_as_run_zero(tmp_path):
    """Files written before segmentation carry no column at all, which is the
    same answer segmentation gives a trace with no captured user message."""
    pytest.importorskip("pyarrow")
    import pyarrow as pa
    import pyarrow.parquet as pq
    path = str(tmp_path / "old.parquet")
    pq.write_table(pa.table({"case_id": ["c1"], "seq": pa.array([0], pa.int32()),
                             "kind": ["execute_tool"], "activity": ["lookup"],
                             "ts": pa.array([1], pa.int64()),
                             "source": ["otel_genai"]}), path)
    (e,) = read_parquet(path)
    assert e.run_index == 0


# ------------------------------------------------- turns inside a run

def _llm(ts, tokens=100):
    return _span("chat gpt", "chat", ts, attrs=[
        _attr("gen_ai.request.model", "claude-sonnet-5"),
        {"key": "gen_ai.usage.input_tokens", "value": {"intValue": tokens}},
        {"key": "gen_ai.usage.output_tokens", "value": {"intValue": 20}}])


#: One prompt that took three loop iterations to finish — model, tool, model,
#: tool, model, answer. This is what "one prompt takes multiple turns" means.
MULTI_TURN = _doc([
    _span("agent", "invoke_agent", 1,
          attrs=[_attr("gen_ai.conversation.id", "conv-9")], sid="root"),
    _user("refund my order and confirm the address", 2),
    _llm(3), _tool("lookup_order", 4),
    _llm(5), _tool("verify_eligibility", 6),
    _llm(7), _tool("issue_refund", 8),
    _answer("Refunded, address confirmed.", 9),
])


def test_a_turn_opens_on_each_model_request():
    """One prompt, three loop iterations. The tool call that a model request
    produced belongs to that request's turn."""
    events, _ = flatten([MULTI_TURN])
    by_turn = {}
    for e in events:
        if e.kind == "execute_tool":
            by_turn[e.activity] = e.turn_index
    assert by_turn == {"lookup_order": 0, "verify_eligibility": 1,
                       "issue_refund": 2}


def test_the_whole_prompt_is_still_one_run():
    events, _ = flatten([MULTI_TURN])
    assert {e.run_index for e in events} == {0}
    (case,) = abstract(events, unit="run")
    assert case.path == ("lookup_order", "verify_eligibility", "issue_refund")
    assert case.llm_steps == 3


def test_turn_numbering_restarts_inside_each_run():
    """A new prompt restarts the loop; turn counting must restart with it."""
    events, _ = flatten([_doc([
        _user("first question", 1), _llm(2), _tool("lookup_order", 3),
        _llm(4), _tool("check_shipping", 5),
        _user("second question", 6), _llm(7), _tool("search_kb", 8),
    ])])
    seen = {(e.run_index, e.turn_index) for e in events if e.kind == "execute_tool"}
    assert seen == {(0, 0), (0, 1), (1, 0)}


# ------------------------------------------------------------- latency

def test_every_step_carries_how_long_it_took():
    """Latency was discarded entirely: endTimeUnixNano was read once to place
    `agent_finish` and thrown away everywhere else, so "which variant is slow"
    had no answer at all."""
    slow = _span("execute_tool charge", "execute_tool", 100,
                 attrs=[_attr("gen_ai.tool.name", "charge")])
    slow["endTimeUnixNano"] = 100 + 2_500_000_000        # 2.5 seconds
    events, _ = flatten([_doc([slow])])
    (tool,) = [e for e in events if e.kind == "execute_tool"]
    assert tool.duration_ns == 2_500_000_000


def test_a_zero_length_span_reports_unknown_not_zero():
    """Same stance as token usage: an instantaneous span is far more likely to
    be an SDK that never set an end time than a step that truly took 0ns."""
    events, _ = flatten([_doc([_tool("lookup_order", 5)])])
    (tool,) = [e for e in events if e.kind == "execute_tool"]
    assert tool.duration_ns is None


def test_latency_round_trips_through_the_store(tmp_path):
    pytest.importorskip("pyarrow")
    slow = _span("execute_tool charge", "execute_tool", 100,
                 attrs=[_attr("gen_ai.tool.name", "charge")])
    slow["endTimeUnixNano"] = 100 + 1_250_000_000
    events, _ = flatten([_doc([slow])])
    path = str(tmp_path / "e.parquet")
    write_parquet(events, path)
    back = [e for e in read_parquet(path) if e.kind == "execute_tool"]
    assert back[0].duration_ns == 1_250_000_000
