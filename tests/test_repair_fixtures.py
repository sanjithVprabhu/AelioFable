"""The OTLP repair fixtures keep exact execution identity through the real HTTP intake."""
import json
import os

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("pyarrow")

from fastapi.testclient import TestClient  # noqa: E402

from aelio.app import create_app  # noqa: E402

HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "testdata", "repairs")


def test_otlp_repair_fixtures_have_distinct_exact_identity(tmp_path):
    manifest = json.load(open(os.path.join(HERE, "manifest.json")))
    app = create_app(str(tmp_path / "ws"), job_workers=1)
    runs = {}
    with TestClient(app) as c:
        for fid, fx in manifest["fixtures"].items():
            body = open(os.path.join(HERE, fx["file"])).read()
            r = c.post("/v1/traces", content=body, headers={"Content-Type": "application/json"})
            assert r.status_code == 200, r.text
            runs[fid] = c.get(f"/api/v1/runs/{fx['run_id']}").json()["data"]
            v = c.get(f"/api/v1/variants/{runs[fid]['exec_variant']}").json()["data"]
            runs[fid]["preview"] = v["preview"]
    for fid, fx in manifest["fixtures"].items():
        run, exp = runs[fid], fx["expected"]
        assert run["identity_status"] == "resolved", (fid, run["identity_reason"])
        other = runs[exp["differs_from"]]
        assert run["exec_variant"] != other["exec_variant"], fid
        if "preview_contains" in exp:
            assert exp["preview_contains"] in run["preview"], (fid, run["preview"])
        if "same_tool_strategy_as" in exp:
            assert run["tool_variant"] == runs[exp["same_tool_strategy_as"]]["tool_variant"]
        if "operations" in exp:
            g = run["graph"]
            tools = [n for n in g["nodes"] if n["kind"] == "tool"]
            consumes = [e for e in g["edges"] if e["type"] == "consumes"]
            assert len(tools) == exp["operations"] and len(consumes) == exp["consumes_edges"]
            assert run["tool_variant"] != other["tool_variant"], fid
