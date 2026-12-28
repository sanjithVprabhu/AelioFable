"""Conservative bridge from committed canonical runs to offline compiler input.

The retained rows must explicitly carry typed entry facts, tool payloads and a
business outcome. A completed transport run alone is never a resolved ask.
This bridge does not authorize replay or live execution.
"""
from __future__ import annotations

import hashlib
import json

from .canonical import EVENT_SCHEMA_VERSION
from .flow_ir_compiler import CompileResult, RecordedStep, TrainingTrace, compile_readonly
from .flow_ir_replay import (ReplayCase, ReplayResult, flow_digest,
                             registry_digest, replay_readonly)
from .tools import Registry, validate as validate_value

MAX_TRAINING_RUNS = 200


def _json_object(value, label: str) -> dict:
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label}: invalid JSON") from exc
    if not isinstance(parsed, dict) or _redacted(parsed):
        raise ValueError(f"{label}: retained unredacted object required")
    return parsed


def _redacted(value) -> bool:
    if isinstance(value, str):
        return "[redacted]" in value
    if isinstance(value, dict):
        return any(_redacted(item) for item in value.values())
    if isinstance(value, list):
        return any(_redacted(item) for item in value)
    return False


def _load_runs(svc, run_ids: list[str], registry: Registry, *, ask: str,
               input_schema: dict, min_runs: int,
               resolved_only: bool) -> tuple[list[TrainingTrace], str]:
    """Bind exact committed rows to typed traces without trusting caller labels."""
    if not isinstance(run_ids, list) or not min_runs <= len(run_ids) <= MAX_TRAINING_RUNS or \
            any(not isinstance(r, str) or not r.strip() for r in run_ids) or \
            len(set(run_ids)) != len(run_ids):
        raise ValueError(f"{min_runs} to 200 unique non-empty run IDs required")
    start_revision = svc.catalog.revision()
    marks = ",".join("?" for _ in run_ids)
    runs = svc.catalog.q(
        f"SELECT run_id,status,completeness,identity_source,entry_facts,result "
        f"FROM runs WHERE run_id IN ({marks})", run_ids)
    by_id = {row["run_id"]: dict(row) for row in runs}
    if len(by_id) != len(run_ids):
        raise ValueError("every training run must exist in the committed catalog")
    events = svc.ingestor.events_for_runs(run_ids)
    traces = []
    evidence = []
    seen_traces = set()
    for rid in run_ids:
        run = by_id[rid]
        if run["status"] != "completed" or run["completeness"] != "complete" or \
                run["identity_source"] != "explicit":
            raise ValueError(f"{rid}: completed, complete, explicit run required")
        inputs = _json_object(run["entry_facts"], f"{rid} entry facts")
        if validate_value(inputs, input_schema):
            raise ValueError(f"{rid}: entry facts do not match typed input schema")
        final = _json_object(run["result"], f"{rid} result")
        outcome = final.get("business_outcome")
        if resolved_only:
            if outcome != "resolved":
                raise ValueError(f"{rid}: explicit resolved business outcome required")
        elif not isinstance(outcome, str) or not outcome.strip() or \
                outcome.strip().lower() == "unknown":
            raise ValueError(f"{rid}: explicit known business outcome required")
        rows = events.get(rid) or []
        roots = [row for row in rows if row.get("kind") == "run"]
        tools = [row for row in rows if row.get("kind") == "tool"]
        if len(roots) != 1 or not tools or len(tools) > 62 or \
                any(row.get("kind") not in ("run", "tool", "message", "model") for row in rows):
            raise ValueError(f"{rid}: one root and a bounded tool path required")
        root = roots[0]
        trace_id = root.get("trace_id")
        if not isinstance(trace_id, str) or not trace_id.strip() or trace_id in seen_traces:
            raise ValueError(f"{rid}: distinct source trace identity required")
        seen_traces.add(trace_id)
        if root.get("objective") != ask or root.get("run_status") != "completed" or \
                _json_object(root.get("facts"), f"{rid} root facts") != inputs or \
                _json_object(root.get("result"), f"{rid} root result") != final:
            raise ValueError(f"{rid}: root ask, inputs, status or outcome differs")
        event_ids = [row.get("event_id") for row in rows]
        if len(set(event_ids)) != len(event_ids) or any(
                not isinstance(eid, str) or not eid for eid in event_ids):
            raise ValueError(f"{rid}: unique committed event IDs required")
        if any(row.get("schema_version") != EVENT_SCHEMA_VERSION or
               row.get("run_id") != rid or row.get("trace_id") != trace_id or
               row.get("identity_source") != "explicit" or
               row.get("status") == "error" or row.get("business_error")
               for row in rows):
            raise ValueError(f"{rid}: event schema, identity or status is uncertain")
        stamps = [row.get("ts_start_ns") for row in tools]
        if any(type(stamp) is not int for stamp in stamps) or \
                len(set(stamps)) != len(stamps):
            raise ValueError(f"{rid}: tool order is not unambiguous")
        tools.sort(key=lambda row: row["ts_start_ns"])
        steps = []
        for row in tools:
            name = row.get("name")
            spec = registry.get(name) if isinstance(name, str) else None
            if spec is None or spec.side_effect or spec.isolation == "inline" or \
                    row.get("status") != "ok":
                raise ValueError(f"{rid}: bounded successful read tool required")
            args = _json_object(row.get("arguments"), f"{rid} {name} arguments")
            output = _json_object(row.get("result"), f"{rid} {name} result")
            if validate_value(args, spec.input_schema) or \
                    validate_value(output, spec.output_schema):
                raise ValueError(f"{rid}: {name} payload fails registry schema")
            steps.append(RecordedStep(name, args, output))
        traces.append(TrainingTrace(trace_id, ask, inputs, tuple(steps), outcome))
        evidence.append({"run": run, "events": sorted(rows, key=lambda row: row["event_id"])})
    encoded = json.dumps(evidence, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False).encode("utf-8")
    if svc.catalog.revision() != start_revision:
        raise ValueError("catalog changed while canonical evidence was read")
    return traces, hashlib.sha256(encoded).hexdigest()


def load_training_runs(svc, run_ids: list[str], registry: Registry, *, ask: str,
                       input_schema: dict) -> tuple[list[TrainingTrace], str]:
    """Load successful training runs and a digest of their committed evidence."""
    return _load_runs(svc, run_ids, registry, ask=ask,
                      input_schema=input_schema, min_runs=2, resolved_only=True)


def load_held_out_runs(svc, run_ids: list[str], registry: Registry, *, ask: str,
                       input_schema: dict) -> tuple[list[TrainingTrace], str]:
    """Load replay rows without requiring a successful business outcome."""
    return _load_runs(svc, run_ids, registry, ask=ask,
                      input_schema=input_schema, min_runs=1, resolved_only=False)


def replay_readonly_from_runs(svc, flow: dict, registry: Registry,
                              rule_file: bytes, run_ids: list[str],
                              context_factory, *, outcome_of,
                              outcome_version: str) -> ReplayResult:
    """Replay disjoint committed runs with fixture tools; never authorize traffic.

    The catalog result supplies the business outcome. The last recorded typed
    tool result supplies the exact output to compare with the preview. Both
    must agree with the root event before any fixture dispatch occurs.
    """
    result = ReplayResult()
    try:
        if not isinstance(flow, dict) or not isinstance(rule_file, bytes):
            raise ValueError("flow and exact rule bytes required")
        before_flow = flow_digest(flow)
        before_registry = registry_digest(registry)
        before_rule = hashlib.sha256(rule_file).hexdigest()
        if flow.get("rule_digest") != before_rule:
            raise ValueError("flow rule digest does not match exact rule bytes")
        revision = svc.catalog.revision()
        traces, digest = load_held_out_runs(svc, run_ids, registry, ask=flow["ask"],
                                            input_schema=flow["input_schema"])
        if set(flow.get("source_trace_ids", ())).intersection(
                trace.trace_id for trace in traces):
            raise ValueError("held-out trace IDs used for compilation")
        if flow_digest(flow) != before_flow or registry_digest(registry) != before_registry:
            raise ValueError("flow or registry changed while held-out evidence was read")
        cases = [ReplayCase(trace.trace_id, run_id, trace.ask, trace.inputs,
                            trace.steps[-1].output, trace.outcome, before_flow,
                            before_rule, before_registry)
                 for run_id, trace in zip(run_ids, traces)]
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
        result.blockers.append(f"canonical held-out evidence unavailable: {exc}")
        return result
    result = replay_readonly(flow, registry, rule_file, cases, context_factory,
                             outcome_of=outcome_of, outcome_version=outcome_version)
    result.evidence_digest = digest
    try:
        _, after_digest = load_held_out_runs(svc, run_ids, registry, ask=flow["ask"],
                                             input_schema=flow["input_schema"])
        if svc.catalog.revision() != revision or after_digest != digest:
            raise ValueError("committed held-out evidence changed during replay")
        result.evidence_stable = True
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
        result.blockers.append(f"canonical held-out evidence changed: {exc}")
        result.passed = False
    return result


def compile_readonly_from_runs(svc, run_ids: list[str], registry: Registry,
                               rule_file: bytes, *, flow_id: str, version: int,
                               ask: str, owner: str, input_schema: dict,
                               deadline_ms: int = 10000) -> CompileResult:
    """Produce an offline candidate from store-backed evidence or abstain."""
    try:
        start_registry_digest = registry_digest(registry)
        start_revision = svc.catalog.revision()
        traces, digest = load_training_runs(svc, run_ids, registry, ask=ask,
                                            input_schema=input_schema)
        if svc.catalog.revision() != start_revision:
            raise ValueError("catalog changed while training evidence was read")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        return CompileResult(blockers=[f"canonical training evidence unavailable: {exc}"])
    result = compile_readonly(traces, registry, rule_file, flow_id=flow_id,
                              version=version, ask=ask, owner=owner,
                              input_schema=input_schema, deadline_ms=deadline_ms)
    result.evidence_digest = digest
    result.registry_digest = start_registry_digest
    try:
        _, after_digest = load_training_runs(svc, run_ids, registry, ask=ask,
                                             input_schema=input_schema)
        if svc.catalog.revision() != start_revision or after_digest != digest:
            raise ValueError("committed rows or catalog revision drifted")
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        result.blockers.append(f"committed training evidence changed: {exc}")
        result.candidate_ready = False
    try:
        if registry_digest(registry) != start_registry_digest:
            result.blockers.append("tool registry changed during compilation")
            result.candidate_ready = False
    except (TypeError, ValueError, AttributeError):
        result.blockers.append("tool registry unavailable after compilation")
        result.candidate_ready = False
    return result
