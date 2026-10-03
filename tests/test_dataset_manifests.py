"""Development and holdout manifests are versioned, disjoint by template, and run in isolated worlds."""
import hashlib
import json
import time

import pytest

from aelio import scenarios
from aelio.demo.world import World
from aelio.services import Services

EXPECTED_KEYS = {"eligible_at_first_entry", "fallback", "final_outcome", "runs"}


def test_manifests_are_versioned_and_templates_are_disjoint():
    dev, hold = scenarios.load("development"), scenarios.load("holdout")
    for m, split in ((dev, "development"), (hold, "holdout")):
        assert m["split"] == split and isinstance(m["version"], int) and m["content_hash"]
        assert m == scenarios.build(split)
        used = {s["template"] for s in m["scenarios"]}
        assert used <= set(m["templates"])
        for s in m["scenarios"]:
            assert s["split"] == split
            assert EXPECTED_KEYS <= set(s["expected"]), s["scenario_id"]
            assert s["expected"]["final_outcome"] in ("pass", "fail", "waiting")
            assert s["type"] and s["turns"]
    assert not set(dev["templates"]) & set(hold["templates"])
    assert not {s["scenario_id"] for s in dev["scenarios"]} & \
        {s["scenario_id"] for s in hold["scenarios"]}
    for f in ("dev", "holdout"):
        with open(f"testdata/recommendations/{f}.json") as fh:
            assert json.load(fh) == scenarios.load("development" if f == "dev" else "holdout")


@pytest.fixture()
def svc(tmp_path):
    s = Services(str(tmp_path / "ws"), demo=True, latency_scale=0, job_workers=1)
    yield s
    s.shutdown()


def _state(world):
    c = world.conn()
    rows = []
    for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        rows.append((t, sorted(repr(tuple(r)) for r in c.execute(f"SELECT * FROM {t}"))))
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def test_each_case_runs_in_its_own_identical_world_copy(svc, monkeypatch):
    seen = []
    orig = World.copy_of.__func__

    def record(cls, src, dest):
        w = orig(cls, src, dest)
        seen.append((dest, _state(w)))
        return w

    monkeypatch.setattr(World, "copy_of", classmethod(record))
    svc.validate_workflow("recommend_from_catalog", 1)
    eid = svc.create_experiment({"split": "development"})["experiment"]["experiment_id"]
    t0 = time.time()
    while svc.experiment(eid)["status"] in ("pending", "running") and time.time() - t0 < 300:
        time.sleep(0.1)
    assert svc.experiment(eid)["status"] == "completed"
    cases = len(scenarios.load("development")["scenarios"]) * 2
    assert len(seen) == cases
    assert len({d for d, _ in seen}) == cases
    assert len({h for _, h in seen}) == 1
    arms = svc.catalog.q("SELECT arm, COUNT(*) n FROM experiment_cases WHERE experiment_id=? "
                         "GROUP BY arm", (eid,))
    assert {r["arm"]: r["n"] for r in arms} == {"baseline": cases // 2,
                                               "candidate": cases // 2}
