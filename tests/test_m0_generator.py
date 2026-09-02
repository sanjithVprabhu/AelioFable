"""M0 unit tests: the synthetic generator itself must be trustworthy."""
import json

from aelio.events import abstract, attr_value, flatten
from aelio.synth import generate, to_otlp_docs


def test_determinism_same_seed_identical_output():
    a, _ = generate(200, seed=7)
    b, _ = generate(200, seed=7)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_different_seeds_differ():
    a, _ = generate(50, seed=1)
    b, _ = generate(50, seed=2)
    assert json.dumps(a) != json.dumps(b)


def test_span_schema_required_attrs():
    cases, _ = generate(50, seed=3)
    for case in cases:
        for s in case:
            op = attr_value(s, "gen_ai.operation.name")
            assert op in ("invoke_agent", "chat", "execute_tool")
            assert s["traceId"] and s["spanId"]
            if op == "chat":
                assert attr_value(s, "gen_ai.usage.input_tokens") is not None
                assert attr_value(s, "gen_ai.usage.output_tokens") is not None
                assert attr_value(s, "gen_ai.provider.name") == "anthropic"
            if op == "execute_tool":
                assert attr_value(s, "gen_ai.tool.name") is not None


def test_timestamps_monotonic_and_bracketed():
    cases, _ = generate(50, seed=4)
    for case in cases:
        root = case[0]
        assert attr_value(root, "gen_ai.operation.name") == "invoke_agent"
        start = int(root["startTimeUnixNano"])
        end = int(root["endTimeUnixNano"])
        prev = start
        for s in case[1:]:
            t = int(s["startTimeUnixNano"])
            assert t >= prev, "child span times must be monotonic"
            prev = t
            assert start <= t <= end, "children inside the agent_start..agent_finish bracket"


def test_flatten_token_accounting_matches_spans():
    cases, _ = generate(100, seed=5)
    expected = 0
    for case in cases:
        for s in case:
            tin = attr_value(s, "gen_ai.usage.input_tokens")
            tout = attr_value(s, "gen_ai.usage.output_tokens")
            expected += (tin or 0) + (tout or 0)
    events, q = flatten(to_otlp_docs(cases))
    got = sum(c.tokens for c in abstract(events))
    assert got == expected
    assert q.usage_complete_ratio == 1.0
    assert q.unmapped_spans == 0


def test_every_case_is_bracketed_in_event_log():
    cases, _ = generate(60, seed=6)
    events, _ = flatten(to_otlp_docs(cases))
    by_case = {}
    for e in events:
        by_case.setdefault(e.case_id, []).append(e.kind)
    assert len(by_case) == 60
    for kinds in by_case.values():
        assert kinds[0] == "agent_start"
        assert kinds[-1] == "agent_finish"
