"""Intake endpoint tests: JSON and protobuf OTLP in, spool out, auth, hostility.

Includes the genuine end-to-end: the real OpenTelemetry SDK exporting over
OTLP/HTTP protobuf into Aelio's intake, then the analysis pipeline reading the
spool — no Aelio code on the sending side.
"""
import json
import os
import threading
import urllib.error
import urllib.request

import pytest

from aelio.convert import read_folder
from aelio.events import abstract
from aelio.intake import IntakeServer
from aelio.synth import generate, to_otlp_docs


def _post(port, path="/v1/traces", data=b"{}", ctype="application/json", token=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method="POST")
    req.add_header("Content-Type", ctype)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


@pytest.fixture()
def server(tmp_path):
    srv = IntakeServer(str(tmp_path), port=0)
    srv.serve_background()
    yield srv
    srv.shutdown()


def test_json_post_spools_and_analyzes(server):
    cases, _ = generate(25, seed=21)
    for doc in to_otlp_docs(cases, batch=10):
        status, body = _post(server.port, data=json.dumps(doc).encode())
        assert status == 200 and "partialSuccess" in body
    res = read_folder(server.out_dir)
    assert res.ok and res.files_read == 3 and not res.files_skipped
    assert len(abstract(res.events)) == 25
    assert server.received == 3 and server.rejected == 0


def test_healthz(server):
    with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/healthz", timeout=5) as r:
        assert r.status == 200 and json.loads(r.read())["status"] == "ok"


def test_batch_callback_runs_after_atomic_spool(tmp_path):
    seen = []

    def landed(doc, path):
        assert os.path.exists(path), "callback must never observe a partial batch"
        seen.append((doc, path))

    srv = IntakeServer(str(tmp_path), port=0, on_batch=landed)
    srv.serve_background()
    try:
        doc = to_otlp_docs(generate(2, seed=222)[0])[0]
        assert _post(srv.port, data=json.dumps(doc).encode())[0] == 200
        assert len(seen) == 1 and srv.callback_errors == 0
    finally:
        srv.shutdown()


def test_bearer_token_enforced(tmp_path):
    srv = IntakeServer(str(tmp_path), port=0, token="s3cret")
    srv.serve_background()
    try:
        assert _post(srv.port)[0] == 401
        assert _post(srv.port, token="wrong")[0] == 401
        assert _post(srv.port, token="s3cret")[0] == 200
        assert srv.rejected == 2
    finally:
        srv.shutdown()


def test_hostile_payloads_rejected_cleanly(server):
    assert _post(server.port, data=b"{broken json")[0] == 400
    assert _post(server.port, data=b"[1,2,3]")[0] == 400
    assert _post(server.port, data=b"x", ctype="text/plain")[0] == 415
    # /v1/metrics is now accepted-and-discarded (a collector posts to all three
    # pipelines); an unserved path still 404s.
    assert _post(server.port, path="/v1/profiles")[0] == 404
    assert server.received == 0
    # a clean batch still works after the garbage
    doc = to_otlp_docs(generate(2, seed=22)[0])[0]
    assert _post(server.port, data=json.dumps(doc).encode())[0] == 200


def test_concurrent_posts_all_land(server):
    docs = to_otlp_docs(generate(40, seed=23)[0], batch=2)  # 20 batches
    errs = []

    def send(d):
        try:
            assert _post(server.port, data=json.dumps(d).encode())[0] == 200
        except Exception as e:  # pragma: no cover
            errs.append(e)

    threads = [threading.Thread(target=send, args=(d,)) for d in docs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errs and server.received == 20
    res = read_folder(server.out_dir)
    assert len(abstract(res.events)) == 40


def test_real_otel_sdk_protobuf_end_to_end(server):
    """The genuine intake gate: a stock OTel SDK exporter, protobuf on the
    wire, GenAI semconv attributes — then Aelio analyzes what landed."""
    pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": "toy-agent"}))
    exporter = OTLPSpanExporter(endpoint=f"http://127.0.0.1:{server.port}/v1/traces")
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("toy")

    with tracer.start_as_current_span("invoke_agent toy-agent") as root:
        root.set_attribute("gen_ai.operation.name", "invoke_agent")
        root.set_attribute("gen_ai.agent.name", "toy-agent")
        root.set_attribute("session.id", "sdk_ses_1")
        for step, tool in (("chat", None), ("execute_tool", "lookup_order"),
                           ("chat", None), ("execute_tool", "close_ticket")):
            with tracer.start_as_current_span(f"{step} {tool or 'claude-sonnet-5'}") as sp:
                sp.set_attribute("gen_ai.operation.name", step)
                if step == "chat":
                    sp.set_attribute("gen_ai.provider.name", "anthropic")
                    sp.set_attribute("gen_ai.request.model", "claude-sonnet-5")
                    sp.set_attribute("gen_ai.usage.input_tokens", 1200)
                    sp.set_attribute("gen_ai.usage.output_tokens", 200)
                else:
                    sp.set_attribute("gen_ai.tool.name", tool)
    provider.shutdown()  # flush

    assert server.received >= 1, "SDK protobuf export did not land"
    res = read_folder(server.out_dir)
    cases = abstract(res.events)
    assert len(cases) == 1
    c = cases[0]
    assert c.case_id == "sdk_ses_1"
    assert c.path == ("lookup_order", "close_ticket")
    assert c.tokens == 2 * 1400
    assert res.quality.usage_complete_ratio == 1.0


def test_protobuf_ids_normalised_to_hex(server):
    """Protobuf bytes ids decode to base64; OTLP/JSON specifies hex. Without
    normalisation, ids from the two encodings never correlate."""
    pytest.importorskip("opentelemetry.sdk.trace")
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(
        OTLPSpanExporter(endpoint=f"http://127.0.0.1:{server.port}/v1/traces")))
    tracer = provider.get_tracer("t")
    with tracer.start_as_current_span("invoke_agent a") as sp:
        sp.set_attribute("gen_ai.operation.name", "invoke_agent")
        sp.set_attribute("session.id", "hexcheck")
        expected = format(sp.get_span_context().trace_id, "032x")
    provider.shutdown()

    import glob
    spans = []
    for p in glob.glob(os.path.join(server.out_dir, "*.json")):
        with open(p) as f:
            doc = json.load(f)
        for rs in doc["resourceSpans"]:
            for ss in rs["scopeSpans"]:
                spans.extend(ss["spans"])
    assert spans
    tid = spans[0]["traceId"]
    assert tid == expected, "protobuf trace id must normalise to the SDK's hex id"
    assert len(tid) == 32 and all(c in "0123456789abcdef" for c in tid)


def test_content_is_redacted_before_it_reaches_disk(server):
    """The contract is 'message text is never ingested'. That must be true of
    what lands on disk, not only of what analysis reads."""
    import glob
    doc = json.load(open("testdata/frameworks/pydantic_ai_testmodel.json"))
    assert _post(server.port, data=json.dumps(doc).encode())[0] == 200
    on_disk = ""
    for p in glob.glob(os.path.join(server.out_dir, "*.json")):
        with open(p) as f:
            on_disk += f.read()
    for banned in ("gen_ai.input.messages", "gen_ai.output.messages",
                   "pydantic_ai.all_messages", "gen_ai.tool.call.result",
                   "model_request_parameters"):
        assert banned not in on_disk, f"{banned} reached disk"
    assert "gen_ai.tool.call.arguments" in on_disk, "tool args are the fact ledger"
    assert server.attrs_redacted > 0


def test_redaction_does_not_change_the_analysis(server, tmp_path):
    from aelio.events import abstract as _abstract
    from aelio.events import flatten as _flatten
    doc = json.load(open("testdata/frameworks/pydantic_ai_testmodel.json"))
    before = _abstract(_flatten([json.loads(json.dumps(doc))])[0])
    _post(server.port, data=json.dumps(doc).encode())
    after = _abstract(read_folder(server.out_dir).events)
    assert [(c.case_id, c.path, c.tokens) for c in before] == \
           [(c.case_id, c.path, c.tokens) for c in after]


def test_keep_content_opt_out(tmp_path):
    srv = IntakeServer(str(tmp_path), port=0, keep_content=True)
    srv.serve_background()
    try:
        doc = json.load(open("testdata/frameworks/pydantic_ai_testmodel.json"))
        assert _post(srv.port, data=json.dumps(doc).encode())[0] == 200
        import glob
        blob = "".join(open(p).read() for p in glob.glob(os.path.join(srv.out_dir, "*.json")))
        assert "gen_ai.input.messages" in blob
        assert srv.attrs_redacted == 0
    finally:
        srv.shutdown()


def test_keep_prompts_retains_only_explicit_prompt_text(tmp_path):
    srv = IntakeServer(str(tmp_path), port=0, keep_prompts=True)
    srv.serve_background()
    try:
        doc = {"resourceSpans": [{"scopeSpans": [{"spans": [{
            "traceId": "a" * 32, "spanId": "b" * 16, "name": "prompt user",
            "startTimeUnixNano": "1", "endTimeUnixNano": "2",
            "attributes": [
                {"key": "gen_ai.operation.name",
                 "value": {"stringValue": "prompt"}},
                {"key": "aelio.prompt.text",
                 "value": {"stringValue": "Where is order 7?"}},
                {"key": "gen_ai.tool.call.result",
                 "value": {"stringValue": "private result"}},
            ]}]}]}]}
        assert _post(srv.port, data=json.dumps(doc).encode())[0] == 200
        import glob
        blob = "".join(open(p).read()
                       for p in glob.glob(os.path.join(srv.out_dir, "*.json")))
        assert "Where is order 7?" in blob
        assert "private result" not in blob
    finally:
        srv.shutdown()


def test_result_hashes_survive_redaction(server):
    """Data flow needs to know what each step produced. Hashing before the
    raw result is dropped keeps that possible with no content on disk."""
    import glob
    from aelio.ir import build_graph, value_hash
    doc = {"resourceSpans": [{"scopeSpans": [{"spans": [
        {"traceId": "c" * 32, "spanId": "1" * 16, "name": "invoke_agent a",
         "startTimeUnixNano": "1", "endTimeUnixNano": "9", "attributes": [
             {"key": "gen_ai.operation.name", "value": {"stringValue": "invoke_agent"}},
             {"key": "session.id", "value": {"stringValue": "rh1"}}]},
        {"traceId": "c" * 32, "spanId": "2" * 16, "name": "execute_tool lookup",
         "startTimeUnixNano": "2", "endTimeUnixNano": "3", "attributes": [
             {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
             {"key": "gen_ai.tool.name", "value": {"stringValue": "lookup_order"}},
             {"key": "gen_ai.tool.call.arguments", "value": {"stringValue": '{"customer":"acme-corp"}'}},
             {"key": "gen_ai.tool.call.result", "value": {"stringValue": '{"order_id":774421}'}}]},
        {"traceId": "c" * 32, "spanId": "3" * 16, "name": "execute_tool refund",
         "startTimeUnixNano": "4", "endTimeUnixNano": "5", "attributes": [
             {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
             {"key": "gen_ai.tool.name", "value": {"stringValue": "issue_refund"}},
             {"key": "gen_ai.tool.call.arguments", "value": {"stringValue": '{"order_id":774421}'}}]}]}]}]}
    assert _post(server.port, data=json.dumps(doc).encode())[0] == 200

    blob = "".join(open(p).read() for p in glob.glob(os.path.join(server.out_dir, "*.json")))
    # arguments are kept on purpose (they are the fact ledger); the RESULT is not
    assert "gen_ai.tool.call.result" not in blob, "raw results must not reach disk"
    assert "aelio.result.hashes" in blob

    events = read_folder(server.out_dir).events
    graph = build_graph("rh1", events)
    assert graph.data_edges, "the refund must link back to the lookup"
    consumer = [o for o in graph.ops if o.tool_name == "issue_refund"][0]
    assert consumer.data_pred and consumer.inputs[0].hash == value_hash("774421")


# ------------------------------------------- the other two OTLP pipelines
# A collector configured with traces, metrics and logs POSTs to all three
# paths. 404ing two of them makes the collector retry and back off, which
# reads as an outage rather than as a design decision.

def _exception_logs_doc(trace="a" * 32, span="b" * 16):
    return {"resourceLogs": [{"scopeLogs": [{"logRecords": [{
        "timeUnixNano": "3", "severityNumber": 17, "eventName": "exception",
        "traceId": trace, "spanId": span,
        "body": {"stringValue": "ValueError: no such customer ada@example.com"},
        "attributes": [
            {"key": "exception.type", "value": {"stringValue": "ValueError"}},
            {"key": "exception.message",
             "value": {"stringValue": "no such customer ada@example.com"}},
            {"key": "exception.stacktrace",
             "value": {"stringValue": 'File "/home/me/app/tools.py", line 12'}},
        ]}]}]}]}


def test_metrics_are_accepted_and_discarded(server):
    status, body = _post(server.port, path="/v1/metrics",
                         data=json.dumps({"resourceMetrics": []}).encode())
    assert status == 200 and "partialSuccess" in body
    assert server.metrics_discarded == 1
    assert not os.listdir(server.out_dir), "nothing to store: metrics have no case"


def test_logs_are_accepted_spooled_and_redacted(server):
    status, body = _post(server.port, path="/v1/logs",
                         data=json.dumps(_exception_logs_doc()).encode())
    assert status == 200 and "partialSuccess" in body
    assert server.logs_received == 1
    names = os.listdir(server.out_dir)
    assert names and names[0].startswith("logs-"), "logs are not trace batches"

    blob = "".join(open(os.path.join(server.out_dir, n)).read() for n in names)
    assert "ada@example.com" not in blob
    assert "/home/me/app" not in blob
    assert "ValueError" in blob             # the signal survives redaction
    assert server.attrs_redacted == 3       # body + message + stacktrace


def test_an_unknown_path_still_404s_and_names_what_is_served(server):
    status, body = _post(server.port, path="/v1/anything")
    assert status == 404
    for served in ("/v1/traces", "/v1/logs", "/v1/metrics"):
        assert served in body["error"]


def test_healthz_reports_the_other_two_pipelines(server):
    _post(server.port, path="/v1/metrics", data=b'{"resourceMetrics":[]}')
    _post(server.port, path="/v1/logs",
          data=json.dumps(_exception_logs_doc()).encode())
    with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/healthz") as r:
        health = json.loads(r.read())
    assert health["logs_received"] == 1 and health["metrics_discarded"] == 1


def test_a_logged_exception_joins_the_trace_it_names_end_to_end(server):
    """The whole point: spans and logs arrive on different endpoints, and the
    failure has to land on the step the log names."""
    trace, span = "c" * 32, "d" * 16
    doc = {"resourceSpans": [{"scopeSpans": [{"spans": [{
        "traceId": trace, "spanId": span, "name": "execute_tool charge",
        "startTimeUnixNano": "1", "endTimeUnixNano": "2",
        "attributes": [
            {"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}},
            {"key": "gen_ai.tool.name", "value": {"stringValue": "charge"}},
        ]}]}]}]}
    assert _post(server.port, data=json.dumps(doc).encode())[0] == 200
    assert _post(server.port, path="/v1/logs",
                 data=json.dumps(_exception_logs_doc(trace, span)).encode())[0] == 200

    res = read_folder(server.out_dir)
    tool = next(e for e in res.events if e.kind == "execute_tool")
    assert (tool.failed, tool.error_type) == (True, "ValueError")
    assert res.quality.log_exceptions == 1
    assert res.quality.unjoined_log_exceptions == 0


# ------------------------------------------------------ retention profiles
# Retention stops being two booleans buried in a constructor and becomes a
# named posture. That matters more once message text is retained on purpose:
# "we never store it" is the simpler claim, but only "we store exactly this,
# by this policy" survives a product that has to search what people said.

def _message_doc(text="refund my order please", role="user"):
    return {"resourceSpans": [{"scopeSpans": [{"spans": [{
        "traceId": "e" * 32, "spanId": "f" * 16, "name": f"prompt {role}",
        "startTimeUnixNano": "1", "endTimeUnixNano": "2",
        "attributes": [
            {"key": "gen_ai.operation.name", "value": {"stringValue": "prompt"}},
            {"key": "session.id", "value": {"stringValue": "s1"}},
            {"key": "aelio.prompt.role", "value": {"stringValue": role}},
            {"key": "aelio.prompt.text", "value": {"stringValue": text}},
            {"key": "gen_ai.tool.call.result",
             "value": {"stringValue": "SECRET TOOL RESULT"}},
        ]}]}]}]}


def _spooled(srv):
    import glob
    return "".join(open(p).read()
                   for p in glob.glob(os.path.join(srv.out_dir, "*.json")))


def test_profile_names_map_to_the_existing_flags():
    from aelio.intake import profile_flags, profile_name
    assert profile_flags("redacted") == (False, False)
    assert profile_flags("messages") == (False, True)
    assert profile_flags("full") == (True, False)
    # and back, so a server configured the old way still reports a name
    assert profile_name(False, False) == "redacted"
    assert profile_name(False, True) == "messages"
    assert profile_name(True, False) == "full"


def test_an_unknown_profile_is_refused_by_name():
    from aelio.intake import profile_flags
    with pytest.raises(ValueError, match="unknown retention profile"):
        profile_flags("keep-everything-please")


def test_redacted_is_still_the_default(tmp_path):
    """The whole point of naming the profiles is that the default does not move."""
    srv = IntakeServer(str(tmp_path), port=0)
    srv.serve_background()
    try:
        assert srv.retention == "redacted"
        _post(srv.port, data=json.dumps(_message_doc()).encode())
        blob = _spooled(srv)
        assert "refund my order please" not in blob
        assert "SECRET TOOL RESULT" not in blob
    finally:
        srv.shutdown()


def test_the_messages_profile_keeps_message_text_and_nothing_else(tmp_path):
    """The tier semantic search needs: what people said, without the rest."""
    srv = IntakeServer(str(tmp_path), port=0, retention="messages")
    srv.serve_background()
    try:
        assert (srv.keep_content, srv.keep_prompts) == (False, True)
        _post(srv.port, data=json.dumps(_message_doc()).encode())
        blob = _spooled(srv)
        assert "refund my order please" in blob, "the searchable half"
        assert "SECRET TOOL RESULT" not in blob, "everything else still goes"
    finally:
        srv.shutdown()


def test_an_assistant_answer_is_retained_under_the_same_profile(tmp_path):
    """`record_answer` writes the same span shape as `record_prompt`, so it
    lands under one retention switch rather than needing its own."""
    srv = IntakeServer(str(tmp_path), port=0, retention="messages")
    srv.serve_background()
    try:
        _post(srv.port, data=json.dumps(
            _message_doc("Your refund of $40 is on its way.", role="assistant")).encode())
        events = read_folder(srv.out_dir).events
        answer = next(e for e in events if e.kind == "prompt")
        assert answer.activity == "prompt:assistant"
        assert answer.message == "Your refund of $40 is on its way."
    finally:
        srv.shutdown()


def test_healthz_reports_which_posture_is_running(tmp_path):
    srv = IntakeServer(str(tmp_path), port=0, retention="messages")
    srv.serve_background()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/healthz") as r:
            assert json.loads(r.read())["retention"] == "messages"
    finally:
        srv.shutdown()


def test_the_old_booleans_still_mean_what_they_meant(tmp_path):
    """Every existing caller keeps working, and reports a profile name."""
    srv = IntakeServer(str(tmp_path), port=0, keep_prompts=True)
    assert srv.retention == "messages"
    srv2 = IntakeServer(str(tmp_path), port=0, keep_content=True)
    assert srv2.retention == "full"
