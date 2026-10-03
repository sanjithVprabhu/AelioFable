"""Workspace migration and legacy import: dry run, idempotency, backup and restore."""
import json
import os
import sqlite3

import pytest

pytest.importorskip("pyarrow")

from aelio import migrate  # noqa: E402
from aelio.events import flatten  # noqa: E402
from aelio.services import Services  # noqa: E402
from aelio.store import write_parquet  # noqa: E402
from aelio.synth import generate, to_otlp_docs  # noqa: E402


@pytest.fixture
def legacy(tmp_path):
    cases, _ = generate(12, seed=7)
    events, _ = flatten(to_otlp_docs(cases))
    path = tmp_path / "legacy" / "events.parquet"
    path.parent.mkdir()
    write_parquet(events, str(path))
    spheres = tmp_path / "legacy" / "store.spheres.json"
    spheres.write_text(json.dumps({"spheres": [{"sphere_id": "s1", "label": "refunds",
                                                "members": ["a", "b"]}]}))
    ledger = tmp_path / "legacy" / "actions.jsonl"
    ledger.write_text(json.dumps({"id": "a1", "action_type": "pin", "target": "refund",
                                  "actor": "ops"}) + "\n")
    return {"parquet": str(path), "spheres": str(spheres), "ledger": str(ledger)}


def _ws(tmp_path):
    root = str(tmp_path / "ws")
    Services(root, job_workers=1).shutdown()
    return root


def _count(root, sql):
    con = sqlite3.connect(os.path.join(root, "catalog.sqlite"))
    try:
        return con.execute(sql).fetchone()[0]
    finally:
        con.close()


def test_classify_rejects_unknown_inputs(tmp_path):
    (tmp_path / "x.csv").write_text("a,b")
    with pytest.raises(ValueError):
        migrate.classify(str(tmp_path / "x.csv"))


def test_classify_reports_missing_paths_and_points_single_files_at_import(tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        migrate.classify(str(tmp_path / "nope"))
    (tmp_path / "trace.json").write_text("{}")
    with pytest.raises(ValueError, match="Import"):
        migrate.classify(str(tmp_path / "trace.json"))


def test_dry_run_describes_and_changes_nothing(tmp_path, legacy):
    root = _ws(tmp_path)
    before = os.path.getmtime(legacy["parquet"])
    rep = migrate.run(root, [legacy["parquet"]], dry_run=True)
    item = rep["imports"][0]
    assert rep["dry_run"] and item["kind"] == "parquet" and item["runs"] > 0
    assert "aelio.task_id" in item["missing"]
    assert _count(root, "SELECT COUNT(*) FROM imports") == 0
    assert not os.listdir(os.path.join(root, "backups"))
    assert os.path.getmtime(legacy["parquet"]) == before


def test_import_is_idempotent_backed_up_and_restorable(tmp_path, legacy):
    root = _ws(tmp_path)
    srcs = [legacy["parquet"], legacy["spheres"], legacy["ledger"]]
    rep = migrate.run(root, srcs)
    assert rep["backup"] and os.path.exists(os.path.join(rep["backup"], "catalog.sqlite"))
    res = {r["kind"]: r for r in rep["results"]}
    assert not res["parquet"]["duplicate"] and res["parquet"]["report"]["runs"] > 0
    assert res["parquet"]["report"]["retention"] == "redacted"
    assert res["spheres"]["report"]["spheres"] == 1
    assert _count(root, "SELECT COUNT(*) FROM families WHERE family_id='refunds'") == 0
    assert res["ledger"]["report"]["entries"] == 1
    runs = _count(root, "SELECT COUNT(*) FROM runs WHERE run_id LIKE 'legacy%'")
    assert runs == res["parquet"]["report"]["runs"]
    assert _count(root, "SELECT COUNT(*) FROM run_legacy_alias") == runs

    again = migrate.run(root, srcs)
    assert all(r["duplicate"] for r in again["results"])
    assert _count(root, "SELECT COUNT(*) FROM runs WHERE run_id LIKE 'legacy%'") == runs

    out = migrate.restore(root, rep["backup"])
    assert out["schema_version"] >= 3
    assert _count(root, "SELECT COUNT(*) FROM runs WHERE run_id LIKE 'legacy%'") == 0
    assert _count(root, "SELECT COUNT(*) FROM imports") == 0


def test_restoring_a_pre_migration_backup_keeps_its_schema(tmp_path, monkeypatch):
    from aelio import catalog as catmod
    root = str(tmp_path / "ws")
    monkeypatch.setattr(catmod, "MIGRATIONS", [m for m in catmod.MIGRATIONS if m[0] <= 3])
    catmod.Workspace.open(root).close()
    monkeypatch.undo()
    rep = migrate.run(root, [])
    assert rep["schema_version"] == 3 and rep["schema_version_after"] == catmod.CATALOG_SCHEMA_VERSION
    out = migrate.restore(root, rep["backup"])
    assert out["schema_version"] == 3 and "migrates it" in out["note"]
    con = sqlite3.connect(os.path.join(root, "catalog.sqlite"))
    assert con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "3"
    con.close()


def test_opening_an_older_workspace_backs_it_up_before_upgrading(tmp_path, monkeypatch):
    from aelio import catalog as catmod
    root = str(tmp_path / "ws")
    monkeypatch.setattr(catmod, "MIGRATIONS", [m for m in catmod.MIGRATIONS if m[0] <= 3])
    catmod.Workspace.open(root).close()
    monkeypatch.undo()
    svc = Services(root, demo=False, create=False, job_workers=1)
    try:
        assert svc.catalog.version() == catmod.CATALOG_SCHEMA_VERSION
        bdir = svc.ws.upgrade_backup
    finally:
        svc.shutdown()
    assert bdir and os.listdir(os.path.join(root, "backups")) == [os.path.basename(bdir)]
    with open(os.path.join(bdir, "manifest.json")) as fh:
        assert json.load(fh)["schema_version"] == 3
    con = sqlite3.connect(os.path.join(bdir, "catalog.sqlite"))
    assert con.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "3"
    con.close()
    assert migrate._catalog_schema(os.path.join(bdir, "catalog.sqlite")) == 3

    catmod.Workspace.open(root, create=False).close()
    assert len(os.listdir(os.path.join(root, "backups"))) == 1
    rep = migrate.run(root, [])
    assert rep["backup"] != bdir and len(os.listdir(os.path.join(root, "backups"))) == 2


def test_restore_refuses_a_newer_or_corrupt_backup(tmp_path):
    from aelio.catalog import CATALOG_SCHEMA_VERSION
    root = _ws(tmp_path)
    bdir = migrate.backup(root)
    con = sqlite3.connect(os.path.join(bdir, "catalog.sqlite"))
    with con:
        con.execute("UPDATE meta SET value=? WHERE key='schema_version'",
                    (str(CATALOG_SCHEMA_VERSION + 1),))
    con.close()
    with pytest.raises(ValueError, match="newer than this aelio"):
        migrate.restore(root, bdir)
    with open(os.path.join(bdir, "catalog.sqlite"), "wb") as f:
        f.write(b"not a database" * 100)
    with pytest.raises(ValueError, match="not a readable catalog"):
        migrate.restore(root, bdir)


def test_restore_refuses_a_non_workspace(tmp_path):
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "catalog.sqlite").write_bytes(b"")
    with pytest.raises(PermissionError):
        migrate.restore(str(tmp_path / "plain"), str(tmp_path / "b"))


def test_newer_catalog_schema_is_refused_with_a_diagnostic(tmp_path):
    import sqlite3

    from aelio.catalog import CATALOG_SCHEMA_VERSION, CatalogError, Workspace
    ws = Workspace.open(str(tmp_path / "ws"))
    ws.catalog.close()
    db = sqlite3.connect(str(tmp_path / "ws" / "catalog.sqlite"))
    with db:
        db.execute("UPDATE meta SET value=? WHERE key='schema_version'",
                   (str(CATALOG_SCHEMA_VERSION + 1),))
    db.close()
    with pytest.raises(CatalogError, match="Upgrade aelio"):
        Workspace.open(str(tmp_path / "ws"), create=False)
    for dry in (True, False):
        with pytest.raises(ValueError, match="newer than this aelio"):
            migrate.run(str(tmp_path / "ws"), [], dry_run=dry)
    assert not os.listdir(tmp_path / "ws" / "backups")
