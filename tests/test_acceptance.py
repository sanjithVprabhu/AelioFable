"""`aelio verify`: the deterministic acceptance journey must pass end to end.

This is the same journey the CLI runs; a failing mandatory check fails here.
"""
import json
import os

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("pyarrow")

from aelio import verify  # noqa: E402
from aelio.services import Services  # noqa: E402


def test_acceptance_journey_passes(tmp_path):
    root = str(tmp_path / "acceptance")
    report = str(tmp_path / "acceptance" / "report.json")
    rep = verify.run(root, report)
    failed = [(c["id"], c.get("error")) for c in rep["checks"] if c["status"] != "pass"
              and c["level"] == verify.MANDATORY]
    assert not failed, failed
    assert rep["status"] == "pass" and not rep["missing"] and rep["restart_included"]
    assert {c["id"] for c in rep["checks"]} >= set(verify.REQUIRED)
    assert rep["scope"] == verify.SCOPE and "not release acceptance" in rep["scope"]
    with open(report) as f:
        saved = json.load(f)
    assert saved["status"] == "pass"
    assert os.path.exists(os.path.join(root, "report.md"))

    # Deleting any one required check from this passing report makes it incomplete.
    for cid in verify.REQUIRED:
        v = verify.evaluate([c for c in saved["checks"] if c["id"] != cid])
        assert v["status"] == "incomplete" and v["missing"] == [cid], (cid, v)
    renamed = [dict(c, id="V99") if c["id"] == "V30" else c for c in saved["checks"]]
    v = verify.evaluate(renamed)
    assert v["status"] == "incomplete" and v["unknown"] == ["V99"], v


def test_faulty_behaviour_and_omitted_restart_fail_verification(tmp_path, monkeypatch):
    from aelio.control import Decision, PolicyGate
    monkeypatch.setattr(PolicyGate, "decide",
                        lambda self, *a, **k: Decision("allow", True, "injected fault"))
    rep = verify.run(str(tmp_path / "acc"), str(tmp_path / "acc" / "report.json"),
                     include_restart=False)
    bad = {c["id"] for c in rep["checks"] if c["status"] != "pass"}
    assert "V19" in bad, bad
    assert rep["status"] == "fail" and rep["missing"] == [verify.RESTART]
    assert not rep["restart_included"]


def test_cli_without_restart_exits_nonzero(tmp_path, monkeypatch, capsys):
    from aelio import cli_app
    calls = {}

    def fake_run(root, report, include_restart=True):
        calls["restart"] = include_restart
        checks = [{"id": i, "title": i, "status": "pass", "level": verify.MANDATORY}
                  for i in verify.REQUIRED if i != verify.RESTART]
        v = verify.evaluate(checks)
        return {"checks": checks, "status": v["status"], "missing": v["missing"],
                "scope": verify.SCOPE, "summary": {"passed": len(checks), "checks": len(checks),
                                                   "failed_mandatory": 0}}
    monkeypatch.setattr(verify, "run", fake_run)
    args = type("A", (), {"workspace": str(tmp_path), "report": None, "no_restart": True})
    assert cli_app._cmd_verify(args) == 1
    assert calls["restart"] is False
    out = capsys.readouterr().out
    assert "INCOMPLETE" in out and verify.RESTART in out


def test_verify_refuses_to_reset_a_standard_workspace(tmp_path):
    root = str(tmp_path / "mine")
    Services(root, job_workers=1).shutdown()
    with pytest.raises(PermissionError):
        verify.prepare(root)
    assert os.path.exists(os.path.join(root, "catalog.sqlite"))


def test_verify_refuses_a_directory_with_user_files(tmp_path):
    (tmp_path / "data.parquet").write_bytes(b"PAR1")
    with pytest.raises(PermissionError):
        verify.prepare(str(tmp_path))
    assert (tmp_path / "data.parquet").exists()
