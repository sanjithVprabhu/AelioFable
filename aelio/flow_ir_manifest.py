"""HMAC-bound fixture corpus for offline read-only Flow IR replay.

The signing key belongs to an external fixture authority. This module cannot
establish who controlled that key or whether the source store was genuine.
It only detects changed or substituted manifest fields and stored evidence.
Neither a valid signature nor a passing replay authorizes live traffic.
"""
from __future__ import annotations

import hashlib
import hmac
import json

from .flow_ir_evidence import _load_runs, replay_readonly_from_runs
from .flow_ir_replay import ReplayResult, flow_digest, registry_digest
from .tools import Registry

_FIELDS = {"schema_version", "run_ids", "flow_digest", "rule_digest",
           "registry_digest", "evidence_digest", "outcome_version"}


def _payload(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _key(key: bytes) -> None:
    if not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("fixture authority key must be at least 32 bytes")


def seal_fixture_manifest(svc, flow: dict, registry: Registry, rule_file: bytes,
                          run_ids: list[str], *, outcome_version: str,
                          authority_key: bytes) -> bytes:
    """Seal already committed held-out rows for a separately controlled issuer."""
    _key(authority_key)
    if not isinstance(outcome_version, str) or not outcome_version.strip():
        raise ValueError("named outcome evaluator version required")
    if not isinstance(flow, dict) or not isinstance(rule_file, bytes):
        raise ValueError("flow and exact rule bytes required")
    fd, rd, gd = flow_digest(flow), hashlib.sha256(rule_file).hexdigest(), \
        registry_digest(registry)
    if flow.get("rule_digest") != rd:
        raise ValueError("flow rule digest differs from exact rule bytes")
    traces, evidence_digest = _load_runs(
        svc, run_ids, registry, ask=flow["ask"], input_schema=flow["input_schema"],
        min_runs=1, resolved_only=False)
    if set(flow.get("source_trace_ids", ())).intersection(t.trace_id for t in traces):
        raise ValueError("training trace cannot enter held-out manifest")
    data = {"schema_version": 1, "run_ids": run_ids, "flow_digest": fd,
            "rule_digest": rd, "registry_digest": gd,
            "evidence_digest": evidence_digest, "outcome_version": outcome_version}
    mac = hmac.new(authority_key, _payload(data), hashlib.sha256).hexdigest()
    return _payload({**data, "mac": mac})


def _verify(manifest: bytes, authority_key: bytes) -> dict:
    _key(authority_key)
    if not isinstance(manifest, bytes) or len(manifest) > 64_000:
        raise ValueError("fixture manifest must be bounded bytes")
    try:
        data = json.loads(manifest)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("fixture manifest is invalid JSON") from exc
    if not isinstance(data, dict) or set(data) != _FIELDS | {"mac"} or \
            data.get("schema_version") != 1 or not isinstance(data.get("mac"), str):
        raise ValueError("fixture manifest has invalid structure")
    body = {k: data[k] for k in _FIELDS}
    try:
        expected = hmac.new(authority_key, _payload(body), hashlib.sha256).hexdigest()
    except (TypeError, ValueError) as exc:
        raise ValueError("fixture manifest has invalid fields") from exc
    if not hmac.compare_digest(data["mac"], expected):
        raise ValueError("fixture manifest signature mismatch")
    return body


def replay_readonly_from_manifest(svc, flow: dict, registry: Registry,
                                  rule_file: bytes, manifest: bytes,
                                  context_factory, *, outcome_of,
                                  outcome_version: str,
                                  authority_key: bytes) -> ReplayResult:
    """Authenticate a fixture selection and its current rows before dispatch."""
    refused = ReplayResult()
    try:
        body = _verify(manifest, authority_key)
        if not isinstance(flow, dict) or not isinstance(rule_file, bytes) or \
                body["flow_digest"] != flow_digest(flow) or \
                body["rule_digest"] != hashlib.sha256(rule_file).hexdigest() or \
                body["registry_digest"] != registry_digest(registry) or \
                body["outcome_version"] != outcome_version:
            raise ValueError("fixture manifest contract differs from replay inputs")
        _, digest = _load_runs(
            svc, body["run_ids"], registry, ask=flow["ask"],
            input_schema=flow["input_schema"], min_runs=1, resolved_only=False)
        if digest != body["evidence_digest"]:
            raise ValueError("committed held-out rows differ from signed fixture")
        selected_run_count = len(body["run_ids"])
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        refused.blockers.append(f"fixture manifest unavailable: {exc}")
        return refused
    result = replay_readonly_from_runs(
        svc, flow, registry, rule_file, body["run_ids"], context_factory,
        outcome_of=outcome_of, outcome_version=outcome_version)
    result.manifest_verified = True
    result.selected_run_count = selected_run_count
    if result.evidence_digest != body["evidence_digest"]:
        result.blockers.append("replay evidence differs from signed fixture")
        result.passed = False
        result.evidence_stable = False
    return result
