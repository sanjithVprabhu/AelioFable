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
    assert _post(server.port, path="/v1/metrics")[0] == 404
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
