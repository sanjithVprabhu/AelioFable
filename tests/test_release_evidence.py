"""Release evidence aggregation refuses incomplete, skipped or stale evidence."""
import importlib.util
import json
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "release_evidence", os.path.join(ROOT, "scripts", "release_evidence.py"))
rel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rel)

JUNIT = """<?xml version="1.0" encoding="utf-8"?><testsuites><testsuite name="pytest">
<testcase classname="tests.test_a" name="test_ok" time="0.1"/>
<testcase classname="tests.test_a" name="test_param[x]" time="0.1"/>
<testcase classname="tests.test_a" name="test_param[y]" time="0.1"/>
<testcase classname="tests.test_a" name="test_skip" time="0.0"><skipped message="no browser"/></testcase>
<testcase classname="tests.test_a" name="test_bad" time="0.1"><failure message="boom"/></testcase>
<testcase classname="tests.browser.test_b" name="test_ui" time="0.1"/>
</testsuite></testsuites>"""


@pytest.fixture
def world(tmp_path, monkeypatch):
    ids = {"R1.01": "repair-checklist", "R1.02": "repair-checklist", "M6.10": "x",
           "U01": "walkthrough"}
    monkeypatch.setattr(rel, "required_ids", lambda root=None: dict(ids))
    monkeypatch.setattr(rel, "source_manifest", lambda root=None: {
        "digest": "current", "files": 3, "git_head": "abc", "hashes": {}})
    ev = tmp_path / "evidence"
    ev.mkdir()
    (ev / "junit.xml").write_text(JUNIT)
    (ev / "suite.json").write_text(json.dumps({
        "source_digest": "current", "exit_code": 1, "junit": "junit.xml",
        "counts": {"passed": 4, "failed": 1, "skipped": 1}}))
    (ev / "migration.json").write_text(json.dumps({
        "source_digest": "current", "status": "pass", "output": {"evidence": str(ev)},
        "steps": [{"id": "restore", "ok": True, "detail": "same checksum"}]}))
    rows = {"R1.01": {"tests": ["tests/test_a.py::test_ok", "tests/test_a.py::test_param"]},
            "R1.02": {"tests": ["tests/browser/test_b.py::test_ui"],
                      "artifacts": ["migration:restore"]},
            "U01": {"artifacts": ["migration"]}}
    return ev, ids, rows, tmp_path


def _check(ev, rows, tmp_path):
    mp = tmp_path / "map.json"
    mp.write_text(json.dumps({"ids": rows}))
    return rel.check(str(ev), str(mp))


def test_complete_current_evidence_passes(world):
    ev, _, rows, tmp = world
    rep = _check(ev, rows, tmp)
    assert rep["status"] == "pass", rep["blocking"]
    assert rep["ids"]["M6.10"]["status"] == "optional_unverified"
    assert rep["ids"]["R1.01"]["evidence"][1]["detail"] == "2 case(s) passed"


def test_recorded_coverage_gap_makes_passing_evidence_partial(world):
    ev, _, rows, tmp = world
    rows["R1.01"]["gaps"] = ["clause X has no direct test"]
    rep = _check(ev, rows, tmp)
    assert rep["ids"]["R1.01"]["status"] == "partial"
    assert rep["ids"]["R1.01"]["gaps"] == ["clause X has no direct test"]
    assert rep["status"] == "incomplete" and rep["blocking"] == ["R1.01"]
    assert "NOT COVERED: clause X" in rel.to_markdown(rep)
    rows["R1.01"]["gaps"] = []
    assert _check(ev, rows, tmp)["ids"]["R1.01"]["status"] == "passed"


def test_missing_required_row_is_rejected(world):
    ev, _, rows, tmp = world
    del rows["U01"]
    rep = _check(ev, rows, tmp)
    assert rep["status"] == "incomplete"
    assert rep["ids"]["U01"]["status"] == "missing" and rep["blocking"] == ["U01"]


def test_skipped_failed_or_absent_tests_are_not_passes(world):
    ev, _, rows, tmp = world
    for ref, want in (("tests/test_a.py::test_skip", "skipped"),
                      ("tests/test_a.py::test_bad", "failed"),
                      ("tests/test_a.py::test_never_ran", "missing")):
        rows["R1.01"] = {"tests": ["tests/test_a.py::test_ok", ref]}
        rep = _check(ev, rows, tmp)
        assert rep["status"] == "incomplete"
        assert rep["ids"]["R1.01"]["status"] == "failed"
        assert rep["ids"]["R1.01"]["evidence"][1]["status"] == want


def test_stale_source_manifest_is_rejected(world):
    ev, _, rows, tmp = world
    doc = json.loads((ev / "migration.json").read_text())
    doc["source_digest"] = "older"
    (ev / "migration.json").write_text(json.dumps(doc))
    rep = _check(ev, rows, tmp)
    assert rep["status"] == "incomplete"
    assert rep["ids"]["U01"]["status"] == "stale"
    assert any("migration.json" in p for p in rep["input_problems"])
    suite = json.loads((ev / "suite.json").read_text())
    suite["source_digest"] = "older"
    (ev / "suite.json").write_text(json.dumps(suite))
    rep = _check(ev, rows, tmp)
    assert rep["ids"]["R1.01"]["status"] == "stale"


def test_suite_artifact_requires_clean_lint(world):
    ev, _, rows, tmp = world
    suite = json.loads((ev / "suite.json").read_text())
    suite.update(exit_code=0, counts={"passed": 4, "failed": 0, "skipped": 0},
                 lint={"exit_code": 1, "output": "F401 unused import"},
                 environment={"user_site_enabled": False})
    (ev / "suite.json").write_text(json.dumps(suite))
    rows["U01"] = {"artifacts": ["suite"]}
    rep = _check(ev, rows, tmp)
    assert rep["ids"]["U01"]["status"] == "failed"
    suite["lint"]["exit_code"] = 0
    (ev / "suite.json").write_text(json.dumps(suite))
    assert _check(ev, rows, tmp)["ids"]["U01"]["status"] == "passed"


@pytest.mark.parametrize("change", [
    {"counts": {"passed": 4, "failed": 0, "skipped": 1}},       # an importorskip omission
    {"counts": {"passed": 0, "failed": 0, "skipped": 0}},       # nothing collected
    {"environment": {"user_site_enabled": True}},               # not the clean environment
    {"environment": {}},
])
def test_suite_artifact_rejects_skips_and_unclean_environments(world, change):
    ev, _, rows, tmp = world
    suite = json.loads((ev / "suite.json").read_text())
    suite.update(exit_code=0, counts={"passed": 4, "failed": 0, "skipped": 0},
                 lint={"exit_code": 0}, environment={"user_site_enabled": False}, warnings=2)
    suite.update(change)
    (ev / "suite.json").write_text(json.dumps(suite))
    rows["U01"] = {"artifacts": ["suite"]}
    res = _check(ev, rows, tmp)["ids"]["U01"]
    assert res["status"] == "failed", res


def test_artifact_written_for_another_destination_is_rejected(world):
    ev, _, rows, tmp = world
    doc = json.loads((ev / "migration.json").read_text())
    doc["output"]["evidence"] = "/elsewhere/out/acceptance"
    (ev / "migration.json").write_text(json.dumps(doc))
    res = _check(ev, rows, tmp)["ids"]["U01"]
    assert res["status"] == "failed" and "destination" in res["evidence"][0]["detail"]
    del doc["output"]
    (ev / "migration.json").write_text(json.dumps(doc))
    assert _check(ev, rows, tmp)["ids"]["U01"]["status"] == "failed"


def test_suite_capture_records_counts_warnings_and_environment(tmp_path, monkeypatch):
    t = tmp_path / "t"
    t.mkdir()
    (t / "test_x.py").write_text("import warnings\n\ndef test_w():\n"
                                 "    warnings.warn('careful')\n")
    monkeypatch.setattr(rel, "LINT_PATHS", (str(t),))
    ev = tmp_path / "ev"
    import sys
    rc = rel.run_suite(str(ev), sys.executable, [str(t), "-p", "no:cacheprovider"])
    doc = json.loads((ev / "suite.json").read_text())
    assert rc == 0 and doc["counts"] == {"passed": 1, "failed": 0, "skipped": 0}
    assert doc["warnings"] == 1 and "careful" in doc["warnings_summary"]
    assert doc["environment"]["executable"] and "user_site_enabled" in doc["environment"]


def test_real_map_covers_every_required_id_with_real_tests():
    """R9.09: the shipped map closes every mandatory ID with resolvable, direct evidence."""
    import ast
    import re
    emap = json.load(open(rel.DEFAULT_MAP))["ids"]
    req = rel.required_ids()
    missing = [i for i in req if i not in rel.OPTIONAL_IDS and not (
        emap.get(i, {}).get("tests") or emap.get(i, {}).get("artifacts"))]
    assert not missing, missing
    assert not [i for i, r in emap.items() if "indirect" in (r.get("note") or "").lower()]
    defs: dict[str, set] = {}
    for i, row in emap.items():
        for ref in row.get("tests", []):
            path, *_, name = ref.split("::")
            full = os.path.join(ROOT, path)
            assert os.path.isfile(full), (i, ref)
            if full not in defs:
                tree = ast.parse(open(full).read())
                defs[full] = {n.name for n in ast.walk(tree)
                              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            assert name in defs[full], (i, ref)
        for ref in row.get("artifacts", []):
            kind, _, key = ref.partition(":")
            assert kind in rel.ARTIFACTS or kind == "doc", (i, ref)
            if kind == "doc":
                assert os.path.isfile(os.path.join(ROOT, key)), (i, ref)
            if kind == "walkthrough" and key:
                src = open(os.path.join(ROOT, "tests/browser/walkthrough.py")).read()
                assert re.search(rf'W\.step\("{re.escape(key)}"', src), (i, ref)
            if kind == "migration" and key:
                src = open(os.path.join(ROOT, "scripts/migration_drill.py")).read()
                assert f'"{key}"' in src, (i, ref)
            if kind == "verify" and key:
                src = open(os.path.join(ROOT, "aelio/verify.py")).read()
                assert f'"{key}"' in src, (i, ref)


def test_repair_report_carries_the_required_sections():
    """R9.10: manifest, commands, console URL, evidence links, walkthrough, optional item."""
    text = open(os.path.join(ROOT, "docs", "REPAIR-REPORT.md")).read()
    assert re.search(r"[0-9a-f]{64}", text), "source digest"
    for needle in ("pip install", "aelio serve", "release_evidence.py check",
                   "http://127.0.0.1:", "walkthrough", "M6.10", "optional"):
        assert needle in text, needle
    assert "out/repair-acceptance/" in text, "evidence links"


def test_verify_reset_keeps_evidence_and_refuses_user_workspaces(tmp_path):
    """R9.13: the disposable verifier never deletes evidence or a non-acceptance workspace."""
    from aelio import verify
    from aelio.catalog import MARKER
    root = tmp_path / "acc"
    verify.prepare(str(root))
    (root / MARKER).write_text(json.dumps({"aelio_workspace": 1, "kind": "acceptance"}))
    for d in verify.EVIDENCE_DIRS:
        (root / d).mkdir()
        (root / d / "keep.txt").write_text("x")
    (root / f"report{verify.EVIDENCE_EXT[0]}").write_text("{}")
    (root / "catalog.sqlite").write_text("scratch")
    verify.prepare(str(root))
    assert not (root / "catalog.sqlite").exists()
    assert all((root / d / "keep.txt").exists() for d in verify.EVIDENCE_DIRS)
    assert (root / f"report{verify.EVIDENCE_EXT[0]}").exists()
    user = tmp_path / "user"
    user.mkdir()
    (user / MARKER).write_text(json.dumps({"kind": "workspace"}))
    (user / "catalog.sqlite").write_text("precious")
    with pytest.raises(PermissionError):
        verify.prepare(str(user))
    assert (user / "catalog.sqlite").read_text() == "precious"


def test_missing_artifact_or_failed_step_blocks(world):
    ev, _, rows, tmp = world
    rows["U01"] = {"artifacts": ["wheel"]}
    rep = _check(ev, rows, tmp)
    assert rep["ids"]["U01"]["status"] == "failed"
    assert rep["ids"]["U01"]["evidence"][0]["detail"] == "wheel.json not recorded"
    doc = json.loads((ev / "migration.json").read_text())
    doc["steps"][0]["ok"] = False
    (ev / "migration.json").write_text(json.dumps(doc))
    rep = _check(ev, {**rows, "U01": {"artifacts": ["migration"]}}, tmp)
    assert rep["ids"]["R1.02"]["status"] == "failed"


def test_required_ids_come_from_the_checklists_not_checkboxes():
    ids = rel.required_ids()
    assert sum(i.startswith("M") for i in ids) == 117 and "M6.10" in ids
    assert sum(i.startswith("R") and "." in i for i in ids) == 103
    assert {f"F{i:02d}" for i in range(1, 12)} <= set(ids)
    assert {f"U{i:02d}" for i in range(1, 21)} <= set(ids)
    assert {f"RU{i:02d}" for i in range(1, 12)} <= set(ids)


def test_source_manifest_excludes_docs_secrets_and_runtime_data():
    man = rel.source_manifest()
    assert man["files"] > 100 and len(man["digest"]) == 64
    paths = list(man["hashes"])
    assert not [p for p in paths if p.startswith(("docs/", "out/")) or
                os.path.basename(p).startswith(".env") or p.endswith(".sqlite")]
    assert "aelio/verify.py" in paths and "constraints-acceptance.txt" in paths
