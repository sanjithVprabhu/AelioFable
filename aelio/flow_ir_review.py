"""One offline review of committed training and held-out read-only runs.

The caller selects the corpus and supplies isolated fixture adapters. A passing
review describes local evidence only; it never changes a flow lifecycle or
authorizes a live request.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict

from .flow_ir_evidence import (compile_readonly_from_runs, load_held_out_runs,
                               load_training_runs,
                               replay_readonly_from_runs)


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
