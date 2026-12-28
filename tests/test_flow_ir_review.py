"""The local review must bind both sides of a committed corpus."""
import json
from types import SimpleNamespace

from aelio.catalog import Catalog
from aelio.control import PolicyGate, RunContext
from aelio.flow_ir_review import review_readonly_from_runs
from aelio.otlp import Tracer
from aelio.tools import Registry, ToolSpec


SCHEMA = {"type": "object", "properties": {"item": {"type": "string"}},
          "required": ["item"], "additionalProperties": False}
RESULT = {"type": "object", "properties": {"item": {"type": "string"},
          "ready": {"type": "boolean"}}, "required": ["item", "ready"],
          "additionalProperties": False}
RULES = b"constraints:\n  - {id: R1, type: prohibition, after: read_item, never: write_item}\n"


class EvidenceCatalog:
    def __init__(self, runs):
        self.runs = runs

    def q(self, sql, params):
        assert "FROM runs WHERE run_id IN" in sql
        return [self.runs[rid] for rid in params if rid in self.runs]

    def revision(self):
        return 1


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
    svc = SimpleNamespace(catalog=EvidenceCatalog(runs),
                          ingestor=EvidenceIngestor(events))
    catalog = Catalog(str(tmp_path / "fixture.sqlite"))
    tracer = Tracer(lambda _: None, "review-test")
    gate = PolicyGate(catalog, registry.version)

    def context(case):
        ctx = RunContext(catalog, tracer, None, registry, gate, "a" * 32,
                         None, "task-review", "review-" + case.request_id,
                         latency_scale=0)
        ctx.root = tracer.start("review", ctx.trace_id)
        return ctx

    def review(train=None, held_out=None):
        return review_readonly_from_runs(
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
        assert not unknown["review_passed"] and unknown["replay"]["executed"] == 0
        assert unknown["training_evidence_stable"]
        assert calls == []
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
