"""Signed fixture selections must be checked before offline replay dispatch."""
import json

import pytest

from aelio.flow_ir_manifest import seal_fixture_manifest, replay_readonly_from_manifest
from test_flow_ir_store_replay import RULES, _setup

KEY = b"fixture-authority-key-for-tests-only-32-bytes"


def _seal(svc, flow, registry, run_ids=None):
    return seal_fixture_manifest(svc, flow, registry, RULES,
                                 ["run-3"] if run_ids is None else run_ids,
                                 outcome_version="ready-outcome@1", authority_key=KEY)


def _replay(svc, flow, registry, context, manifest, **overrides):
    return replay_readonly_from_manifest(
        svc, flow, registry, overrides.get("rule_file", RULES), manifest,
        context, outcome_of=lambda value: "resolved" if value["ready"] else "unresolved",
        outcome_version=overrides.get("outcome_version", "ready-outcome@1"),
        authority_key=overrides.get("key", KEY))


def test_signed_committed_fixture_replays_through_gate(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        manifest = _seal(svc, flow, registry)
        result = _replay(svc, flow, registry, context, manifest)
        assert result.passed and result.promotion_ready is False, result.to_dict()
        assert result.evidence_digest == json.loads(manifest)["evidence_digest"]
        assert calls == ["item-3"]
        assert catalog.q1("SELECT COUNT(*) n FROM receipts")["n"] == 1
    finally:
        catalog.close()


def test_tampering_or_wrong_authority_refuses_before_dispatch(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        manifest = _seal(svc, flow, registry)
        altered = json.loads(manifest)
        altered["run_ids"] = ["run-1"]
        for bad, key in ((json.dumps(altered).encode(), KEY),
                         (manifest, b"different-fixture-authority-key-32-bytes")):
            result = _replay(svc, flow, registry, context, bad, key=key)
            assert not result.passed and result.executed == 0
        assert calls == [] and not catalog.q("SELECT receipt_id FROM receipts")
    finally:
        catalog.close()


def test_stale_rows_or_contract_refuses_before_dispatch(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        manifest = _seal(svc, flow, registry)
        svc.ingestor.events["run-3"][1]["result"] = json.dumps(
            {"item": "item-3", "ready": False})
        result = _replay(svc, flow, registry, context, manifest)
        assert not result.passed and result.executed == 0
        svc.ingestor.events["run-3"][1]["result"] = json.dumps(
            {"item": "item-3", "ready": True})
        result = _replay(svc, flow, registry, context, manifest,
                         outcome_version="changed-evaluator@2")
        assert not result.passed and result.executed == 0
        assert calls == [] and not catalog.q("SELECT receipt_id FROM receipts")
    finally:
        catalog.close()


def test_training_trace_cannot_be_sealed_as_held_out(tmp_path):
    svc, flow, registry, _, catalog, _ = _setup(tmp_path)
    try:
        with pytest.raises(ValueError, match="training trace"):
            _seal(svc, flow, registry, ["run-1"])
        with pytest.raises(ValueError, match="key"):
            seal_fixture_manifest(svc, flow, registry, RULES, ["run-3"],
                                  outcome_version="ready-outcome@1", authority_key=b"short")
    finally:
        catalog.close()
