"""Deterministic compiler for aligned, caller-attested read-only trace samples.

This narrow compiler only lifts changing arguments into unambiguous typed input
or earlier-output references. It does not infer branches, model steps, outcomes,
or provenance. Its output is a candidate for offline proof and replay, never a
live execution authorization.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass, field

from .flow_ir_proof import prove_flow
from .flow_ir_v2 import validate_flow
from .tools import Registry, validate as validate_value


@dataclass(frozen=True)
class RecordedStep:
    tool: str
    arguments: dict
    output: dict
    ok: bool = True


@dataclass(frozen=True)
class TrainingTrace:
    trace_id: str
    ask: str
    inputs: dict
    steps: tuple[RecordedStep, ...]
    outcome: str | None


@dataclass
class CompileResult:
    flow: dict | None = None
    proof: dict | None = None
    evidence_digest: str | None = None
    registry_digest: str | None = None
    blockers: list[str] = field(default_factory=list)
    candidate_ready: bool = False
    promotion_ready: bool = False

    def to_dict(self) -> dict:
        scope = ("Committed canonical read-only training runs; offline candidate only"
                 if self.evidence_digest else
                 "Caller-attested training traces; offline read-only candidate only")
        return {"flow": self.flow, "proof": self.proof,
                "evidence_digest": self.evidence_digest,
                "registry_digest": self.registry_digest, "blockers": self.blockers,
                "candidate_ready": self.candidate_ready, "promotion_ready": False,
                "scope_note": scope}


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _primitive(schema: dict) -> bool:
    return isinstance(schema, dict) and schema.get("type") in (
        "string", "number", "integer", "boolean")


def compile_readonly(traces: list[TrainingTrace], registry: Registry, rule_file: bytes,
                     *, flow_id: str, version: int, ask: str, owner: str,
                     input_schema: dict, deadline_ms: int = 10000) -> CompileResult:
    """Compile one exact serial path; all uncertainty becomes an explicit blocker.

    The caller must establish that the recorded steps and outcomes belong to
    these trace IDs. This function can check consistency, not authenticity.
    """
    result = CompileResult()
    if not isinstance(rule_file, bytes) or not rule_file:
        result.blockers.append("exact non-empty rule file bytes required")
    if not isinstance(traces, list) or len(traces) < 2 or any(
            not isinstance(t, TrainingTrace) for t in traces):
        result.blockers.append("at least two typed training traces required")
    if not isinstance(input_schema, dict) or input_schema.get("type") != "object" or \
            not isinstance(input_schema.get("properties"), dict) or \
            input_schema.get("additionalProperties") is not False:
        result.blockers.append("closed object input schema required")
    if not isinstance(deadline_ms, int) or isinstance(deadline_ms, bool) or \
            not 1 <= deadline_ms <= 3_600_000:
        result.blockers.append("bounded deadline_ms required")
    if result.blockers:
        return result

    props = input_schema["properties"]
    required = input_schema.get("required")
    if not props or not isinstance(required, list) or any(
            not isinstance(key, str) for key in required) or \
            set(required) != set(props) or len(required) != len(props) or \
            any(not _primitive(p) for p in props.values()):
        result.blockers.append("all input slots must be required typed primitives")
        return result
    trace_ids = [t.trace_id for t in traces]
    if any(not isinstance(tid, str) or not tid.strip() for tid in trace_ids) or \
            len(set(trace_ids)) != len(trace_ids):
        result.blockers.append("unique non-empty source trace IDs required")
    if any(t.ask != ask for t in traces):
        result.blockers.append("training asks do not match the declared ask")
    if any(t.outcome != "resolved" for t in traces):
        result.blockers.append("every training run needs an explicit resolved outcome")
    lengths = [len(t.steps) if isinstance(t.steps, (tuple, list)) else 0 for t in traces]
    if not lengths or min(lengths) < 1 or len(set(lengths)) != 1 or lengths[0] > 62:
        result.blockers.append("one bounded exact serial tool path required")
    for t in traces:
        if not isinstance(t.inputs, dict) or validate_value(t.inputs, input_schema):
            result.blockers.append(f"{t.trace_id}: invalid typed input")
        try:
            _json(t.inputs)
        except (TypeError, ValueError):
            result.blockers.append(f"{t.trace_id}: non-JSON input")
    if result.blockers:
        return result

    names = []
    for index in range(lengths[0]):
        group = [t.steps[index] for t in traces]
        if any(not isinstance(s, RecordedStep) for s in group):
            result.blockers.append(f"step {index}: malformed recorded tool step")
            continue
        tool = group[0].tool
        if any(s.tool != tool for s in group):
            result.blockers.append(f"step {index}: tool order differs")
            continue
        spec = registry.get(tool) if isinstance(tool, str) else None
        if spec is None or spec.side_effect or spec.isolation == "inline":
            result.blockers.append(f"step {index}: bounded registered read tool required")
            continue
        names.append(tool)
        for t, step in zip(traces, group):
            if step.ok is not True or not isinstance(step.arguments, dict) or \
                    validate_value(step.arguments, spec.input_schema) or \
                    not isinstance(step.output, dict) or \
                    validate_value(step.output, spec.output_schema):
                result.blockers.append(f"{t.trace_id}: step {index} has failed or untyped evidence")
                continue
            try:
                _json(step.arguments)
                _json(step.output)
            except (TypeError, ValueError):
                result.blockers.append(f"{t.trace_id}: step {index} is not JSON")
    if result.blockers:
        return result

    nodes: dict = {}
    for index, tool in enumerate(names):
        spec = registry.get(tool)
        group = [t.steps[index] for t in traces]
        keys = set(group[0].arguments)
        if any(set(s.arguments) != keys for s in group):
            result.blockers.append(f"step {index}: argument shape differs")
            continue
        arguments = {}
        for key in sorted(keys):
            values = [s.arguments[key] for s in group]
            try:
                encoded = [_json(v) for v in values]
            except (TypeError, ValueError):
                result.blockers.append(f"step {index}.{key}: non-JSON argument")
                continue
            candidates = []
            for slot in sorted(props):
                if all(_json(t.inputs[slot]) == value for t, value in zip(traces, encoded)):
                    candidates.append(f"input.{slot}")
            for prior in range(index):
                prior_spec = registry.get(names[prior])
                for output_field, schema in prior_spec.output_schema.get("properties", {}).items():
                    if _primitive(schema) and all(
                            output_field in t.steps[prior].output and
                            _json(t.steps[prior].output[output_field]) == value
                            for t, value in zip(traces, encoded)):
                        candidates.append(f"nodes.step_{prior + 1}.output.{output_field}")
            if len(candidates) == 1:
                arguments[key] = {"ref": candidates[0]}
            elif not candidates and len(set(encoded)) == 1:
                arguments[key] = {"value": deepcopy(values[0])}
            else:
                result.blockers.append(f"step {index}.{key}: value has "
                                       f"{len(candidates)} exact typed bindings")
        nodes[f"step_{index + 1}"] = {
            "type": "tool", "tool": tool, "effect": "read", "arguments": arguments,
            "timeout_ms": max(1, min(deadline_ms, int(spec.timeout_s * 1000))),
            "next": f"step_{index + 2}" if index + 1 < len(names) else "success",
            "on_error": "agent",
        }
    if result.blockers:
        return result
    nodes["success"] = {"type": "exit", "route": "success"}
    nodes["agent"] = {"type": "exit", "route": "agent"}
    guards = [{"fact": f"input.{name}", "op": "known", "value": True}
              for name in sorted(props)]
    flow = {
        "schema_version": 2, "flow_id": flow_id, "version": version,
        "ask": ask, "owner": owner, "input_schema": deepcopy(input_schema),
        "sage_facts": {}, "preconditions": guards[0] if len(guards) == 1 else {"all": guards},
        "source_trace_ids": trace_ids,
        "rule_digest": hashlib.sha256(rule_file).hexdigest(),
        "lifecycle": "candidate", "approver": None,
        "limits": {"deadline_ms": deadline_ms, "max_model_tokens": 1},
        "start": "step_1", "nodes": nodes,
    }
    structure = validate_flow(flow, registry)
    if not structure["valid"]:
        result.blockers.append("emitted Flow IR failed structural validation")
        result.blockers.extend(structure["errors"])
        return result
    result.flow = flow
    result.proof = prove_flow(flow, registry, rule_file)
    if not result.proof["verified"]:
        result.blockers.append("static rule proof failed or remains unproven")
    result.candidate_ready = not result.blockers
    return result
