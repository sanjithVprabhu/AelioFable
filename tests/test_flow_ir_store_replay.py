"""Held-out replay must bind to committed canonical runs before dispatch."""
import json
from types import SimpleNamespace

from aelio.catalog import Catalog as SqliteCatalog
from aelio.control import PolicyGate, RunContext
from aelio.flow_ir_evidence import compile_readonly_from_runs, replay_readonly_from_runs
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
    tmp_path.mkdir(parents=True, exist_ok=True)
    calls = []
    registry = Registry("store-replay-registry@1")

    def read(_, args):
        calls.append(args["item"])
        return {"item": args["item"], "ready": True}

    registry.add(ToolSpec("read_item", read, SCHEMA, RESULT, max_retries=0))
    runs, events = {}, {}
    for i in (1, 2, 3):
        rid = f"run-{i}"
        inputs = {"item": f"item-{i}"}
        output = {"item": f"item-{i}", "ready": True}
        final = {"business_outcome": "resolved"}
        runs[rid] = {"run_id": rid, "status": "completed", "completeness": "complete",
                     "identity_source": "explicit", "entry_facts": json.dumps(inputs),
                     "result": json.dumps(final)}
        common = {"schema_version": 9, "run_id": rid, "trace_id": f"trace-{i}",
                  "identity_source": "explicit", "status": "ok"}
        events[rid] = [
            {**common, "event_id": f"root-{i}", "kind": "run",
             "objective": "Read item", "run_status": "completed",
             "facts": json.dumps(inputs), "result": json.dumps(final)},
            {**common, "event_id": f"tool-{i}", "kind": "tool", "name": "read_item",
             "ts_start_ns": i, "arguments": json.dumps(inputs),
             "result": json.dumps(output)},
        ]
    svc = SimpleNamespace(catalog=EvidenceCatalog(runs),
                          ingestor=EvidenceIngestor(events))
    candidate = compile_readonly_from_runs(svc, ["run-1", "run-2"], registry, RULES,
                                           flow_id="read_item_flow", version=1,
                                           ask="Read item", owner="test", input_schema=SCHEMA)
    assert candidate.candidate_ready, candidate.to_dict()
    runtime_catalog = SqliteCatalog(str(tmp_path / "replay.sqlite"))
    tracer = Tracer(lambda _: None, "store-replay-test")
    gate = PolicyGate(runtime_catalog, registry.version)

    def context(case):
        ctx = RunContext(runtime_catalog, tracer, None, registry, gate, "a" * 32,
                         None, "task-replay", "replay-" + case.request_id,
                         latency_scale=0)
        ctx.root = tracer.start("replay", ctx.trace_id)
        return ctx

    return svc, candidate.flow, registry, context, runtime_catalog, calls


def _replay(svc, flow, registry, context, run_ids=None):
    return replay_readonly_from_runs(
        svc, flow, registry, RULES, ["run-3"] if run_ids is None else run_ids,
        context, outcome_of=lambda value: "resolved" if value["ready"] else "unresolved",
        outcome_version="ready-outcome@1")


def test_committed_held_out_run_replays_with_digest_and_no_promotion(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        result = _replay(svc, flow, registry, context)
        assert result.passed and result.held_out == result.executed == 1, result.to_dict()
        assert result.outcome_agreement == result.result_agreement == 1
        assert len(result.evidence_digest) == 64
        assert result.promotion_ready is False
        assert calls == ["item-3"]
        assert catalog.q1("SELECT COUNT(*) n FROM receipts")["n"] == 1
    finally:
        catalog.close()


def test_training_overlap_refuses_dispatch(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        result = _replay(svc, flow, registry, context, ["run-1"])
        assert not result.passed and result.executed == 0
        assert "held-out" in str(result.blockers).lower()
        assert calls == []
    finally:
        catalog.close()


def test_missing_or_unknown_business_outcome_refuses_dispatch(tmp_path):
    for label in (None, "unknown"):
        svc, flow, registry, context, catalog, calls = _setup(tmp_path / str(label))
        try:
            final = {} if label is None else {"business_outcome": label}
            svc.catalog.runs["run-3"]["result"] = json.dumps(final)
            svc.ingestor.events["run-3"][0]["result"] = json.dumps(final)
            result = _replay(svc, flow, registry, context)
            assert not result.passed and result.executed == 0
            assert calls == []
        finally:
            catalog.close()


def test_root_catalog_disagreement_refuses_dispatch(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        svc.ingestor.events["run-3"][0]["facts"] = json.dumps({"item": "other"})
        result = _replay(svc, flow, registry, context)
        assert not result.passed and result.executed == 0
        assert calls == []
    finally:
        catalog.close()


def test_registry_or_catalog_revision_drift_refuses_dispatch(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        original = svc.ingestor.events_for_runs

        def drift_registry(run_ids):
            rows = original(run_ids)
            registry.get("read_item").schema_version = "2"
            return rows

        svc.ingestor.events_for_runs = drift_registry
        result = _replay(svc, flow, registry, context)
        assert not result.passed and result.executed == 0
        assert calls == []
    finally:
        catalog.close()

    svc, flow, registry, context, catalog, calls = _setup(tmp_path / "catalog")
    try:
        revisions = [0]

        def changing_revision():
            revisions[0] += 1
            return revisions[0]

        svc.catalog.revision = changing_revision
        result = _replay(svc, flow, registry, context)
        assert not result.passed and result.executed == 0
        assert calls == []
    finally:
        catalog.close()


def test_committed_tool_result_change_during_replay_invalidates_evidence(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        spec = registry.get("read_item")
        original = spec.fn

        def changing_read(world, args):
            output = original(world, args)
            svc.ingestor.events["run-3"][1]["result"] = json.dumps(
                {"item": "item-3", "ready": False})
            return output

        spec.fn = changing_read
        result = _replay(svc, flow, registry, context)
        assert not result.passed and result.executed == 1, result.to_dict()
        assert "changed" in str(result.blockers)
        assert calls == ["item-3"]
    finally:
        catalog.close()


def test_known_unresolved_business_outcome_counts_as_mismatch(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        final = {"business_outcome": "not_resolved"}
        svc.catalog.runs["run-3"]["result"] = json.dumps(final)
        svc.ingestor.events["run-3"][0]["result"] = json.dumps(final)
        result = _replay(svc, flow, registry, context)
        assert not result.passed and result.executed == 1, result.to_dict()
        assert result.outcome_agreement == 0 and result.result_agreement == 1
        assert result.cases[0]["status"] == "mismatch"
        assert calls == ["item-3"]
    finally:
        catalog.close()
