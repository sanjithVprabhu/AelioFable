"""One offline review of committed training and held-out read-only runs.

The caller selects the corpus and supplies isolated fixture adapters. A passing
review describes local evidence only; it never changes a flow lifecycle or
authorizes a live request.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict

from .catalog import now_ns
from .flow_ir_evidence import (compile_readonly_from_runs, load_held_out_runs,
                               load_training_runs,
                               replay_readonly_from_runs)
from .flow_ir_proof import prove_flow
from .flow_ir_replay import flow_digest, registry_digest


def _case_digest(trace) -> str:
    """Identify copied evidence independently of caller-controlled IDs and times."""
    content = {"ask": trace.ask, "inputs": trace.inputs,
               "steps": [asdict(step) for step in trace.steps],
               "outcome": trace.outcome}
    encoded = json.dumps(content, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def review_readonly_from_runs(svc, training_run_ids: list[str],
                              held_out_run_ids: list[str], registry,
                              rule_file: bytes, context_factory, *, outcome_of,
                              outcome_version: str, flow_id: str, version: int,
                              ask: str, owner: str, input_schema: dict,
                              deadline_ms: int = 10000) -> dict:
    """Compile, prove, replay and recheck one caller-selected local corpus.

    The explicit run split is checked before compilation. Both source readers
    validate the committed rows; neither authenticates the source system or the
    fixture adapter. A changed training row during replay invalidates the whole
    report even when the held-out cases otherwise agree.
    """
    # Keep the reviewed selection stable if the caller later edits its lists.
    training_ids = list(training_run_ids) if isinstance(training_run_ids, list) else None
    held_out_ids = list(held_out_run_ids) if isinstance(held_out_run_ids, list) else None
    report = {
        "scope": "offline_committed_readonly_review",
        "training_run_ids": training_ids,
        "held_out_run_ids": held_out_ids,
        "training_run_count": len(training_ids) if training_ids is not None else 0,
        "selected_held_out_count": len(held_out_ids) if held_out_ids is not None else 0,
        "candidate": None,
        "replay": None,
        "content_split_checked": False,
        "training_evidence_stable": False,
        "review_passed": False,
        "promotion_ready": False,
        "blockers": [],
        "remaining_gates": [
            "independent source and fixture authentication",
            "authenticated real shadow observations: at least 200 with at least 99% agreement",
            "runtime rule gate enforcement and canary controls",
        ],
    }
    if training_ids is None or held_out_ids is None or not held_out_ids or any(
            not isinstance(rid, str) or not rid.strip()
            for rid in training_ids + held_out_ids) or \
            len(set(training_ids + held_out_ids)) != len(training_ids) + len(held_out_ids):
        report["blockers"].append("distinct non-empty training and held-out run IDs required")
        return report

    candidate = compile_readonly_from_runs(
        svc, training_ids, registry, rule_file, flow_id=flow_id,
        version=version, ask=ask, owner=owner, input_schema=input_schema,
        deadline_ms=deadline_ms)
    report["candidate"] = candidate.to_dict()
    if not candidate.candidate_ready:
        report["blockers"].extend(candidate.blockers)
        return report

    # Run IDs and trace IDs alone do not make a held-out corpus independent:
    # the same retained case may be copied under fresh identities. Reject exact
    # copies before fixture dispatch, including repeated held-out cases that
    # could inflate its agreement denominator. Do not disclose case payloads.
    try:
        training, training_digest = load_training_runs(
            svc, training_ids, registry, ask=ask, input_schema=input_schema)
        if training_digest != candidate.evidence_digest:
            raise ValueError("selected training rows changed before replay")
        held_out, held_out_digest = load_held_out_runs(
            svc, held_out_ids, registry, ask=ask, input_schema=input_schema)
        train_cases = [_case_digest(trace) for trace in training]
        held_out_cases = [_case_digest(trace) for trace in held_out]
        if len(set(train_cases)) != len(train_cases):
            report["blockers"].append("training corpus repeats identical case content")
        if len(set(held_out_cases)) != len(held_out_cases):
            report["blockers"].append("held-out corpus repeats identical case content")
        if set(train_cases).intersection(held_out_cases):
            report["blockers"].append("held-out case content appears in training corpus")
        if report["blockers"]:
            return report
        report["content_split_checked"] = True
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        report["blockers"].append(f"content split unavailable: {exc}")
        return report

    replay = replay_readonly_from_runs(
        svc, candidate.flow, registry, rule_file, held_out_ids,
        context_factory, outcome_of=outcome_of, outcome_version=outcome_version)
    report["replay"] = replay.to_dict()
    if replay.evidence_digest != held_out_digest:
        report["blockers"].append("held-out rows changed after content split check")
    if not replay.passed:
        report["blockers"].extend(replay.blockers or ["held-out replay did not pass"])

    try:
        _, current_digest = load_training_runs(
            svc, training_ids, registry, ask=ask, input_schema=input_schema)
        if current_digest != candidate.evidence_digest:
            raise ValueError("selected training rows changed during replay")
        report["training_evidence_stable"] = True
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        report["blockers"].append(f"training evidence changed: {exc}")

    report["review_passed"] = bool(replay.passed and report["training_evidence_stable"]
                                   and not report["blockers"])
    return report


def _encoded(report: dict) -> str:
    return json.dumps(report, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _current_report(svc, report: dict, registry, rule_file: bytes,
                    outcome_version: str) -> list[str]:
    """Recheck exact evidence and declarations without executing a tool."""
    blockers = []
    try:
        start_revision = svc.catalog.revision()
        candidate, replay = report["candidate"], report["replay"]
        flow = candidate["flow"]
        if report["scope"] != "offline_committed_readonly_review" or \
                report["promotion_ready"] is not False or \
                flow["lifecycle"] != "candidate":
            blockers.append("artifact scope or lifecycle is unsupported")
        flow_hash = flow_digest(flow)
        rule_hash = hashlib.sha256(rule_file).hexdigest()
        registry_hash = registry_digest(registry)
        if replay["flow_digest"] != flow_hash or \
                candidate["proof"] != prove_flow(flow, registry, rule_file):
            blockers.append("candidate flow or static proof differs from review")
        if flow["rule_digest"] != rule_hash or replay["rule_digest"] != rule_hash:
            blockers.append("declared rule bytes differ from review")
        if candidate["registry_digest"] != registry_hash or \
                replay["registry_digest"] != registry_hash:
            blockers.append("tool registry declarations differ from review")
        if replay["outcome_version"] != outcome_version:
            blockers.append("outcome evaluator version differs from review")
        _, training_hash = load_training_runs(
            svc, report["training_run_ids"], registry, ask=flow["ask"],
            input_schema=flow["input_schema"])
        _, held_out_hash = load_held_out_runs(
            svc, report["held_out_run_ids"], registry, ask=flow["ask"],
            input_schema=flow["input_schema"])
        if candidate["evidence_digest"] != training_hash:
            blockers.append("committed training evidence changed")
        if replay["evidence_digest"] != held_out_hash:
            blockers.append("committed held-out evidence changed")
        if svc.catalog.revision() != start_revision:
            blockers.append("catalog changed during review inspection")
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
        blockers.append(f"review evidence unavailable: {exc}")
    return blockers


def record_readonly_review(svc, training_run_ids: list[str],
                           held_out_run_ids: list[str], registry, rule_file: bytes,
                           context_factory, *, outcome_of, outcome_version: str,
                           flow_id: str, version: int, ask: str, owner: str,
                           input_schema: dict, deadline_ms: int = 10000) -> dict:
    """Run the fixture review and durably record complete, stable evidence.

    The caller still owns fixture isolation and outcome adjudication. An
    artifact is evidence for inspection, not an admission or promotion token.
    """
    report = review_readonly_from_runs(
        svc, training_run_ids, held_out_run_ids, registry, rule_file,
        context_factory, outcome_of=outcome_of, outcome_version=outcome_version,
        flow_id=flow_id, version=version, ask=ask, owner=owner,
        input_schema=input_schema, deadline_ms=deadline_ms)
    if not isinstance(report.get("candidate"), dict) or not isinstance(
            report.get("replay"), dict):
        report["artifact_blocker"] = "review did not reach held-out replay"
        return report
    with svc.catalog.tx() as c:
        stale = _current_report(svc, report, registry, rule_file, outcome_version)
        if stale:
            report["review_passed"] = False
            report["blockers"].extend(stale)
            report["artifact_blocker"] = "evidence changed before artifact commit"
            return report
        encoded = _encoded(report)
        review_id = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        c.execute("INSERT OR IGNORE INTO flow_review_artifacts VALUES (?,?,?)",
                  (review_id, encoded, now_ns()))
    return {**report, "review_id": review_id}


def inspect_readonly_review(svc, review_id: str, registry, rule_file: bytes,
                            *, outcome_version: str) -> dict:
    """Read an immutable artifact and fail closed if its backing evidence moved."""
    row = svc.catalog.q1(
        "SELECT report,created_ns FROM flow_review_artifacts WHERE review_id=?", (review_id,))
    if row is None:
        raise KeyError(review_id)
    try:
        report = json.loads(row["report"])
    except (TypeError, ValueError):
        return {"review_id": review_id, "created_ns": row["created_ns"],
                "report": None, "evidence_current": False,
                "blockers": ["stored review cannot be decoded"], "promotion_ready": False}
    blockers = []
    if hashlib.sha256(row["report"].encode("utf-8")).hexdigest() != review_id:
        blockers.append("stored review digest mismatch")
    blockers.extend(_current_report(svc, report, registry, rule_file, outcome_version))
    return {"review_id": review_id, "created_ns": row["created_ns"],
            "report": report, "evidence_current": not blockers,
            "blockers": blockers, "promotion_ready": False}
