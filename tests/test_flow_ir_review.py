"""The local review must bind both sides of a committed corpus."""
import json
import sqlite3
from copy import deepcopy
from types import SimpleNamespace

from aelio.catalog import Catalog
from aelio.control import PolicyGate, RunContext
from aelio.flow_ir_review import (inspect_readonly_review, record_readonly_review,
                                  review_readonly_from_runs)
from aelio.otlp import Tracer
from aelio.tools import Registry, ToolSpec


SCHEMA = {"type": "object", "properties": {"item": {"type": "string"}},
          "required": ["item"], "additionalProperties": False}
RESULT = {"type": "object", "properties": {"item": {"type": "string"},
          "ready": {"type": "boolean"}}, "required": ["item", "ready"],
          "additionalProperties": False}
RULES = b"constraints:\n  - {id: R1, type: prohibition, after: read_item, never: write_item}\n"


class EvidenceCatalog:
    def __init__(self, runs, storage):
        self.runs = runs
        self.storage = storage

    def q(self, sql, params):
        assert "FROM runs WHERE run_id IN" in sql
        return [self.runs[rid] for rid in params if rid in self.runs]

    def revision(self):
        return 1

    def tx(self):
        return self.storage.tx()

    def q1(self, sql, params):
        return self.storage.q1(sql, params)


class EvidenceIngestor:
    def __init__(self, events):
        self.events = events

    def events_for_runs(self, run_ids):
        return {rid: self.events.get(rid, []) for rid in run_ids}


def _setup(tmp_path):
    calls = []
    registry = Registry("review-registry@1")

    def read(_, args):
        calls.append(args["item"])
        return {"item": args["item"], "ready": True}

    registry.add(ToolSpec("read_item", read, SCHEMA, RESULT, max_retries=0))
    runs, events = {}, {}
    for index in (1, 2, 3):
        rid = f"run-{index}"
        inputs = {"item": f"item-{index}"}
        final = {"business_outcome": "resolved"}
        common = {"schema_version": 9, "run_id": rid,
                  "trace_id": f"trace-{index}", "identity_source": "explicit",
                  "status": "ok"}
        runs[rid] = {"run_id": rid, "status": "completed", "completeness": "complete",
                     "identity_source": "explicit", "entry_facts": json.dumps(inputs),
                     "result": json.dumps(final)}
        events[rid] = [
            {**common, "event_id": f"root-{index}", "kind": "run",
             "objective": "Read item", "run_status": "completed",
             "facts": json.dumps(inputs), "result": json.dumps(final)},
            {**common, "event_id": f"tool-{index}", "kind": "tool",
             "name": "read_item", "ts_start_ns": index,
             "arguments": json.dumps(inputs),
             "result": json.dumps({"item": inputs["item"], "ready": True})},
        ]
    catalog = Catalog(str(tmp_path / "fixture.sqlite"))
    svc = SimpleNamespace(catalog=EvidenceCatalog(runs, catalog),
                          ingestor=EvidenceIngestor(events))
    tracer = Tracer(lambda _: None, "review-test")
    gate = PolicyGate(catalog, registry.version)

    def context(case):
        ctx = RunContext(catalog, tracer, None, registry, gate, "a" * 32,
                         None, "task-review", "review-" + case.request_id,
                         latency_scale=0)
        ctx.root = tracer.start("review", ctx.trace_id)
        return ctx

    def review(train=None, held_out=None, persist=False):
        fn = record_readonly_review if persist else review_readonly_from_runs
        return fn(
            svc, ["run-1", "run-2"] if train is None else train,
            ["run-3"] if held_out is None else held_out, registry,
            RULES, context, outcome_of=lambda value: "resolved" if value["ready"]
            else "unresolved", outcome_version="ready-outcome@1",
            flow_id="read_item_flow", version=1, ask="Read item",
            owner="review-test", input_schema=SCHEMA)

    return svc, registry, catalog, calls, review


def test_review_compiles_and_replays_disjoint_committed_runs(tmp_path):
    _, _, catalog, calls, review = _setup(tmp_path)
    try:
        result = review()
        assert result["review_passed"] and result["training_evidence_stable"], result
        assert result["content_split_checked"]
        assert result["candidate"]["candidate_ready"]
        assert result["candidate"]["flow"]["source_trace_ids"] == ["trace-1", "trace-2"]
        assert result["replay"]["held_out"] == result["replay"]["executed"] == 1
        assert result["replay"]["outcome_agreement"] == 1
        assert result["promotion_ready"] is False
        assert result["remaining_gates"]
        assert calls == ["item-3"]
    finally:
        catalog.close()


def test_overlap_and_missing_outcome_stop_before_fixture_dispatch(tmp_path):
    svc, _, catalog, calls, review = _setup(tmp_path)
    try:
        overlap = review(held_out=["run-1"])
        assert not overlap["review_passed"] and overlap["candidate"] is None
        assert calls == []
        svc.catalog.runs["run-3"]["result"] = json.dumps({})
        svc.ingestor.events["run-3"][0]["result"] = json.dumps({})
        unknown = review()
        assert not unknown["review_passed"] and unknown["replay"] is None
        assert not unknown["content_split_checked"]
        assert "explicit known business outcome" in str(unknown["blockers"])
        assert calls == []
    finally:
        catalog.close()


def test_copied_held_out_content_cannot_count_as_independent_replay(tmp_path):
    svc, _, catalog, calls, review = _setup(tmp_path)
    try:
        svc.catalog.runs["run-3"]["entry_facts"] = json.dumps({"item": "item-1"})
        svc.ingestor.events["run-3"][0]["facts"] = json.dumps({"item": "item-1"})
        svc.ingestor.events["run-3"][1]["arguments"] = json.dumps({"item": "item-1"})
        svc.ingestor.events["run-3"][1]["result"] = json.dumps(
            {"item": "item-1", "ready": True})

        result = review()
        assert result["candidate"]["candidate_ready"]
        assert not result["content_split_checked"] and not result["review_passed"]
        assert result["replay"] is None and calls == []
        assert "held-out case content appears in training corpus" in result["blockers"]
        assert result["promotion_ready"] is False
    finally:
        catalog.close()


def test_repeated_held_out_content_cannot_inflate_agreement(tmp_path):
    svc, _, catalog, calls, review = _setup(tmp_path)
    try:
        svc.catalog.runs["run-4"] = deepcopy(svc.catalog.runs["run-3"])
        svc.catalog.runs["run-4"]["run_id"] = "run-4"
        svc.ingestor.events["run-4"] = deepcopy(svc.ingestor.events["run-3"])
        for event in svc.ingestor.events["run-4"]:
            event["run_id"] = "run-4"
            event["trace_id"] = "trace-4"
            event["event_id"] += "-copy"
        svc.ingestor.events["run-4"][1]["ts_start_ns"] = 4

        result = review(held_out=["run-3", "run-4"])
        assert result["replay"] is None and calls == []
        assert "held-out corpus repeats identical case content" in result["blockers"]
        assert not result["review_passed"]
    finally:
        catalog.close()


def test_repeated_training_content_does_not_supply_two_examples(tmp_path):
    svc, _, catalog, calls, review = _setup(tmp_path)
    try:
        svc.catalog.runs["run-2"]["entry_facts"] = json.dumps({"item": "item-1"})
        svc.ingestor.events["run-2"][0]["facts"] = json.dumps({"item": "item-1"})
        svc.ingestor.events["run-2"][1]["arguments"] = json.dumps({"item": "item-1"})
        svc.ingestor.events["run-2"][1]["result"] = json.dumps(
            {"item": "item-1", "ready": True})

        result = review()
        assert result["candidate"]["candidate_ready"]
        assert result["replay"] is None and calls == []
        assert "training corpus repeats identical case content" in result["blockers"]
        assert not result["content_split_checked"] and not result["review_passed"]
    finally:
        catalog.close()


def test_training_evidence_drift_during_replay_invalidates_review(tmp_path):
    svc, registry, catalog, calls, review = _setup(tmp_path)
    try:
        spec = registry.get("read_item")
        original = spec.fn

        def drift(world, args):
            output = original(world, args)
            svc.ingestor.events["run-1"][1]["result"] = json.dumps(
                {"item": "item-1", "ready": False})
            return output

        spec.fn = drift
        result = review()
        assert result["replay"]["passed"]
        assert not result["review_passed"] and not result["training_evidence_stable"]
        assert "training evidence changed" in str(result["blockers"])
        assert calls == ["item-3"]
    finally:
        catalog.close()


def test_recorded_review_survives_restart_and_fails_closed_on_evidence_drift(tmp_path):
    svc, registry, catalog, calls, review = _setup(tmp_path)
    try:
        result = review(persist=True)
        review_id = result["review_id"]
        assert result["review_passed"] and calls == ["item-3"]
        catalog.close()
        reopened = Catalog(str(tmp_path / "fixture.sqlite"), create=False)
        svc.catalog.storage = reopened
        current = inspect_readonly_review(
            svc, review_id, registry, RULES, outcome_version="ready-outcome@1")
        assert current["evidence_current"] and current["report"]["review_passed"]
        assert current["promotion_ready"] is False
        assert reopened.q1("SELECT COUNT(*) n FROM flow_review_artifacts")["n"] == 1
        assert calls == ["item-3"], "inspection must not dispatch fixture tools"

        svc.ingestor.events["run-3"][1]["result"] = json.dumps(
            {"item": "item-3", "ready": False})
        stale = inspect_readonly_review(
            svc, review_id, registry, RULES, outcome_version="ready-outcome@1")
        assert not stale["evidence_current"]
        assert "committed held-out evidence changed" in stale["blockers"]
        assert stale["report"]["review_passed"], "historical report remains immutable"
        assert stale["promotion_ready"] is False
        with reopened.tx() as c:
            try:
                c.execute("DELETE FROM flow_review_artifacts WHERE review_id=?", (review_id,))
            except sqlite3.IntegrityError:
                pass
            else:
                raise AssertionError("artifact must be append-only")
    finally:
        svc.catalog.storage.close()


def test_recorded_review_rechecks_rule_registry_and_evaluator_without_dispatch(tmp_path):
    svc, registry, catalog, calls, review = _setup(tmp_path)
    try:
        review_id = review(persist=True)["review_id"]
        assert not inspect_readonly_review(
            svc, review_id, registry, RULES + b"\n",
            outcome_version="ready-outcome@1")["evidence_current"]
        assert not inspect_readonly_review(
            svc, review_id, registry, RULES,
            outcome_version="ready-outcome@2")["evidence_current"]
        registry.version = "review-registry@2"
        assert not inspect_readonly_review(
            svc, review_id, registry, RULES,
            outcome_version="ready-outcome@1")["evidence_current"]
        assert calls == ["item-3"]
    finally:
        catalog.close()


def test_incomplete_review_does_not_create_artifact(tmp_path):
    svc, _, catalog, calls, review = _setup(tmp_path)
    try:
        result = review(held_out=["run-1"], persist=True)
        assert "review_id" not in result
        assert result["artifact_blocker"] == "review did not reach held-out replay"
        assert catalog.q1("SELECT COUNT(*) n FROM flow_review_artifacts")["n"] == 0
        assert calls == []
    finally:
        catalog.close()


def test_training_drift_during_replay_cannot_be_recorded(tmp_path):
    svc, registry, catalog, calls, review = _setup(tmp_path)
    try:
        spec = registry.get("read_item")
        original = spec.fn

        def drift(world, args):
            result = original(world, args)
            svc.ingestor.events["run-1"][1]["result"] = json.dumps(
                {"item": "item-1", "ready": False})
            return result

        spec.fn = drift
        result = review(persist=True)
        assert "review_id" not in result
        assert result["artifact_blocker"] == "evidence changed before artifact commit"
        assert not result["review_passed"]
        assert catalog.q1("SELECT COUNT(*) n FROM flow_review_artifacts")["n"] == 0
        assert calls == ["item-3"]
    finally:
        catalog.close()
