"""Failure as a first-class signal.

Before this, failure was readable only from an `aelio.outcome` attribute that
nothing but Aelio's own instrumentation writes — so a tool that threw on every
call looked exactly like one that succeeded. These tests pin the three
OTel-standard span signals, and pin the boundaries too: UNSET is not an error,
and an app's explicit outcome still wins.
"""
import json

from aelio.events import abstract, flatten, span_failure
from aelio.findings import find_all
from aelio.store import read_parquet, write_parquet
from aelio.variants import variant_table


def _attr(key, value):
    return {"key": key, "value": {"stringValue": value}}


def _span(name, op, *, status=None, attrs=(), events=(), tid="t1", sid="s1"):
    s = {"name": name, "traceId": tid, "spanId": sid,
         "startTimeUnixNano": 1, "endTimeUnixNano": 2,
         "attributes": [_attr("gen_ai.operation.name", op), *attrs]}
    if status is not None:
        s["status"] = status
    if events:
        s["events"] = list(events)
    return s


def _doc(spans):
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}


def _tool(name, *, attrs=(), **kw):
    return _span(f"execute_tool {name}", "execute_tool",
                 attrs=[_attr("gen_ai.tool.name", name), *attrs], **kw)


# ------------------------------------------------------------ the raw signal

def test_status_error_is_a_failure_in_both_encodings():
    """OTLP writes the status code as a number or as its enum name."""
    for code in (2, "2", "STATUS_CODE_ERROR"):
        failed, etype = span_failure(_tool("t", status={"code": code}))
        assert failed is True, code
        assert etype is None


def test_unset_and_ok_are_not_failures():
    """The common case: SDKs that never set a status at all.

    Reading UNSET as an error would mark every span from those SDKs failed,
    which is the single most expensive false positive available here.
    """
    for status in (None, {}, {"code": 0}, {"code": "STATUS_CODE_UNSET"},
                   {"code": 1}, {"code": "STATUS_CODE_OK"}):
        assert span_failure(_tool("t", status=status))[0] is False, status


def test_error_type_attribute_is_read_and_implies_failure():
    failed, etype = span_failure(_tool("t", attrs=[_attr("error.type", "TimeoutError")]))
    assert (failed, etype) == (True, "TimeoutError")


def test_exception_event_counts_even_when_the_status_is_ok():
    """RecordException does not set span status. The step still raised, and
    'a tool threw and the agent recovered' is the fact an audit wants."""
    ex = {"name": "exception",
          "attributes": [_attr("exception.type", "ValueError"),
                         _attr("exception.message", "bad sku")]}
    failed, etype = span_failure(_tool("t", status={"code": 1}, events=[ex]))
    assert (failed, etype) == (True, "ValueError")


def test_non_exception_span_events_are_ignored():
    ev = {"name": "gen_ai.user.message", "attributes": [_attr("x", "y")]}
    assert span_failure(_tool("t", events=[ev]))[0] is False


def test_error_type_attribute_wins_over_the_exception_event():
    ex = {"name": "exception", "attributes": [_attr("exception.type", "ValueError")]}
    _, etype = span_failure(
        _tool("t", attrs=[_attr("error.type", "TimeoutError")], events=[ex]))
    assert etype == "TimeoutError"


# -------------------------------------------------------- through the events

def test_failure_reaches_the_event_for_every_operation_kind():
    docs = [_doc([
        _tool("lookup", status={"code": 2}, sid="a"),
        _span("chat gpt", "chat", status={"code": 2},
              attrs=[_attr("error.type", "RateLimit")], sid="b"),
    ])]
    events, q = flatten(docs)
    assert q.error_spans == 2
    by_kind = {e.kind: e for e in events}
    assert by_kind["execute_tool"].failed is True
    assert by_kind["call_llm"].failed is True
    assert by_kind["call_llm"].error_type == "RateLimit"


def test_a_runs_failure_lands_on_the_finish_not_the_start():
    docs = [_doc([_span("agent", "invoke_agent", status={"code": 2},
                        attrs=[_attr("gen_ai.conversation.id", "c1")])])]
    events, _ = flatten(docs)
    start = next(e for e in events if e.kind == "agent_start")
    finish = next(e for e in events if e.kind == "agent_finish")
    assert start.failed is False
    assert finish.failed is True


def test_clean_traces_report_zero_and_stay_unflagged():
    events, q = flatten([_doc([_tool("lookup"), _tool("reply", sid="b")])])
    assert q.error_spans == 0
    assert all(e.failed is False and e.error_type is None for e in events)


# --------------------------------------------------------- through the cases

def _case_docs():
    ex = {"name": "exception", "attributes": [_attr("exception.type", "ValueError")]}
    return [_doc([
        _span("agent", "invoke_agent",
              attrs=[_attr("gen_ai.conversation.id", "c1")], sid="root"),
        _tool("lookup", sid="a"),
        _tool("charge", status={"code": 2},
              attrs=[_attr("error.type", "TimeoutError")], sid="b"),
        _tool("charge", events=[ex], sid="c"),
    ])]


def test_a_case_counts_its_failed_steps_and_collects_error_types():
    case = abstract(flatten(_case_docs())[0])[0]
    assert case.failed_steps == 2
    assert case.failed is True
    assert sorted(case.error_types) == ["TimeoutError", "ValueError"]


def test_a_failed_case_is_no_longer_an_unknown_outcome():
    """The gap this closes: the store knew every case's path and cost but not
    whether it worked."""
    assert abstract(flatten(_case_docs())[0])[0].outcome == "error"


def test_an_explicit_outcome_still_wins_over_the_inferred_one():
    """The app knows better than we do. `aelio.outcome` is not overwritten."""
    docs = _case_docs()
    docs[0]["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"].append(
        _attr("aelio.outcome", "resolved"))
    case = abstract(flatten(docs)[0])[0]
    assert case.outcome == "resolved"
    assert case.failed_steps == 2       # still recorded, just not the verdict


def test_failure_does_not_change_the_path_or_the_variant():
    """A failed step is still a step the agent took."""
    cases = abstract(flatten(_case_docs())[0])
    assert cases[0].path == ("lookup", "charge ⟲")
    assert variant_table(cases)[0].n == 1


# ------------------------------------------------------------- the finding

def _many(n_fail, n_ok):
    spans = []
    for i in range(n_fail):
        spans.append(_tool("charge", status={"code": 2},
                           attrs=[_attr("error.type", "TimeoutError")],
                           tid=f"t{i}", sid=f"f{i}"))
    for i in range(n_ok):
        spans.append(_tool("charge", tid=f"u{i}", sid=f"o{i}"))
    return abstract(flatten([_doc(spans)])[0])


def test_a_failing_tool_becomes_a_finding():
    cases = _many(4, 6)
    f = next(f for f in find_all(cases, variant_table(cases))
             if f.fid == "tool-failure-charge")
    assert f.severity == "high"          # 40% >= the 20% high threshold
    assert "4 of 10 charge calls" in f.detail
    assert "TimeoutError" in f.detail


def test_a_rare_failure_is_not_a_finding():
    cases = _many(1, 99)                 # 1% — noise, not a pattern
    assert not [f for f in find_all(cases, variant_table(cases))
                if f.fid.startswith("tool-failure")]


def test_too_few_calls_to_have_a_rate_is_not_a_finding():
    cases = _many(1, 1)                  # 50%, but of two calls
    assert not [f for f in find_all(cases, variant_table(cases))
                if f.fid.startswith("tool-failure")]


def test_the_failure_rate_is_weighted_not_counted():
    """Tail policies routinely keep every errored trace and sample the rest.
    Counting retained rows would report this tool as failing half the time."""
    spans = []
    for i in range(5):                   # errors: kept in full, weight 1
        spans.append(_tool("charge", status={"code": 2}, tid=f"e{i}", sid=f"e{i}"))
    for i in range(5):                   # successes: 1-in-10, weight 10
        s = _tool("charge", tid=f"k{i}", sid=f"k{i}")
        s["traceState"] = "ot=th:e666666666666"
        spans.append(s)
    cases = abstract(flatten([_doc(spans)])[0])
    hits = [f for f in find_all(cases, variant_table(cases))
            if f.fid == "tool-failure-charge"]
    # 5 failures against a population of 5 + ~50 successes: ~9%, not 50%
    assert hits and hits[0].severity == "medium"
    assert hits[0].title == "charge fails 9% of the time"


# ---------------------------------------------------------------- the store

def test_the_new_columns_round_trip_through_parquet(tmp_path):
    path = str(tmp_path / "events.parquet")
    write_parquet(abstract(flatten(_case_docs())[0])[0].events, path)
    back = {e.span_id: e for e in read_parquet(path)}
    assert back["b"].failed is True and back["b"].error_type == "TimeoutError"
    assert back["a"].failed is False and back["a"].error_type is None


def test_describe_reports_the_version_the_files_carry_not_this_build(tmp_path):
    """A store appended to across an upgrade holds parts of both versions.
    Reporting the module constant would hide exactly that."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    from aelio.store import SCHEMA_VERSION, describe, write_parquet

    store = tmp_path / "store"
    store.mkdir()
    # a part written before the version stamp existed
    pq.write_table(pa.table({"case_id": ["old"], "seq": pa.array([0], pa.int32()),
                             "kind": ["execute_tool"], "activity": ["lookup"],
                             "ts": pa.array([1], pa.int64()),
                             "source": ["otel_genai"]}),
                   str(store / "old.parquet"))
    assert describe(str(store))["schema_versions"] == [1]

    write_parquet(abstract(flatten(_case_docs())[0])[0].events,
                  str(store / "new.parquet"))
    d = describe(str(store))
    assert d["schema_versions"] == [1, SCHEMA_VERSION]
    assert d["schema_version"] == SCHEMA_VERSION


def test_a_store_written_before_these_columns_existed_still_reads(tmp_path):
    """Columns are appended, never reordered, so old parts stay readable."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    path = str(tmp_path / "old.parquet")
    pq.write_table(pa.table({"case_id": ["c1"], "seq": pa.array([0], pa.int32()),
                             "kind": ["execute_tool"], "activity": ["lookup"],
                             "ts": pa.array([1], pa.int64())}), path)
    (e,) = read_parquet(path)
    assert (e.activity, e.failed, e.error_type) == ("lookup", False, None)


def test_stacktraces_and_exception_messages_never_reach_disk():
    """The failure signal must not smuggle content past the intake.

    A stacktrace embeds local paths and source lines, and an exception message
    routinely quotes the argument that caused it. Redaction previously walked
    only `span["attributes"]`, so both were written out in full.
    """
    from aelio.intake import redact
    ex = {"name": "exception", "attributes": [
        _attr("exception.type", "KeyError"),
        _attr("exception.message", "no such customer: ada@example.com"),
        _attr("exception.stacktrace", 'File "/home/me/app/tools.py", line 12'),
    ]}
    doc, dropped = redact(_doc([_tool("lookup", status={"code": 2}, events=[ex])]))
    assert dropped == 2
    blob = json.dumps(doc)
    assert "ada@example.com" not in blob
    assert "/home/me/app" not in blob
    assert "KeyError" in blob                     # the signal itself survives
    # and it is still readable as a failure afterwards
    events, q = flatten([doc])
    assert q.error_spans == 1
    assert events[0].error_type == "KeyError"


def test_keeping_content_keeps_the_stacktrace_too(tmp_path):
    """`--keep-content` is the documented opt-out and must cover events too,
    or debugging a failure would need a second, undocumented switch."""
    import glob
    import os
    import urllib.request

    from aelio.intake import IntakeServer

    ex = {"name": "exception", "attributes": [
        _attr("exception.stacktrace", 'File "/home/me/app/tools.py", line 12')]}
    srv = IntakeServer(str(tmp_path), port=0, keep_content=True)
    srv.serve_background()
    try:
        doc = _doc([_tool("lookup", status={"code": 2}, events=[ex])])
        req = urllib.request.Request(
            f"http://127.0.0.1:{srv.port}/v1/traces",
            data=json.dumps(doc).encode(), method="POST",
            headers={"Content-Type": "application/json"})
        assert urllib.request.urlopen(req, timeout=10).status == 200
        blob = "".join(open(p).read()
                       for p in glob.glob(os.path.join(srv.out_dir, "*.json")))
        assert "/home/me/app/tools.py" in blob
        assert srv.attrs_redacted == 0
    finally:
        srv.shutdown()


def test_the_gate_error_payload_is_not_mistaken_for_a_span_failure():
    """A blocked call returns a structured error to the model, but the tool
    span itself completed normally — the gate's own decision is the record."""
    payload = json.dumps({"error": "constraint_violation", "rule": "R-01"})
    s = _tool("issue_refund", attrs=[_attr("gen_ai.tool.call.arguments", payload)])
    assert span_failure(s) == (False, None)


# ------------------------------------------- exceptions arriving as logs
# OpenTelemetry is deprecating the Span Events API in favour of log-based
# events correlated by trace context, and exceptions-on-spans is already
# deprecated in favour of exceptions-in-logs. Both forms will coexist for
# years, so reading only spans makes a modern SDK's failures invisible.

def _log_record(**kw):
    rec = {"timeUnixNano": "3", "severityNumber": kw.pop("severity", 17)}
    rec.update(kw)
    return rec


def _logs_doc(records):
    return {"resourceLogs": [{"scopeLogs": [{"logRecords": list(records)}]}]}


def _exception_log(trace, span=None, etype="ValueError", **kw):
    attrs = [_attr("exception.type", etype),
             _attr("exception.message", "customer ada@example.com not found"),
             _attr("exception.stacktrace", 'File "/home/me/app/tools.py", line 12')]
    rec = _log_record(eventName="exception", traceId=trace, attributes=attrs,
                      body={"stringValue": "ValueError: ada@example.com not found"},
                      **kw)
    if span:
        rec["spanId"] = span
    return rec


def test_an_exception_log_fails_the_span_it_names():
    docs = [_doc([_tool("charge", tid="t9", sid="s9")]),
            _logs_doc([_exception_log("t9", "s9", "TimeoutError")])]
    events, q = flatten(docs)
    tool = next(e for e in events if e.kind == "execute_tool")
    assert (tool.failed, tool.error_type) == (True, "TimeoutError")
    assert q.log_exceptions == 1 and q.unjoined_log_exceptions == 0


def test_an_exception_log_naming_only_a_trace_fails_the_run():
    """It failed the run without saying which step — `agent_finish` is the
    honest place for that, not a step picked arbitrarily."""
    docs = [_doc([_span("agent", "invoke_agent", tid="t8", sid="root",
                        attrs=[_attr("gen_ai.conversation.id", "c8")]),
                  _tool("charge", tid="t8", sid="s8")]),
            _logs_doc([_exception_log("t8", etype="KeyError")])]
    events, q = flatten(docs)
    finish = next(e for e in events if e.kind == "agent_finish")
    tool = next(e for e in events if e.kind == "execute_tool")
    assert (finish.failed, finish.error_type) == (True, "KeyError")
    assert tool.failed is False, "no step was named; do not invent one"
    assert q.unjoined_log_exceptions == 0


def test_an_exception_naming_a_span_we_never_received_is_counted_not_dropped():
    docs = [_doc([_tool("charge", tid="t7", sid="s7")]),
            _logs_doc([_exception_log("nosuchtrace", "nosuchspan")])]
    _, q = flatten(docs)
    assert q.log_exceptions == 1
    assert q.unjoined_log_exceptions == 1, "silence here would read as health"


def test_the_three_spellings_of_an_exception_record_are_all_recognised():
    """`EventName` (current), a namespaced one, the older `event.name`
    attribute, and emitters that set neither but carry `exception.type`."""
    records = [
        _log_record(eventName="exception", traceId="t1", spanId="a1",
                    attributes=[_attr("exception.type", "E1")]),
        _log_record(eventName="acme.lib.exception", traceId="t1", spanId="a2",
                    attributes=[_attr("exception.type", "E2")]),
        _log_record(traceId="t1", spanId="a3",
                    attributes=[_attr("event.name", "exception"),
                                _attr("exception.type", "E3")]),
        _log_record(traceId="t1", spanId="a4",
                    attributes=[_attr("exception.type", "E4")]),
    ]
    spans = [_tool(f"t{i}", tid="t1", sid=f"a{i}") for i in range(1, 5)]
    events, q = flatten([_doc(spans), _logs_doc(records)])
    assert q.log_exceptions == 4 and q.unjoined_log_exceptions == 0
    assert {e.error_type for e in events if e.kind == "execute_tool"} == \
        {"E1", "E2", "E3", "E4"}


def test_ordinary_log_records_are_not_failures():
    records = [_log_record(eventName="gen_ai.user.message", traceId="t1",
                           spanId="s1", severity=9),
               _log_record(traceId="t1", spanId="s1",
                           attributes=[_attr("log.level", "info")])]
    events, q = flatten([_doc([_tool("charge", tid="t1", sid="s1")]),
                         _logs_doc(records)])
    assert q.log_exceptions == 0
    assert all(e.failed is False for e in events)


def test_a_logged_exception_reaches_the_case_and_the_finding():
    docs = [_doc([_tool("charge", tid=f"t{i}", sid=f"s{i}") for i in range(10)]),
            _logs_doc([_exception_log(f"t{i}", f"s{i}", "TimeoutError")
                       for i in range(4)])]
    cases = abstract(flatten(docs)[0])
    assert sum(c.failed_steps for c in cases) == 4
    f = next(f for f in find_all(cases, variant_table(cases))
             if f.fid == "tool-failure-charge")
    assert "4 of 10 charge calls" in f.detail and "TimeoutError" in f.detail


def test_log_bodies_and_stacktraces_never_reach_disk():
    """The same contract as span events: the signal survives, the text does not."""
    from aelio.intake import redact_logs

    doc, dropped = redact_logs(_logs_doc([_exception_log("t1", "s1")]))
    assert dropped == 3                      # body + message + stacktrace
    blob = json.dumps(doc)
    assert "ada@example.com" not in blob
    assert "/home/me/app" not in blob
    assert "ValueError" in blob              # exception.type stays: it is the signal
    rec = doc["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
    assert (rec["traceId"], rec["spanId"]) == ("t1", "s1"), "join key must survive"
