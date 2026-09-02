"""Golden fixtures recorded from REAL framework instrumentation.

pydantic_ai_testmodel.json was recorded live: a Pydantic AI 2.37 agent
(TestModel, two tools) instrumented via Agent.instrument_all(version=5),
exported by the stock OTel SDK over protobuf OTLP/HTTP into aelio's intake,
and spooled to this file. The converter must keep parsing it unchanged.
"""
import json
import os

import pytest

from aelio.events import abstract, flatten

FIXTURE = "testdata/frameworks/pydantic_ai_testmodel.json"

pytestmark = pytest.mark.skipif(not os.path.exists(FIXTURE),
                                reason="framework fixture not recorded")


@pytest.fixture(scope="module")
def parsed():
    with open(FIXTURE) as f:
        doc = json.load(f)
    events, quality = flatten([doc])
    return events, quality, abstract(events)


def test_pydantic_ai_fixture_parses_completely(parsed):
    events, q, cases = parsed
    assert q.unmapped_spans == 0
    assert q.usage_complete_ratio == 1.0
    assert len(cases) == 2, "two agent runs -> two cases"


def test_pydantic_ai_paths_and_identity(parsed):
    _, _, cases = parsed
    for c in cases:
        assert c.path == ("lookup_order", "issue_refund")
        assert c.llm_steps == 2
        assert c.tokens > 0
        # case identity came from gen_ai.conversation.id, so the two runs
        # must not have collapsed into one case
    assert len({c.case_id for c in cases}) == 2


def test_pydantic_ai_tool_arguments_survive(parsed):
    events, _, _ = parsed
    tool_events = [e for e in events if e.kind == "execute_tool"]
    assert len(tool_events) == 4
    args = [json.loads(e.args) for e in tool_events if e.activity == "issue_refund"]
    assert all("amount" in a and "order_total" in a for a in args), \
        "value/freshness rules need tool arguments intact"
