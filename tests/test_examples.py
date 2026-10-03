"""The shipped integration examples, run for real against a live server."""
import importlib.util
import json
import os
import socket
import threading
import time
import urllib.request

import pytest

pytest.importorskip("fastapi")
uvicorn = pytest.importorskip("uvicorn")

from aelio.app import create_app  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "examples",
                                                                     f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    app = create_app(str(tmp_path_factory.mktemp("examples") / "ws"), latency_scale=0.0,
                     job_workers=1)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/healthz")
            break
        except OSError:
            time.sleep(0.1)
    yield base
    srv.should_exit = True
    th.join(10)


def _graph(base, run):
    with urllib.request.urlopen(f"{base}/api/v1/runs/{run}/graph") as r:
        return json.load(r)["data"]["graph"]


def test_otlp_external_agent_batch_and_dependencies(server):
    ex = _load("otlp_external_agent")
    doc = ex.build("ext-t1", "ext-t1-task", "ext-t1-ses")
    req = urllib.request.Request(server + "/v1/traces", data=json.dumps(doc).encode(),
                                 method="POST", headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req).read()
    g = _graph(server, "otlp:ext-t1")
    assert g["completeness"] == "complete", g["reasons"]
    assert [n["kind"] for n in g["nodes"]].count("model") == 2
    types = {(e["type"], e["provenance"]) for e in g["edges"]}
    assert ("dispatches", "declared") in types and ("consumes", "declared") in types


def test_mcp_gate_enforce_and_observe_land_on_their_runs(server):
    ex = _load("mcp_gate_demo")
    enforce = ex.play(server, observe=False)
    observe = ex.play(server, observe=True)
    assert ("issue_refund", "refused by gate") in enforce.outcomes
    assert enforce.outcomes.count(("issue_refund", "executed")) == 1
    verdicts = [n.get("gate_verdict") for n in _graph(server, f"otlp:{enforce.run}")["nodes"]
                if n["kind"] == "gate"]
    assert "block" in verdicts
    assert observe.outcomes.count(("issue_refund", "executed")) == 1
    verdicts = [n.get("gate_verdict") for n in _graph(server, f"otlp:{observe.run}")["nodes"]
                if n["kind"] == "gate"]
    assert "would_block" in verdicts and "block" not in verdicts


def test_runtime_integration_routes_through_execute_or_fallback(tmp_path, monkeypatch, capsys):
    ex = _load("runtime_integration")
    monkeypatch.setattr("sys.argv", ["x", "--workspace", str(tmp_path / "rt")])
    assert ex.main() == 0
    out = capsys.readouterr().out
    assert "route: agent" in out and "status: completed" in out
