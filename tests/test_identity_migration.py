"""Derived identity migration: staged generations, split aliases, resumable rebuild."""
import time

import pytest

from aelio import evgraph
from aelio.services import Services

LEGACY_EXEC, LEGACY_TOOL = "exv2_legacymerged00", "tsv2_legacymerged00"


def _legacy(svc, run_ids=None):
    where = "" if run_ids is None else f" WHERE run_id IN ({','.join('?' * len(run_ids))})"
    with svc.catalog.tx() as c:
        c.execute(f"UPDATE runs SET exec_variant=?, tool_variant=?, identity_status='legacy'"
                  f"{where}", [LEGACY_EXEC, LEGACY_TOOL] + list(run_ids or []))
        c.execute("INSERT OR IGNORE INTO variants(variant_id, kind, fingerprint_version, "
                  "tool_variant, structure, preview, evidence_class, first_seen_ns) VALUES "
                  "(?,?,?,?,?,?,?,?)", (LEGACY_EXEC, "execution", "execution_variant_v2",
                                        LEGACY_TOOL, "{}", "legacy", "complete", 1))


@pytest.fixture()
def svc(tmp_path):
    s = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    s.send_message(None, "recommend headphones under $150")
    s.send_message(None, "refund order 2")
    s.send_message(None, "recommend a laptop under $900")
    yield s
    s.shutdown()


def test_interrupted_rebuild_resumes_and_publishes_split_aliases(svc):
    runs = [r["run_id"] for r in svc.catalog.q("SELECT run_id FROM runs")]
    assert len(runs) >= 3
    _legacy(svc)
    assert svc.assembler.identity_state()["stale_runs"] == len(runs)

    first = svc.assembler.rebuild_identities(stop_after=1)
    assert first["status"] == "building"
    assert svc.catalog.q1("SELECT COUNT(*) n FROM runs WHERE exec_variant=?",
                          (LEGACY_EXEC,))["n"] == len(runs), "staging must not touch runs"

    done = svc.assembler.rebuild_identities()
    assert done["status"] == "published" and done["published"] == len(runs)
    assert done["generation"] == first["generation"]
    left = svc.catalog.q1("SELECT COUNT(*) n FROM runs WHERE exec_variant LIKE 'exv2%'")["n"]
    assert left == 0
    st = svc.assembler.identity_state()
    assert st["stale_runs"] == 0 and st["active"] == done["generation"] and not st["building"]

    split = svc.analytics.variant_split(LEGACY_EXEC)
    assert split["split"] is True and len(split["candidates"]) >= 2
    assert sum(c["runs"] for c in split["candidates"]) == len(runs)
    assert all(c["variant_id"].startswith(f"{evgraph.EXEC_PREFIX}_")
               for c in split["candidates"])
    assert svc.analytics.variant_detail(LEGACY_EXEC, {})["superseded"] is True

    again = svc.assembler.rebuild_identities()
    assert again["status"] == "current"
    assert svc.catalog.q1("SELECT COUNT(*) n FROM variant_aliases")["n"] == 2 * len(runs)


def test_missing_source_evidence_stays_unresolved(svc):
    victim = svc.catalog.q1("SELECT run_id FROM runs LIMIT 1")["run_id"]
    _legacy(svc, [victim])
    with svc.catalog.tx() as c:
        c.execute("DELETE FROM event_index WHERE run_id=?", (victim,))
    svc.assembler.rebuild_identities()
    row = svc.catalog.q1("SELECT * FROM runs WHERE run_id=?", (victim,))
    assert row["identity_status"] == "unresolved"
    assert "missing" in row["identity_reason"]
    assert row["exec_variant"].startswith(f"{evgraph.EXEC_PREFIX}u_")


def test_startup_schedules_rebuild_job(tmp_path):
    root = str(tmp_path / "ws")
    s = Services(root, demo=True, latency_scale=0, job_workers=1)
    s.send_message(None, "recommend headphones under $150")
    _legacy(s)
    s.shutdown()
    s = Services(root, demo=True, latency_scale=0, job_workers=1)
    try:
        assert s.identity_job
        deadline = time.time() + 30
        while s.jobs.get(s.identity_job)["status"] in ("pending", "running"):
            assert time.time() < deadline
            time.sleep(0.05)
        assert s.jobs.get(s.identity_job)["status"] == "succeeded"
        assert s.assembler.identity_state()["stale_runs"] == 0
    finally:
        s.shutdown()


def _legacy_workspace(tmp_path) -> str:
    root = str(tmp_path / "ws")
    s = Services(root, demo=True, latency_scale=0, job_workers=1)
    s.send_message(None, "recommend headphones under $150")
    s.send_message(None, "refund order 2")
    _legacy(s)
    s.shutdown()
    return root


def _stale_runs(root) -> int:
    import sqlite3
    with sqlite3.connect(f"file:{root}/catalog.sqlite?mode=ro", uri=True) as c:
        return c.execute("SELECT COUNT(*) FROM runs WHERE identity_status='legacy' "
                         "OR exec_variant NOT LIKE 'exv3%'").fetchone()[0]


def test_migrate_publishes_identities_before_it_exits(tmp_path, monkeypatch):
    from aelio import migrate
    root = _legacy_workspace(tmp_path)
    assert _stale_runs(root) >= 2
    slow = Services._job_identity_rebuild

    def late_start(self, ctx):
        time.sleep(0.5)
        return slow(self, ctx)

    monkeypatch.setattr(Services, "_job_identity_rebuild", late_start)
    rep = migrate.run(root, [])
    assert rep["identities"]["stale_runs"] == 0 and rep["identities"]["generation"]
    assert _stale_runs(root) == 0


def test_startup_retries_a_rebuild_whose_job_already_ended(tmp_path, monkeypatch):
    root = _legacy_workspace(tmp_path)

    def broken(self, ctx):
        raise RuntimeError("disk went away")

    with monkeypatch.context() as m:
        m.setattr(Services, "_job_identity_rebuild", broken)
        s = Services(root, demo=True, latency_scale=0, job_workers=1)
        deadline = time.time() + 30
        while s.jobs.get(s.identity_job)["status"] in ("pending", "running"):
            assert time.time() < deadline
            time.sleep(0.05)
        first = s.jobs.get(s.identity_job)
        s.shutdown()
    assert first["status"] == "failed"
    s = Services(root, demo=True, latency_scale=0, job_workers=1)
    try:
        assert s.identity_job != first["job_id"]
        deadline = time.time() + 30
        while s.jobs.get(s.identity_job)["status"] in ("pending", "running"):
            assert time.time() < deadline
            time.sleep(0.05)
        assert s.jobs.get(s.identity_job)["status"] == "succeeded"
        assert s.assembler.identity_state()["stale_runs"] == 0
    finally:
        s.shutdown()


def test_unresolved_runs_are_excluded_from_rankings(svc):
    victim = svc.catalog.q1("SELECT run_id, task_id FROM runs r WHERE EXISTS (SELECT 1 FROM "
                            "family_assignments fa WHERE fa.task_id=r.task_id AND "
                            "fa.family_id='product_recommendation')")
    with svc.catalog.tx() as c:
        c.execute("UPDATE runs SET identity_status='unresolved', identity_reason='test', "
                  "exec_variant='exv3u_x' WHERE run_id=?", (victim["run_id"],))
    rows, meta = svc.analytics.variant_table("product_recommendation",
                                             {"completeness": None})
    assert all(v["variant_id"] != "exv3u_x" for v in rows)
    assert meta["cohort"]["excluded_unresolved_identity"] >= 1
