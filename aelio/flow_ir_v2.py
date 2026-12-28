"""Structural validator for Pallivra Flow IR v2 candidates.

This validates a deliberately bounded subset: serial control graphs with
three-valued decisions and inline, bounded, serial loop bodies. It never
promotes or executes a flow. Static rule proof, replay, shadow evidence and
the runtime gate are separate mandatory checks before live use.
"""
from __future__ import annotations

import re

from . import conditions
from .tools import Registry, validate as validate_value

_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_TYPES = {"string", "number", "integer", "boolean", "object", "array"}
_LIFECYCLE = {"candidate", "shadow", "canary", "live", "demoted", "retired"}
_COMMON = {"type"}
_FIELDS = {
    "tool": _COMMON | {"tool", "arguments", "effect", "timeout_ms", "next", "on_error",
                       "idempotency_key", "receipt", "reconciliation", "compensation"},
    "decision": _COMMON | {"condition", "on_true", "on_false", "on_unknown"},
    "model": _COMMON | {"prompt_version", "inputs", "input_schema", "output_schema",
                        "max_tokens",
                        "timeout_ms", "validator", "next", "on_error"},
    "approval": _COMMON | {"prompt", "timeout_ms", "default", "on_approve", "on_deny"},
    "loop": _COMMON | {"body", "max_iterations", "until", "next", "on_unknown",
                       "on_exhausted"},
    "exit": _COMMON | {"route"},
}
_EDGE_FIELDS = {
    "tool": ("next", "on_error"), "decision": ("on_true", "on_false", "on_unknown"),
    "model": ("next", "on_error"), "approval": ("on_approve", "on_deny"),
    "loop": ("next", "on_unknown", "on_exhausted"), "exit": (),
}
_TOP_FIELDS = {"schema_version", "flow_id", "version", "ask", "owner", "input_schema",
               "sage_facts", "preconditions", "source_trace_ids", "rule_digest",
               "lifecycle", "approver", "limits", "start", "nodes"}


def _positive(value, ceiling: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= ceiling


def _schema_type(schema) -> str | None:
    if not isinstance(schema, dict):
        return None
    value = schema.get("type")
    return value if isinstance(value, str) and value in _TYPES else None


def _schema_errors(schema, field: str) -> list[str]:
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return [f"{field}: object schema required"]
    return _shape_errors(schema, field)


def _shape_errors(schema, field: str) -> list[str]:
    kind = _schema_type(schema)
    if kind is None:
        return [f"{field}: named JSON type required"]
    allowed = ({"type", "properties", "required", "additionalProperties"} if kind == "object"
               else {"type", "items"} if kind == "array" else {"type"})
    extra = set(schema) - allowed
    errors = [f"{field}: unsupported schema fields {sorted(extra)}"] if extra else []
    if kind == "array":
        return errors + _shape_errors(schema.get("items"), f"{field}.items")
    if kind != "object":
        return errors
    props = schema.get("properties")
    if not isinstance(props, dict):
        return errors + [f"{field}.properties: mapping required"]
    for key, prop in props.items():
        if not isinstance(key, str) or not _ID.fullmatch(key):
            errors.append(f"{field}.properties.{key}: valid name required")
        else:
            errors.extend(_shape_errors(prop, f"{field}.properties.{key}"))
    required = schema.get("required", [])
    if not isinstance(required, list) or any(not isinstance(k, str) or k not in props
                                             for k in required):
        errors.append(f"{field}.required: must name declared properties")
    if schema.get("additionalProperties") is not False:
        errors.append(f"{field}.additionalProperties: must be false")
    return errors


def _condition_fields(cond, path="condition"):
    """Yield named facts, rejecting expression syntax outside the shared AST."""
    if not isinstance(cond, dict):
        yield path, None, "object required"
        return
    keys = set(cond)
    for op in ("all", "any", "not"):
        if op in cond:
            if keys != {op}:
                yield path, None, "unexpected condition fields"
            children = cond[op] if op != "not" else [cond[op]]
            if not isinstance(children, list):
                yield path, None, "condition children must be a list"
                return
            for i, child in enumerate(children):
                yield from _condition_fields(child, f"{path}.{op}[{i}]")
            return
    if keys - {"fact", "op", "value"}:
        yield path, None, "unexpected condition fields"
    yield path, cond.get("fact"), None


def _fact_types(flow: dict, registry: Registry) -> dict[str, str]:
    facts = {}
    for key, schema in (flow.get("input_schema") or {}).get("properties", {}).items():
        kind = _schema_type(schema)
        if kind in ("string", "number", "integer", "boolean"):
            facts[f"input.{key}"] = "number" if kind == "integer" else kind
    for key, kind in (flow.get("sage_facts") or {}).items():
        if kind in ("string", "number", "boolean"):
            facts[f"sage.{key}"] = kind
    for nid, node in (flow.get("nodes") or {}).items():
        if not isinstance(node, dict):
            continue
        schema = None
        if node.get("type") == "tool":
            spec = registry.get(node.get("tool"))
            schema = spec.output_schema if spec else None
        elif node.get("type") == "model":
            schema = node.get("output_schema")
        if isinstance(schema, dict):
            for key, prop in schema.get("properties", {}).items():
                kind = _schema_type(prop)
                if kind in ("string", "number", "integer", "boolean"):
                    facts[f"nodes.{nid}.output.{key}"] = (
                        "number" if kind == "integer" else kind)
    return facts


def _check_condition(cond, field: str, facts: dict, available: set[str],
                     errors: list[str]) -> None:
    for path, fact, issue in _condition_fields(cond, field):
        if issue:
            errors.append(f"{path}: {issue}")
        if isinstance(fact, str) and fact.startswith("nodes."):
            source = fact.split(".")[1]
            if source not in available:
                errors.append(f"{path}: output {source!r} is not guaranteed on every path")
    try:
        errors.extend(f"{path}: {message}" for path, message in
                      conditions.problems(cond, field, facts))
    except (TypeError, ValueError):
        errors.append(f"{field}: malformed condition")


def _ref_schema(ref: str, flow: dict, registry: Registry,
                available: set[str]) -> tuple[dict | None, str | None]:
    if ref == "context.request_id":
        return {"type": "string"}, None
    if ref == "input":
        return flow["input_schema"], None
    if ref.startswith("input."):
        return flow["input_schema"]["properties"].get(ref[6:]), None
    if ref.startswith("sage."):
        kind = flow.get("sage_facts", {}).get(ref[5:])
        return ({"type": kind} if kind else None), None
    parts = ref.split(".")
    if len(parts) in (3, 4) and parts[0] == "nodes" and parts[2] == "output":
        nid = parts[1]
        if nid not in available:
            return None, f"output {nid!r} is not guaranteed on every path"
        node = flow["nodes"].get(nid, {})
        if node.get("type") == "tool":
            spec = registry.get(node.get("tool"))
            schema = spec.output_schema if spec else None
        elif node.get("type") == "model":
            schema = node.get("output_schema")
        else:
            schema = None
        if len(parts) == 4 and isinstance(schema, dict):
            schema = schema.get("properties", {}).get(parts[3])
        return schema, None
    return None, "unsupported reference"


def _binding(binding, wanted: dict, field: str, flow: dict, registry: Registry,
             available: set[str], errors: list[str]) -> None:
    if not isinstance(binding, dict) or len(binding) != 1 or not set(binding) <= {"ref", "value"}:
        errors.append(f"{field}: use exactly one of ref or value")
        return
    if "value" in binding:
        errors.extend(validate_value(binding["value"], wanted, field))
        return
    ref = binding["ref"]
    if not isinstance(ref, str):
        errors.append(f"{field}: string reference required")
        return
    actual, issue = _ref_schema(ref, flow, registry, available)
    if issue or actual is None:
        errors.append(f"{field}: {issue or f'unknown reference {ref!r}'}")
        return
    want, got = _schema_type(wanted), _schema_type(actual)
    if want is None or got is None or (want != got and not (want == "number" and got == "integer")):
        errors.append(f"{field}: {ref!r} type {got!r} does not match {want!r}")
    elif want in ("object", "array") and actual != wanted:
        errors.append(f"{field}: structured reference needs an identical schema")


def _node_checks(nid: str, node: dict, flow: dict, registry: Registry,
                 available: set[str], facts: dict, errors: list[str],
                 *, in_loop: bool = False) -> None:
    kind = node.get("type")
    if kind not in _FIELDS:
        errors.append(f"{nid}.type: unsupported node type {kind!r}")
        return
    extra = set(node) - _FIELDS[kind]
    if extra:
        errors.append(f"{nid}: unsupported fields {sorted(extra)}")
    if in_loop and kind != "tool":
        errors.append(f"{nid}: loop body currently supports tool steps only")
        return
    if in_loop and "next" in node:
        errors.append(f"{nid}.next: loop body advances in list order")
    if kind == "exit":
        if node.get("route") not in ("success", "agent", "human"):
            errors.append(f"{nid}.route: success, agent or human required")
        return
    if kind == "decision":
        _check_condition(node.get("condition"), f"{nid}.condition", facts, available, errors)
    if kind == "loop":
        if not _positive(node.get("max_iterations"), 20):
            errors.append(f"{nid}.max_iterations: integer from 1 to 20 required")
        body = node.get("body")
        if not isinstance(body, list) or not 1 <= len(body) <= 16:
            errors.append(f"{nid}.body: 1 to 16 inline tool steps required")
        else:
            for i, step in enumerate(body):
                if not isinstance(step, dict):
                    errors.append(f"{nid}.body[{i}]: object required")
                else:
                    # Loop body cannot depend on a previous iteration's output.
                    _node_checks(f"{nid}.body[{i}]", step, flow, registry, set(), facts,
                                 errors, in_loop=True)
        _check_condition(node.get("until"), f"{nid}.until", facts, set(), errors)
    if kind == "approval":
        if not isinstance(node.get("prompt"), str) or not node["prompt"].strip():
            errors.append(f"{nid}.prompt: text required")
        if node.get("default") != "deny":
            errors.append(f"{nid}.default: deny required")
    if kind in ("tool", "model", "approval"):
        if not _positive(node.get("timeout_ms"), flow["limits"]["deadline_ms"]):
            errors.append(f"{nid}.timeout_ms: positive bounded deadline required")
    if kind == "tool":
        spec = registry.get(node.get("tool"))
        if spec is None:
            errors.append(f"{nid}.tool: unknown registry tool")
            return
        if spec.isolation == "inline":
            errors.append(f"{nid}.tool: inline adapter cannot enforce node timeout")
        if in_loop and spec.side_effect:
            errors.append(f"{nid}.tool: write tools in bounded loops are not proven safe")
        effect = "write" if spec.side_effect else "read"
        if node.get("effect") != effect:
            errors.append(f"{nid}.effect: must match registry declaration {effect}")
        arguments = node.get("arguments")
        if not isinstance(arguments, dict):
            errors.append(f"{nid}.arguments: mapping required")
        else:
            props = spec.input_schema.get("properties", {})
            for key in spec.input_schema.get("required", []):
                if key not in arguments:
                    errors.append(f"{nid}.arguments.{key}: required by registry")
            for key, value in arguments.items():
                if key not in props:
                    errors.append(f"{nid}.arguments.{key}: unknown argument")
                else:
                    _binding(value, props[key], f"{nid}.arguments.{key}", flow, registry,
                             available, errors)
        if spec.side_effect:
            if not spec.idempotent or spec.reconcile is None:
                errors.append(f"{nid}.tool: write adapter needs idempotency and reconciliation")
            _binding(node.get("idempotency_key"), {"type": "string"},
                     f"{nid}.idempotency_key", flow, registry, available, errors)
            if not isinstance(node.get("idempotency_key"), dict) or "ref" not in node["idempotency_key"]:
                errors.append(f"{nid}.idempotency_key: stable typed reference required")
            for field in ("receipt", "reconciliation"):
                if not isinstance(node.get(field), str) or not node[field].strip():
                    errors.append(f"{nid}.{field}: declared handler required")
        elif set(node) & {"idempotency_key", "receipt", "reconciliation", "compensation"}:
            errors.append(f"{nid}: write-only fields on read tool")
    if kind == "model":
        if not isinstance(node.get("prompt_version"), str) or not node["prompt_version"].strip():
            errors.append(f"{nid}.prompt_version: versioned prompt required")
        errors.extend(_schema_errors(node.get("input_schema"), f"{nid}.input_schema"))
        errors.extend(_schema_errors(node.get("output_schema"), f"{nid}.output_schema"))
        if not _positive(node.get("max_tokens"), flow["limits"]["max_model_tokens"]):
            errors.append(f"{nid}.max_tokens: positive bounded ceiling required")
        if not isinstance(node.get("validator"), str) or not node["validator"].strip():
            errors.append(f"{nid}.validator: output validator required")
        if not isinstance(node.get("inputs"), dict):
            errors.append(f"{nid}.inputs: mapping required")
        else:
            props = (node.get("input_schema") or {}).get("properties", {})
            for name in (node.get("input_schema") or {}).get("required", []):
                if name not in node["inputs"]:
                    errors.append(f"{nid}.inputs.{name}: required by input schema")
            for name, binding in node["inputs"].items():
                if not _ID.fullmatch(name):
                    errors.append(f"{nid}.inputs: invalid name {name!r}")
                if name not in props:
                    errors.append(f"{nid}.inputs.{name}: unknown input")
                else:
                    _binding(binding, props[name], f"{nid}.inputs.{name}", flow,
                             registry, available, errors)


def validate_flow(flow: dict, registry: Registry) -> dict:
    """Validate a candidate's structure. `valid` is not a promotion decision."""
    errors: list[str] = []
    if not isinstance(flow, dict):
        return {"valid": False, "errors": ["flow must be an object"]}
    missing = _TOP_FIELDS - set(flow)
    if missing:
        errors.append(f"missing fields {sorted(missing)}")
    extra = set(flow) - _TOP_FIELDS
    if extra:
        errors.append(f"unsupported fields {sorted(extra)}")
    if missing or extra:
        return {"valid": False, "errors": errors}
    if flow["schema_version"] != 2:
        errors.append("schema_version: must be 2")
    if not isinstance(flow["flow_id"], str) or not _ID.fullmatch(flow["flow_id"]):
        errors.append("flow_id: stable identifier required")
    if not _positive(flow["version"], 1_000_000):
        errors.append("version: positive integer required")
    for field in ("ask", "owner", "rule_digest"):
        if not isinstance(flow[field], str) or not flow[field].strip():
            errors.append(f"{field}: non-empty value required")
    if not isinstance(flow["lifecycle"], str) or flow["lifecycle"] not in _LIFECYCLE:
        errors.append("lifecycle: unsupported state")
    traces = flow["source_trace_ids"]
    if not isinstance(traces, list) or not traces or not all(isinstance(t, str) and t for t in traces):
        errors.append("source_trace_ids: non-empty trace IDs required")
    errors.extend(_schema_errors(flow["input_schema"], "input_schema"))
    sages = flow["sage_facts"]
    if not isinstance(sages, dict) or any(not isinstance(k, str) or not _ID.fullmatch(k) or v not in
                                          ("string", "number", "boolean")
                                          for k, v in sages.items()):
        errors.append("sage_facts: named primitive fact types required")
    limits = flow["limits"]
    if not isinstance(limits, dict) or set(limits) != {"deadline_ms", "max_model_tokens"} or any(
            not _positive(limits.get(k), 3_600_000) for k in ("deadline_ms", "max_model_tokens")):
        errors.append("limits: bounded deadline_ms and max_model_tokens required")
    nodes = flow["nodes"]
    if not isinstance(nodes, dict) or not 1 <= len(nodes) <= 64 or any(
            not isinstance(nid, str) or not _ID.fullmatch(nid) for nid in nodes):
        errors.append("nodes: 1 to 64 named nodes required")
    if errors:
        return {"valid": False, "errors": errors}
    if not isinstance(flow["start"], str) or flow["start"] not in nodes:
        errors.append("start: target missing")
        return {"valid": False, "errors": errors}
    facts = _fact_types(flow, registry)
    _check_condition(flow["preconditions"], "preconditions", facts,
                     set(), errors)
    if not isinstance(flow["approver"], (str, type(None))):
        errors.append("approver: name or null required")
    graph = {}
    for nid, node in nodes.items():
        if not isinstance(node, dict) or node.get("type") not in _FIELDS:
            errors.append(f"nodes.{nid}: valid node object required")
            continue
        edges = []
        for field in _EDGE_FIELDS[node["type"]]:
            target = node.get(field)
            if not isinstance(target, str) or target not in nodes:
                errors.append(f"nodes.{nid}.{field}: existing target required")
            else:
                edges.append((field, target))
        if node["type"] == "loop" and isinstance(node.get("body"), list):
            for i, step in enumerate(node["body"]):
                if not isinstance(step, dict):
                    continue
                target = step.get("on_error")
                if not isinstance(target, str) or target not in nodes:
                    errors.append(f"nodes.{nid}.body[{i}].on_error: existing target required")
                else:
                    edges.append((f"body_error_{i}", target))
        graph[nid] = edges
    if errors:
        return {"valid": False, "errors": errors}
    color, order = {}, []

    def walk(nid):
        if color.get(nid) == 1:
            errors.append(f"nodes.{nid}: unbounded back edge")
            return
        if color.get(nid) == 2:
            return
        color[nid] = 1
        for _, target in graph[nid]:
            walk(target)
        color[nid] = 2
        order.append(nid)

    walk(flow["start"])
    if set(color) != set(nodes):
        errors.append(f"unreachable nodes: {sorted(set(nodes) - set(color))}")
    if not any(node.get("type") == "exit" for node in nodes.values()):
        errors.append("graph: at least one exit required")
    if errors:
        return {"valid": False, "errors": errors}
    order.reverse()
    incoming = {flow["start"]: set()}
    for nid in order:
        available = incoming.get(nid, set())
        node = nodes[nid]
        _node_checks(nid, node, flow, registry, available, facts, errors)
        for field, target in graph[nid]:
            offered = available | ({nid} if node["type"] in ("tool", "model") and
                                   field == "next" else set())
            incoming[target] = (incoming[target] & offered if target in incoming
                                else set(offered))
    worst = {}
    for nid in reversed(order):
        node = nodes[nid]
        raw = node.get("max_tokens", 0) if node["type"] == "model" else 0
        own = raw if isinstance(raw, int) and not isinstance(raw, bool) else 0
        worst[nid] = own + max((worst[t] for _, t in graph[nid]), default=0)
    if worst[flow["start"]] > flow["limits"]["max_model_tokens"]:
        errors.append("limits.max_model_tokens: possible path exceeds total ceiling")
    # A candidate may be structurally valid but it is never verified for promotion here.
    if flow["lifecycle"] in ("canary", "live"):
        errors.append("lifecycle: this structural validator cannot certify live promotion")
    return {"valid": not errors, "errors": errors, "order": order,
            "promotion_ready": False}
