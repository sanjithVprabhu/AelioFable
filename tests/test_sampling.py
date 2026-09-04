"""Sampling weights — without these, every frequency claim is wrong.

The failure mode is not gentle degradation. The common tail policy is "keep all
traces with errors", which over-represents precisely the deviant variants this
product exists to surface.
"""
import pytest

from aelio.events import abstract, flatten
from aelio.sampling import (MAX_TH, MAX_WEIGHT, SamplingState,
                            adjusted_count, parse_threshold)
from aelio.variants import variant_table


def span(i, tracestate=None, tool="lookup_order", trace=None):
    s = {"traceId": (trace or f"{i:032x}"), "spanId": f"{i:016x}",
         "name": f"execute_tool {tool}", "startTimeUnixNano": str(i * 10**9),
         "endTimeUnixNano": str(i * 10**9),
         "attributes": [
             {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
             {"key": "gen_ai.tool.name", "value": {"stringValue": tool}},
             {"key": "session.id", "value": {"stringValue": f"s{i}"}}]}
    if tracestate:
        s["traceState"] = tracestate
    return s


def doc(spans):
    return {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}


# ------------------------------------------------------------- the arithmetic

@pytest.mark.parametrize("th,expected", [
    ("0", 1.0),        # everything kept
    ("8", 2.0),        # left-aligned: 0x8 + 13 zeros = 2^55 -> half kept
    ("c", 4.0),        # 0xc0.. = 3/4 rejected -> 1 in 4 kept
    ("e", 8.0),
])
def test_adjusted_count_from_threshold(th, expected):
    assert adjusted_count(f"ot=th:{th}") == pytest.approx(expected)


def test_threshold_is_left_aligned_not_right():
    """`th:8` means 0x8 followed by thirteen zeros. Reading it right-aligned
    gives a weight of 1.0000000000000002 instead of 2 — a silent 50% error."""
    assert parse_threshold("ot=th:8") == 1 << 55
    assert parse_threshold("ot=th:80000000000000") == 1 << 55


def test_tracestate_parsing_is_tolerant():
    assert adjusted_count("congo=t61rcWkgMzE,ot=th:8;rv:1234") == 2.0
    assert adjusted_count("ot=rv:abc;th:8") == 2.0
    assert adjusted_count("  ot=th:8  ") == 2.0
    for absent in (None, "", "congo=t61rcWkgMzE", "ot=rv:abcd", "ot=th:", "ot=th:zz"):
        assert adjusted_count(absent) is None, f"{absent!r} carries no weight"


def test_unknown_is_distinct_from_unsampled():
    """None means 'no weight recoverable', which the caller must report rather
    than silently treat as full sampling."""
    assert adjusted_count(None) is None
    assert adjusted_count("ot=th:0") == 1.0


def test_threshold_bounds():
    assert parse_threshold("ot=th:0") == 0
    assert parse_threshold("ot=th:" + "f" * 14) == MAX_TH - 1
    # spec-valid but absurd: one span claiming to represent 2^56 cases
    assert adjusted_count("ot=th:" + "f" * 14) > 1e16


def test_implausible_weights_are_clamped_and_reported():
    """One malformed span must not swamp every aggregate. Clamped, counted,
    and mentioned — not silently dropped and not silently honoured."""
    st = SamplingState()
    assert st.observe(adjusted_count("ot=th:" + "f" * 14)) == MAX_WEIGHT
    assert st.clamped == 1
    assert "implausible weight" in st.describe()


# ------------------------------------------------------------ through the log

def test_weights_reach_events_and_cases():
    events, q = flatten([doc([span(1, "ot=th:8"), span(2, "ot=th:8")])])
    assert all(e.weight == 2.0 for e in events)
    assert all(c.weight == 2.0 for c in abstract(events))
    assert q.sampling.spans_with_weight == 2
    assert q.sampling.effective_rate == pytest.approx(0.5)
    assert q.sampling.is_sampled


def test_unsampled_log_is_unchanged():
    """Backwards compatibility: no tracestate means weight 1 everywhere, and
    every number is exactly what it was before sampling support existed."""
    events, q = flatten([doc([span(i) for i in range(1, 6)])])
    rows = variant_table(abstract(events))
    assert all(e.weight == 1.0 for e in events)
    assert rows[0].n == 5 and rows[0].weight == 5.0
    assert rows[0].share == 1.0
    assert not q.sampling.is_sampled
    assert q.sampling.spans_without_weight == 5


def test_error_biased_sampling_does_not_distort_shares():
    """The scenario that motivates all of this. A rare failure path is kept at
    100% while the happy path is sampled at 1-in-10. Counting rows says the
    failure is 50% of traffic; weighting says 9%, which is the truth."""
    spans = []
    for i in range(1, 6):                       # 5 happy cases, 10% sampled
        spans.append(span(i, "ot=th:e66666666666", tool="resolve_issue"))
    for i in range(6, 11):                      # 5 failures, kept in full
        spans.append(span(i, "ot=th:0", tool="escalate"))
    events, q = flatten([doc(spans)])
    rows = {r.path[0]: r for r in variant_table(abstract(events))}

    happy, fail = rows["resolve_issue"], rows["escalate"]
    assert happy.n == fail.n == 5, "equal numbers of rows were retained"
    assert fail.share < 0.15, f"failures must not read as half of traffic: {fail.share}"
    assert happy.share > 0.85
    assert happy.weight > 40 and fail.weight == 5.0


def test_spend_is_weighted_too():
    """'22% of your bill' is a population claim, not a row count."""
    def priced(i, ts, cost_tokens):
        return [span(i, ts),
                {"traceId": f"{i:032x}", "spanId": f"{i + 500:016x}",
                 "name": "chat m", "startTimeUnixNano": str(i * 10**9),
                 "endTimeUnixNano": str(i * 10**9), "traceState": ts,
                 "attributes": [
                     {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
                     {"key": "gen_ai.provider.name", "value": {"stringValue": "anthropic"}},
                     {"key": "gen_ai.request.model",
                      "value": {"stringValue": "claude-sonnet-5"}},
                     {"key": "gen_ai.usage.input_tokens",
                      "value": {"intValue": str(cost_tokens)}},
                     {"key": "gen_ai.usage.output_tokens", "value": {"intValue": "10"}}]}]
    spans = priced(1, "ot=th:8", 1000) + priced(2, "ot=th:0", 1000)
    events, _ = flatten([doc(spans)])
    rows = variant_table(abstract(events))
    assert len(rows) == 1
    only = rows[0]
    assert only.weight == 3.0, "one case counts twice, the other once"
    per_case = only.med_cost
    assert only.spend == pytest.approx(per_case * 3, rel=1e-6), \
        "spend must be the population estimate, not the sum of observed rows"


# ---------------------------------------------------------------- reporting

def test_state_reports_rather_than_guesses():
    st = SamplingState()
    assert st.describe() == "no spans"
    for _ in range(9):
        st.observe(None)
    assert "no sampling information" in st.describe()
    st2 = SamplingState()
    for _ in range(10):
        st2.observe(10.0)
    assert "10.0% of traffic retained" in st2.describe()
    assert st2.coverage == 1.0
    st3 = SamplingState()
    st3.observe(2.0)
    st3.observe(None)
    assert "carried no weight" in st3.describe()
    assert st3.coverage == 0.5


def test_truncated_spans_are_counted():
    """SDK limits silently drop attributes past 128; a non-zero count means
    anything concluded from that span is suspect."""
    s = span(1)
    s["droppedAttributesCount"] = 4
    s["droppedEventsCount"] = 2
    _, q = flatten([doc([s, span(2)])])
    assert q.truncated_spans == 1 and q.dropped_fields == 6
