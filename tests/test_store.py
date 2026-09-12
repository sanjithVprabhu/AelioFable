"""The unified store: one schema across every convention, round-tripped."""
import json
import os

import pytest

from aelio.events import Event, abstract, flatten
from aelio.store import (COLUMNS, describe, duckdb_connect, read_parquet,
                         to_columns, write_parquet)
from aelio.synth import generate, to_otlp_docs
from aelio.variants import variant_table

pytest.importorskip("pyarrow")

FIXTURES = ["testdata/frameworks/openinference_langchain.json",
            "testdata/frameworks/openllmetry_langchain.json",
            "testdata/frameworks/pydantic_ai_testmodel.json"]


def test_roundtrip_preserves_every_event(tmp_path):
    """Every field, derived from the dataclass rather than hand-listed.

    This test used to compare ten named fields, so `weight` and
    `result_hashes` could be dropped by the store for as long as they existed
    without anything going red. Enumerating the dataclass means a field added
    later is covered the day it is added, not the day someone remembers.
    """
    from dataclasses import asdict

    cases, _ = generate(200, seed=31)
    events, _ = flatten(to_otlp_docs(cases))
    path = str(tmp_path / "e.parquet")
    write_parquet(events, path)
    back = read_parquet(path)
    assert len(back) == len(events)

    def key(e):
        return tuple(sorted((k, str(v)) for k, v in asdict(e).items()))
    assert sorted(map(key, back)) == sorted(map(key, events))


def test_the_sampling_correction_survives_the_store(tmp_path):
    """`weight` is the difference between a row count and a population
    estimate. A store that drops it re-introduces the exact overstatement the
    sampling work removed — and does it silently, one layer further down."""
    def case(cid, tool, w):
        return [Event(cid, "agent_start", "agent_start", 1, weight=w),
                Event(cid, "execute_tool", tool, 2, weight=w),
                Event(cid, "agent_finish", "agent_finish", 3, weight=w)]

    # a realistic tail policy: errors kept in full, routine traffic 1-in-10
    events = (case("r1", "refund", 1.0) + case("r2", "refund", 1.0)
              + case("n1", "lookup", 10.0) + case("n2", "lookup", 10.0))
    path = str(tmp_path / "e.parquet")
    write_parquet(events, path)

    direct = {r.path[0]: round(r.share, 4) for r in variant_table(abstract(events))}
    stored = {r.path[0]: round(r.share, 4)
              for r in variant_table(abstract(read_parquet(path)))}
    assert direct == stored
    assert direct["refund"] < 0.1, "refunds are 2 of 22 population members"
    assert stored["refund"] < 0.1, "…and must still be, after a round trip"


def test_result_hashes_survive_so_data_flow_still_builds(tmp_path, shop_events):
    """`result_hashes` is what data-dependency edges are recovered from under
    redaction. Dropping it took the IR's dependency count to zero without
    changing a single path, so nothing downstream looked wrong."""
    from aelio.ir import build_graphs

    path = str(tmp_path / "e.parquet")
    write_parquet(shop_events, path)
    back = read_parquet(path)

    def edges(evs):
        return sum(len(o.data_pred) for x in build_graphs(evs) for o in x.ops)

    assert edges(shop_events) > 0, "the fixture must actually carry data flow"
    assert edges(back) == edges(shop_events)
    assert [e.result_hashes for e in back] == [e.result_hashes for e in shop_events]


def test_analysis_identical_from_store_and_from_spans(tmp_path):
    cases, _ = generate(400, seed=32)
    events, _ = flatten(to_otlp_docs(cases))
    path = str(tmp_path / "e.parquet")
    write_parquet(events, path)
    direct = variant_table(abstract(events), sort="spend")
    stored = variant_table(abstract(read_parquet(path)), sort="spend")
    assert [(r.variant_id, r.path, r.n, round(r.spend, 6)) for r in direct] == \
           [(r.variant_id, r.path, r.n, round(r.spend, 6)) for r in stored]


def test_nulls_survive_as_unknown_not_zero(tmp_path):
    """The store must not turn 'unknown' into 0 — the whole data-quality
    stance depends on it."""
    span = {"traceId": "a" * 32, "spanId": "b" * 16, "name": "chat m",
            "startTimeUnixNano": "1", "endTimeUnixNano": "2",
            "attributes": [{"key": "gen_ai.operation.name",
                            "value": {"stringValue": "chat"}}]}
    events, _ = flatten([{"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}])
    path = str(tmp_path / "n.parquet")
    write_parquet(events, path)
    back = read_parquet(path)
    llm = [e for e in back if e.kind == "call_llm"]
    assert llm and llm[0].in_tokens is None and llm[0].cached_tokens is None


@pytest.mark.skipif(not all(os.path.exists(f) for f in FIXTURES),
                    reason="framework fixtures not captured")
def test_three_conventions_unify_into_one_schema(tmp_path):
    docs = [json.load(open(f)) for f in FIXTURES]
    events, _ = flatten(docs)
    path = str(tmp_path / "u.parquet")
    write_parquet(events, path)
    d = describe(path)

    # every convention is present, and provenance survived
    assert {"openinference", "openllmetry", "pydantic_ai"} <= set(d["sources"])
    assert d["events"] == len(events)

    # one SQL query spans all of them
    con = duckdb_connect(path)
    tools = con.execute(
        "SELECT activity, count(DISTINCT source) FROM events "
        "WHERE kind='execute_tool' GROUP BY activity").fetchall()
    by_tool = dict(tools)
    assert by_tool["issue_refund"] >= 2, \
        "the same tool call must unify across conventions"
    kinds = set(con.execute("SELECT DISTINCT kind FROM events").fetchall())
    assert ("execute_tool",) in kinds and ("call_llm",) in kinds


def test_schema_is_stable_and_complete():
    names = [n for n, _ in COLUMNS]
    assert names[:5] == ["case_id", "seq", "kind", "activity", "ts"]
    for required in ("source", "trace_id", "span_id", "cached_tokens", "verdict"):
        assert required in names
    cases, _ = generate(5, seed=33)
    events, _ = flatten(to_otlp_docs(cases))
    cols = to_columns(events)
    assert set(cols) == set(names)
    assert all(len(v) == len(events) for v in cols.values())
    # seq restarts per case
    assert min(cols["seq"]) == 0


def test_store_is_far_smaller_than_raw(tmp_path):
    cases, _ = generate(300, seed=34)
    docs = to_otlp_docs(cases)
    raw = sum(len(json.dumps(d)) for d in docs)
    events, _ = flatten(docs)
    path = str(tmp_path / "s.parquet")
    write_parquet(events, path)
    assert os.path.getsize(path) < raw * 0.25, "normalized store should be far smaller"


def test_append_makes_a_multi_part_store(tmp_path):
    from aelio.store import append_parquet, parts
    store = str(tmp_path / "store")
    total = 0
    for seed in (41, 42, 43):
        cases, _ = generate(60, seed=seed)
        events, _ = flatten(to_otlp_docs(cases))
        append_parquet(events, store)
        total += len(events)
    assert len(parts(store)) == 3
    d = describe(store)
    assert d["parts"] == 3 and d["events"] == total
    assert len(read_parquet(store)) == total
    # the whole directory reads as one table
    con = duckdb_connect(store)
    assert con.execute("SELECT count(*) FROM events").fetchone()[0] == total


def test_append_does_not_rewrite_earlier_parts(tmp_path):
    from aelio.store import append_parquet, parts
    store = str(tmp_path / "s")
    cases, _ = generate(20, seed=44)
    events, _ = flatten(to_otlp_docs(cases))
    append_parquet(events, store)
    first = parts(store)[0]
    before = (os.path.getsize(first), os.path.getmtime(first))
    append_parquet(events, store)
    assert (os.path.getsize(first), os.path.getmtime(first)) == before


def test_mixed_schema_parts_still_read(tmp_path):
    """A store that grew across SCHEMA_VERSION bumps must stay readable."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    from aelio.events import Event
    from aelio.store import COLUMNS, append_parquet, read_parquet, write_parquet

    store = str(tmp_path / "mixed")
    os.makedirs(store, exist_ok=True)
    # Old skinny part: only a subset of columns, matching a pre-v7 file.
    old_cols = [c for c, _ in COLUMNS if c not in (
        "run_index", "turn_index", "duration_ns", "content_hash",
        "context_hashes", "tool_hashes")]
    skinny = pa.table({
        "case_id": ["old"], "seq": pa.array([0], pa.int32()),
        "kind": ["call_llm"], "activity": ["call_llm"],
        "ts": pa.array([1], pa.int64()),
        "in_tokens": pa.array([10], pa.int64()),
        "out_tokens": pa.array([2], pa.int64()),
        "cached_tokens": pa.array([None], pa.int64()),
        "provider": ["openai"], "model": ["m"],
        "args": [None], "outcome": [None], "verdict": [None], "rule": [None],
        "message": [None], "source": ["otel_genai"],
        "trace_id": ["t"], "span_id": ["s"],
        "failed": [False], "error_type": [None],
        "weight": pa.array([1.0], pa.float64()), "result_hashes": [None],
    })
    # Keep only columns that exist in both — drop extras not in old_cols list
    skinny = skinny.select([c for c in old_cols if c in skinny.column_names])
    pq.write_table(skinny, os.path.join(store, "part-old.parquet"))
    write_parquet([Event("new", "call_llm", "call_llm", 2, in_tokens=5,
                          out_tokens=1, run_index=1, turn_index=0)],
                  os.path.join(store, "part-new.parquet"))
    back = read_parquet(store)
    assert len(back) == 2
    by_id = {e.case_id: e for e in back}
    assert by_id["old"].in_tokens == 10 and by_id["new"].in_tokens == 5
    # No user prompts in either part → re-segmentation keeps both on run 0.
    assert by_id["old"].run_index == 0 and by_id["new"].run_index == 0
