"""The unified store: one schema across every convention, round-tripped."""
import json
import os

import pytest

from aelio.events import abstract, flatten
from aelio.store import (COLUMNS, describe, duckdb_connect, read_parquet,
                         to_columns, write_parquet)
from aelio.synth import generate, to_otlp_docs
from aelio.variants import variant_table

pytest.importorskip("pyarrow")

FIXTURES = ["testdata/frameworks/openinference_langchain.json",
            "testdata/frameworks/openllmetry_langchain.json",
            "testdata/frameworks/pydantic_ai_testmodel.json"]


def test_roundtrip_preserves_every_event(tmp_path):
    cases, _ = generate(200, seed=31)
    events, _ = flatten(to_otlp_docs(cases))
    path = str(tmp_path / "e.parquet")
    write_parquet(events, path)
    back = read_parquet(path)
    assert len(back) == len(events)
    def key(e):
        return (e.case_id, e.ts, e.kind, e.activity, e.in_tokens, e.out_tokens,
                e.provider, e.model, e.args, e.source)
    assert sorted(map(key, back)) == sorted(map(key, events))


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
