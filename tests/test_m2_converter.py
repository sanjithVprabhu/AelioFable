"""M2 tests: the converter against both semconv generations and hostile input."""
import copy
import json

import pytest

from aelio.convert import read_folder
from aelio.events import abstract, flatten
from aelio.synth import generate, to_otlp_docs, write_otlp
from aelio.variants import variant_table
from aelio.xes import write_xes

RENAME = {
    "gen_ai.provider.name": "gen_ai.system",
    "gen_ai.usage.input_tokens": "gen_ai.usage.prompt_tokens",
    "gen_ai.usage.output_tokens": "gen_ai.usage.completion_tokens",
}


def _to_old_generation(docs):
    docs = copy.deepcopy(docs)
    for d in docs:
        for rs in d["resourceSpans"]:
            for ss in rs["scopeSpans"]:
                for s in ss["spans"]:
                    for a in s["attributes"]:
                        a["key"] = RENAME.get(a["key"], a["key"])
    return docs


def _to_snake_case(docs):
    def conv_attr(a):
        v = {}
        for k, val in a["value"].items():
            snake = {"stringValue": "string_value", "intValue": "int_value",
                     "doubleValue": "double_value", "boolValue": "bool_value"}[k]
            v[snake] = val
        return {"key": a["key"], "value": v}
    out = []
    for d in copy.deepcopy(docs):
        rss = []
        for rs in d["resourceSpans"]:
            sss = []
            for ss in rs["scopeSpans"]:
                spans = [{**s, "attributes": [conv_attr(a) for a in s["attributes"]]}
                         for s in ss["spans"]]
                sss.append({"scope": ss.get("scope", {}), "spans": spans})
            rss.append({"resource": rs.get("resource", {}), "scope_spans": sss})
        out.append({"resource_spans": rss})
    return out


def test_dual_generation_attrs_produce_identical_event_logs():
    cases, _ = generate(80, seed=11)
    docs = to_otlp_docs(cases)
    new_events, new_q = flatten(docs)
    old_events, old_q = flatten(_to_old_generation(docs))
    assert [(e.case_id, e.kind, e.activity, e.in_tokens, e.out_tokens)
            for e in new_events] == \
           [(e.case_id, e.kind, e.activity, e.in_tokens, e.out_tokens)
            for e in old_events]
    assert new_q.usage_complete_ratio == old_q.usage_complete_ratio == 1.0


def test_unwritten_framework_shape_snake_case_plus_gen1(tmp_path):
    """Gate M2: a trace shape the converter was not written against —
    snake_case OTLP encoding combined with generation-1 attribute names."""
    cases, _ = generate(60, seed=12)
    docs = _to_snake_case(_to_old_generation(to_otlp_docs(cases)))
    for i, d in enumerate(docs):
        (tmp_path / f"t{i}.json").write_text(json.dumps(d))
    res = read_folder(str(tmp_path))
    assert res.ok and not res.files_skipped
    cs = abstract(res.events)
    assert len(cs) == 60
    mapped = sum(1 for c in cs if c.path)
    assert mapped / len(cs) >= 0.9, "case mapping below the 90% gate threshold"
    assert res.quality.usage_complete_ratio == 1.0


def test_missing_usage_reported_never_zeroed():
    cases, _ = generate(50, seed=13)
    docs = to_otlp_docs(cases)
    # strip usage from exactly 20% of llm spans
    llm = []
    for d in docs:
        for rs in d["resourceSpans"]:
            for ss in rs["scopeSpans"]:
                for s in ss["spans"]:
                    if any(a["key"] == "gen_ai.usage.input_tokens" for a in s["attributes"]):
                        llm.append(s)
    for s in llm[: len(llm) // 5]:
        s["attributes"] = [a for a in s["attributes"] if not a["key"].startswith("gen_ai.usage.")]
    events, q = flatten(docs)
    assert q.usage_complete_ratio is not None
    assert abs(q.usage_complete_ratio - 0.8) < 0.01
    stripped = [e for e in events if e.kind == "call_llm" and e.in_tokens is None]
    assert stripped, "stripped spans must carry None (unknown), not 0"


def test_unknown_model_yields_unknown_spend_not_zero():
    cases, _ = generate(30, seed=14)
    docs = to_otlp_docs(cases)
    for d in docs:
        for rs in d["resourceSpans"]:
            for ss in rs["scopeSpans"]:
                for s in ss["spans"]:
                    for a in s["attributes"]:
                        if a["key"] == "gen_ai.request.model":
                            a["value"] = {"stringValue": "mystery-model-9"}
    events, _ = flatten(docs)
    rows = variant_table(abstract(events))
    assert all(not r.spend_known for r in rows)
    assert all(r.med_cost is None for r in rows)


def test_hostile_folder_skips_bad_files_without_crashing(tmp_path):
    cases, _ = generate(20, seed=15)
    write_otlp(cases, str(tmp_path))
    (tmp_path / "garbage.json").write_text("{not json at all")
    (tmp_path / "truncated.json").write_text('{"resourceSpans": [{"scopeSp')
    (tmp_path / "list.json").write_text("[1,2,3]")
    (tmp_path / "notes.txt").write_text("ignore me")
    res = read_folder(str(tmp_path))
    assert res.ok
    assert sorted(res.files_skipped) == ["garbage.json", "list.json", "truncated.json"]
    assert len(abstract(res.events)) == 20


def test_empty_folder_is_not_ok(tmp_path):
    res = read_folder(str(tmp_path))
    assert not res.ok


def test_xes_roundtrip_through_pm4py(tmp_path):
    pm4py = pytest.importorskip("pm4py")
    cases, _ = generate(40, seed=16)
    events, _ = flatten(to_otlp_docs(cases))
    out = str(tmp_path / "log.xes")
    write_xes(events, out)
    log = pm4py.read_xes(out)
    assert len(set(log["case:concept:name"])) == 40
    tools = set(log["concept:name"])
    assert "lookup_order" in tools and "close_ticket" in tools


def test_pricing_model_fallback_for_wrapper_providers():
    from aelio.pricing import step_cost
    direct = step_cost("anthropic", "claude-sonnet-5", 1000, 100)
    wrapped = step_cost("function", "claude-sonnet-5", 1000, 100)
    assert direct == wrapped and direct is not None
    assert step_cost("function", "mystery-model-9", 1000, 100) is None


@pytest.mark.parametrize("key", [
    "gen_ai.usage.cache_read.input_tokens",       # current spec (dotted)
    "gen_ai.usage.cached_input_tokens",           # earlier spelling
    "gen_ai.usage.cache_read_input_tokens",       # AWS Strands (all underscore)
    "llm.token_count.prompt_details.cache_read",  # OpenInference
])
def test_all_four_cached_token_spellings(key):
    """Four spellings are live in the ecosystem; missing one silently zeroes
    cache analysis for that framework."""
    span = {"traceId": "a" * 32, "spanId": "b" * 16, "name": "chat m",
            "startTimeUnixNano": "1", "endTimeUnixNano": "2",
            "attributes": [
                {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
                {"key": "gen_ai.usage.input_tokens", "value": {"intValue": "100"}},
                {"key": "gen_ai.usage.output_tokens", "value": {"intValue": "10"}},
                {"key": key, "value": {"intValue": "64"}}]}
    doc = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
    events, _ = flatten([doc])
    llm = [e for e in events if e.kind == "call_llm"]
    assert llm and llm[0].cached_tokens == 64, f"{key} not read"
