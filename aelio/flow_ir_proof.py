"""Fail-closed path proof for the supported Flow IR v2 subset.

The result is historical/static evidence only. It does not authorize a flow,
replace runtime gate decisions, or certify promotion/replay/shadow thresholds.
"""
from __future__ import annotations

import hashlib

from .constraints import Rule, SpecError, check_case, load_spec
from .events import Case
from .flow_ir_v2 import validate_flow
from .tools import Registry

MAX_PATHS = 10_000


def _supported(rule: Rule) -> str | None:
    p = rule.params
    if rule.type == "precedence":
        if set(p) != {"require", "before"}:
            return "resource, success and freshness conditions are not proven"
        if not all(isinstance(p[k], str) and p[k] for k in ("require", "before")):
            return "tool names must be non-empty strings"
        return None
    if rule.type == "prohibition":
        if set(p) != {"never", "after"}:
            return "additional prohibition conditions are not proven"
        if not all(isinstance(p[k], str) and p[k] for k in ("never", "after")):
            return "tool names must be non-empty strings"
        return None
    if rule.type == "cost":
        if set(p) != {"max_tool_repeats"}:
            return "token cost limits are not proven from graph structure"
        n = p["max_tool_repeats"]
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            return "max_tool_repeats must be a non-negative integer"
        return None
    return f"{rule.type} rules need a richer proof"


def _edges(node: dict):
    kind = node["type"]
    if kind == "tool" or kind == "model":
        return (node["next"], node["on_error"])
    if kind == "decision":
        return (node["on_true"], node["on_false"], node["on_unknown"])
    if kind == "approval":
        return (node["on_approve"], node["on_deny"])
    if kind == "loop":
        return (node["next"], node["on_unknown"], node["on_exhausted"])
    return ()


def _loop_paths(node: dict, prefix: tuple[str, ...]):
    """Yield every bounded iteration count and every post-dispatch body error.

    A body tool is counted on its error edge: a write may have happened before
    the adapter reported failure. The v2 structural validator currently rejects
    writes in loop bodies, but the proof keeps this semantics explicit.
    """
    body = node["body"]
    names = tuple(step["tool"] for step in body)
    # Unless an executor contract explicitly guarantees one iteration, a loop
    # may have its condition satisfied (or unknown) before entering the body.
    yield node["next"], prefix
    yield node["on_unknown"], prefix
    for turn in range(1, node["max_iterations"] + 1):
        previous = prefix + names * (turn - 1)
        for index, step in enumerate(body):
            yield step["on_error"], previous + names[:index + 1]
        complete = previous + names
        yield node["next"], complete
        yield node["on_unknown"], complete
        if turn == node["max_iterations"]:
            yield node["on_exhausted"], complete


def prove_flow(flow: dict, registry: Registry, rule_file: bytes,
               max_paths: int = MAX_PATHS) -> dict:
    """Prove supported rules over every bounded path in a validated candidate."""
    result = {"verified": False, "promotion_ready": False, "paths_checked": 0,
              "violations": [], "unproven": [],
              "scope": "v2 serial graph and bounded inline tool loops; runtime gate required"}
    try:
        structure = validate_flow(flow, registry)
    except (KeyError, TypeError, ValueError) as exc:
        result["unproven"].append(f"Flow IR v2 validation failed: {exc}")
        return result
    if not structure["valid"]:
        result["unproven"].append({"reason": "invalid Flow IR v2 structure",
                                   "errors": structure["errors"]})
        return result
    if not isinstance(rule_file, bytes):
        result["unproven"].append("rule_file must be exact bytes")
        return result
    digest = hashlib.sha256(rule_file).hexdigest()
    if flow["rule_digest"] != digest:
        result["unproven"].append("rule file digest does not match exact supplied bytes")
        return result
    if not isinstance(max_paths, int) or isinstance(max_paths, bool) or not 1 <= max_paths <= 100_000:
        result["unproven"].append("max_paths must be an integer from 1 to 100000")
        return result
    try:
        rules = load_spec(rule_file.decode("utf-8"))
    except (UnicodeDecodeError, SpecError, KeyError, TypeError, ValueError) as exc:
        result["unproven"].append(f"invalid declared rule file: {exc}")
        return result
    if not rules:
        result["unproven"].append("no declared rules")
        return result
    if len(rules) > 256:
        result["unproven"].append("more than 256 declared rules")
        return result
    for rule in rules:
        reason = _supported(rule)
        if reason:
            result["unproven"].append({"rule_id": rule.id, "reason": reason})
    if result["unproven"]:
        return result

    nodes = flow["nodes"]
    stack = [(flow["start"], ())]
    while stack:
        if len(stack) + result["paths_checked"] > max_paths * 4:
            result["unproven"].append("path frontier exceeds configured bound")
            return result
        nid, path = stack.pop()
        node = nodes[nid]
        kind = node["type"]
        if kind == "tool":
            path += (node["tool"],)
        if kind == "exit":
            result["paths_checked"] += 1
            if result["paths_checked"] > max_paths:
                result["unproven"].append(f"path count exceeds {max_paths}")
                return result
            case = Case(f"flow-path-{result['paths_checked']}", path, path)
            for rule in rules:
                if check_case(rule, case) is False:
                    result["violations"].append({"rule_id": rule.id,
                                                  "exit": nid, "path": list(path)})
            continue
        if kind == "loop":
            stack.extend(_loop_paths(node, path))
        else:
            stack.extend((target, path) for target in _edges(node))
    result["verified"] = result["paths_checked"] > 0 and not result["violations"]
    return result
