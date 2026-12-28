"""Offline shadow-style reports preserve provenance and unknown states."""
import json

from aelio.catalog import dumps, now_ns
from aelio.flow_ir_manifest import seal_fixture_manifest
from aelio.flow_ir_shadow import compare_readonly_fixture
from test_flow_ir_store_replay import RULES, _setup


KEY = b"fixture-authority-key-for-tests-only-32-bytes"


def _compare(svc, flow, registry, context, manifest):
    return compare_readonly_fixture(
        svc, flow, registry, RULES, manifest, context,
        outcome_of=lambda value: "resolved" if value["ready"] else "unresolved",
        outcome_version="ready-outcome@1", authority_key=KEY)


def _manifest(svc, flow, registry):
    return seal_fixture_manifest(svc, flow, registry, RULES, ["run-3"],
                                 outcome_version="ready-outcome@1", authority_key=KEY)


def test_signed_committed_fixture_reports_per_ask_agreement(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        report = _compare(svc, flow, registry, context, _manifest(svc, flow, registry))
        assert report["comparison_passed"] and report["promotion_ready"] is False
        assert report["denominator"] == report["executed"] == 1
        assert report["routes"] == {"flow": 1, "agent": 0, "human": 0, "unknown": 0}
        assert report["outcomes"] == report["results"] == {
            "match": 1, "mismatch": 0, "unknown": 0}
        assert report["by_ask"]["Read item"]["denominator"] == 1
        assert report["provenance"]["signed_manifest_verified_pre_dispatch"]
        assert len(report["provenance"]["evidence_digest"]) == 64
        assert "zero of the required 200" in report["scope_note"]
        assert calls == ["item-3"]
    finally:
        catalog.close()


def test_known_agent_outcome_divergence_counts_as_mismatch(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        final = {"business_outcome": "not_resolved"}
        svc.catalog.runs["run-3"]["result"] = json.dumps(final)
        svc.ingestor.events["run-3"][0]["result"] = json.dumps(final)
        report = _compare(svc, flow, registry, context, _manifest(svc, flow, registry))
        assert not report["comparison_passed"]
        assert report["outcomes"] == {"match": 0, "mismatch": 1, "unknown": 0}
        assert report["results"] == {"match": 1, "mismatch": 0, "unknown": 0}
        assert report["unknown_cases"] == report["abstentions"] == 0
        assert calls == ["item-3"]
    finally:
        catalog.close()


def test_gate_abstention_is_unknown_agreement(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        with catalog.tx() as db:
            db.execute("INSERT INTO policies VALUES (?,?,?,?,?,?)",
                       ("deny", 1, dumps({"type": "deny_tool", "tool": "read_item"}),
                        "enforce", dumps({"agents": ["*"]}), now_ns()))
            db.execute("INSERT INTO policy_heads VALUES (?,?,?)", ("deny", 1, 1))
        report = _compare(svc, flow, registry, context, _manifest(svc, flow, registry))
        assert not report["comparison_passed"]
        assert report["routes"]["agent"] == report["abstentions"] == 1
        assert report["outcomes"] == report["results"] == {
            "match": 0, "mismatch": 0, "unknown": 1}
        assert report["unknown_cases"] == 1
        assert calls == []
    finally:
        catalog.close()


def test_tampered_manifest_has_no_trusted_denominator_or_dispatch(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        changed = json.loads(_manifest(svc, flow, registry))
        changed["run_ids"] = ["run-1"]
        report = _compare(svc, flow, registry, context, json.dumps(changed).encode())
        assert not report["comparison_passed"]
        assert report["denominator"] is None and report["by_ask"] == {}
        assert not report["provenance"]["signed_manifest_verified_pre_dispatch"]
        assert report["promotion_ready"] is False and report["blockers"]
        assert calls == []
    finally:
        catalog.close()


def test_verified_manifest_keeps_unknown_denominator_when_proof_refuses(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        flow["nodes"]["step_1"]["tool"] = "unregistered_read"
        report = _compare(svc, flow, registry, context, _manifest(svc, flow, registry))
        assert not report["comparison_passed"]
        assert report["provenance"]["signed_manifest_verified_pre_dispatch"]
        assert report["denominator"] == report["unknown_cases"] == 1
        assert report["routes"]["unknown"] == 1
        assert report["outcomes"]["unknown"] == report["results"]["unknown"] == 1
        assert report["by_ask"]["Read item"]["denominator"] == 1
        assert calls == []
    finally:
        catalog.close()


def test_row_change_during_replay_fails_after_verified_preflight(tmp_path):
    svc, flow, registry, context, catalog, calls = _setup(tmp_path)
    try:
        manifest = _manifest(svc, flow, registry)
        spec = registry.get("read_item")
        original = spec.fn

        def changing_read(world, args):
            output = original(world, args)
            svc.ingestor.events["run-3"][1]["result"] = json.dumps(
                {"item": "item-3", "ready": False})
            return output

        spec.fn = changing_read
        report = _compare(svc, flow, registry, context, manifest)
        assert not report["comparison_passed"]
        assert report["provenance"]["signed_manifest_verified_pre_dispatch"]
        assert report["denominator"] == 1
        assert "changed" in str(report["blockers"])
        assert not report["comparison_evidence_valid"]
        assert not report["provenance"]["committed_evidence_stable_after_replay"]
        assert report["unknown_cases"] == 1
        assert report["outcomes"] == report["results"] == {
            "match": 0, "mismatch": 0, "unknown": 1}
        assert report["cases"][0]["status"] == "unknown"
        assert report["outcome_agreement"] is None
        assert report["result_agreement"] is None
        assert calls == ["item-3"]
    finally:
        catalog.close()
