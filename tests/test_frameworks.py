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


# --------------------------------------------------------------------------
# Real spans captured from the two dominant open-source instrumentation
# libraries for LangChain. OpenInference emits NO gen_ai.* attributes at all
# (its own llm.*/tool.* namespace, routed by openinference.span.kind);
# OpenLLMetry 0.62 has migrated to the OTel GenAI conventions. Both must
# produce the same event log.
# --------------------------------------------------------------------------

OI = "testdata/frameworks/openinference_langchain.json"
TL = "testdata/frameworks/openllmetry_langchain.json"


def _parse(path):
    with open(path) as f:
        doc = json.load(f)
    events, quality = flatten([doc])
    return events, quality, abstract(events)


@pytest.mark.skipif(not os.path.exists(OI), reason="fixture not captured")
def test_openinference_langchain_fixture():
    events, q, cases = _parse(OI)
    assert q.unmapped_spans == 0, "OpenInference spans must all map"
    assert q.llm_spans == 3 and q.tool_spans == 2
    assert len(cases) == 1
    assert cases[0].path == ("issue_refund", "close_ticket")


@pytest.mark.skipif(not os.path.exists(TL), reason="fixture not captured")
def test_openllmetry_langchain_fixture():
    events, q, cases = _parse(TL)
    assert q.unmapped_spans == 0
    assert q.llm_spans == 3 and q.tool_spans == 2
    assert len(cases) == 1
    assert cases[0].path == ("issue_refund", "close_ticket")


@pytest.mark.skipif(not (os.path.exists(OI) and os.path.exists(TL)),
                    reason="fixtures not captured")
def test_two_conventions_agree_on_the_same_run():
    """The same agent behaviour, instrumented two entirely different ways,
    must yield the same behavioural path — that is what framework-agnostic
    means in practice."""
    _, _, oi = _parse(OI)
    _, _, tl = _parse(TL)
    assert oi[0].path == tl[0].path
    assert [e.activity for e in oi[0].events if e.kind == "execute_tool"] == \
           [e.activity for e in tl[0].events if e.kind == "execute_tool"]
