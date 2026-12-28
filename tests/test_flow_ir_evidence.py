"""Canonical evidence cannot be laundered into a read-only candidate."""
import json
from copy import deepcopy
from types import SimpleNamespace

import aelio.flow_ir_evidence as evidence_module
from aelio.catalog import Catalog as SqliteCatalog
from aelio.flow_ir_evidence import compile_readonly_from_runs
from aelio.tools import Registry, ToolSpec


SCHEMA = {"type": "object", "properties": {"item": {"type": "string"}},
          "required": ["item"], "additionalProperties": False}
RESULT = {"type": "object", "properties": {"item": {"type": "string"},
          "ready": {"type": "boolean"}}, "required": ["item", "ready"],
          "additionalProperties": False}
RULES = b"constraints:\n  - {id: R1, type: prohibition, after: read_item, never: write_item}\n"


class Catalog:
    def __init__(self, runs):
        self.runs = runs

    def q(self, sql, params):
        assert "FROM runs WHERE run_id IN" in sql
        return [self.runs[rid] for rid in params if rid in self.runs]

    def revision(self):
        return 1


class Ingestor:
    def __init__(self, events):
        self.events = events

    def events_for_runs(self, run_ids):
        return {rid: self.events.get(rid, []) for rid in run_ids}


def _setup():
    registry = Registry("evidence-registry@1")
    registry.add(ToolSpec("read_item", lambda _, args: {"item": args["item"],
                                                        "ready": True}, SCHEMA, RESULT))
    runs, events = {}, {}
    for i in (1, 2):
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
    return SimpleNamespace(catalog=Catalog(runs), ingestor=Ingestor(events)), registry


def _compile(svc, registry):
    return compile_readonly_from_runs(svc, ["run-1", "run-2"], registry, RULES,
                                      flow_id="read_item_flow", version=1,
                                      ask="Read item", owner="test", input_schema=SCHEMA)


def test_committed_typed_runs_compile_to_offline_candidate_with_evidence_digest():
    svc, registry = _setup()
    result = _compile(svc, registry)
    assert result.candidate_ready and result.proof["verified"], result.to_dict()
    assert result.flow["source_trace_ids"] == ["trace-1", "trace-2"]
    assert result.flow["lifecycle"] == "candidate"
    assert result.to_dict()["promotion_ready"] is False
    first_digest = result.evidence_digest
    assert isinstance(first_digest, str) and len(first_digest) == 64
    assert isinstance(result.registry_digest, str) and len(result.registry_digest) == 64
    svc.ingestor.events["run-1"][1]["result"] = json.dumps({"item": "item-1", "ready": False})
    changed = _compile(svc, registry)
    assert changed.candidate_ready and changed.evidence_digest != first_digest


def test_completion_missing_outcome_redaction_and_unknown_status_abstain():
    svc, registry = _setup()
    svc.catalog.runs["run-1"]["result"] = json.dumps({"status": "completed"})
    assert "explicit resolved business outcome" in str(_compile(svc, registry).blockers)

    svc, registry = _setup()
    svc.ingestor.events["run-1"][1]["arguments"] = '{"item":"[redacted]"}'
    assert "unredacted" in str(_compile(svc, registry).blockers)

    svc, registry = _setup()
    svc.catalog.runs["run-2"]["status"] = "unknown"
    assert "completed, complete, explicit" in str(_compile(svc, registry).blockers)


def test_ambiguous_identity_failed_tool_and_write_declaration_abstain():
    svc, registry = _setup()
    svc.ingestor.events["run-2"][0]["trace_id"] = "trace-1"
    svc.ingestor.events["run-2"][1]["trace_id"] = "trace-1"
    assert "distinct source trace" in str(_compile(svc, registry).blockers)

    svc, registry = _setup()
    svc.ingestor.events["run-1"][1]["status"] = "error"
    assert "uncertain" in str(_compile(svc, registry).blockers)

    svc, registry = _setup()
    write = deepcopy(registry.get("read_item"))
    write.side_effect = True
    registry.add(write)
    assert "read tool required" in str(_compile(svc, registry).blockers)


def test_missing_or_duplicate_run_ids_do_not_compile():
    svc, registry = _setup()
    result = compile_readonly_from_runs(svc, ["run-1", "run-1"], registry, RULES,
                                        flow_id="read_item_flow", version=1,
                                        ask="Read item", owner="test", input_schema=SCHEMA)
    assert not result.candidate_ready and "unique" in str(result.blockers)
    svc.catalog.runs.pop("run-2")
    assert "committed catalog" in str(_compile(svc, registry).blockers)


def test_sqlite_catalog_rows_are_bound_into_evidence_digest(tmp_path):
    svc, registry = _setup()
    catalog = SqliteCatalog(str(tmp_path / "evidence.sqlite"))
    with catalog.tx() as db:
        for row in svc.catalog.runs.values():
            db.execute("INSERT INTO runs(run_id,status,completeness,revision,"
                       "identity_source,entry_facts,result) VALUES (?,?,?,?,?,?,?)",
                       (row["run_id"], row["status"], row["completeness"], 1,
                        row["identity_source"], row["entry_facts"], row["result"]))
    svc.catalog = catalog
    try:
        result = _compile(svc, registry)
        assert result.candidate_ready and result.evidence_digest, result.to_dict()
    finally:
        catalog.close()


def test_concurrent_catalog_revision_abstains():
    svc, registry = _setup()
    revision = iter((1, 2, 3))
    svc.catalog.revision = lambda: next(revision)
    result = _compile(svc, registry)
    assert not result.candidate_ready
    assert "catalog changed" in str(result.blockers)


def test_registry_change_during_evidence_read_abstains():
    svc, registry = _setup()
    original = svc.ingestor.events_for_runs

    def changed_registry(run_ids):
        rows = original(run_ids)
        registry.get("read_item").schema_version = "2"
        return rows

    svc.ingestor.events_for_runs = changed_registry
    result = _compile(svc, registry)
    assert not result.candidate_ready
    assert "tool registry changed" in str(result.blockers)


def test_training_row_change_during_compilation_abstains(monkeypatch):
    svc, registry = _setup()
    original = evidence_module.compile_readonly

    def change_committed_output(*args, **kwargs):
        result = original(*args, **kwargs)
        svc.ingestor.events["run-1"][1]["result"] = json.dumps(
            {"item": "item-1", "ready": False})
        return result

    monkeypatch.setattr(evidence_module, "compile_readonly", change_committed_output)
    result = _compile(svc, registry)
    assert not result.candidate_ready, result.to_dict()
    assert "committed training evidence changed" in str(result.blockers)
    assert result.to_dict()["promotion_ready"] is False


def test_catalog_revision_change_during_compilation_abstains(monkeypatch):
    svc, registry = _setup()
    original = evidence_module.compile_readonly
    revision = [1]
    svc.catalog.revision = lambda: revision[0]

    def change_revision(*args, **kwargs):
        result = original(*args, **kwargs)
        revision[0] += 1
        return result

    monkeypatch.setattr(evidence_module, "compile_readonly", change_revision)
    result = _compile(svc, registry)
    assert not result.candidate_ready, result.to_dict()
    assert "committed training evidence changed" in str(result.blockers)
