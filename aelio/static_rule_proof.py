"""Fail-closed rule proof for the serial subset of the existing workflow DSL.

This is a first static verifier, not a promotion certificate. It enumerates all
branches and error exits of a validated acyclic graph. Dynamic value/freshness
rules and parallel nodes remain unproven until they have sound abstractions.
"""
from __future__ import annotations

from .constraints import Rule, check_case
from .events import Case
from .tools import Registry
from .workflows import targets, validate

MAX_PATHS = 10_000


def _unsupported(rule: Rule) -> str | None:
    if rule.type == "precedence":
        if set(rule.params) - {"require", "before"}:
            return "resource, success and age predicates need a richer proof"
    elif rule.type == "prohibition":
        if set(rule.params) - {"never", "after"}:
            return "additional prohibition predicates need a richer proof"
    elif rule.type == "cost":
        if set(rule.params) != {"max_tool_repeats"}:
            return "token and combined cost limits need a richer proof"
    else:
        return f"{rule.type} rules need a richer proof"
    return None


def prove(defn: dict, registry: Registry, rules: list[Rule],
          max_paths: int = MAX_PATHS) -> dict:
    """Prove supported rules on every possible serial path, or return unproven.

    A tool is included on both success and error edges because an error may
    occur after its side effect. An agent fallback is an exit from the flow;
    subsequent agent actions still require the runtime gate.
    """
    result = {"verified": False, "paths_checked": 0, "violations": [],
              "unproven": [], "scope": "serial workflow paths; runtime gate still required"}
    structural = validate(defn, registry)
    if not structural["valid"]:
        result["unproven"].append("workflow DSL validation failed")
        return result
    if not rules:
        result["unproven"].append("no declared rules")
        return result
    for rule in rules:
        why = _unsupported(rule)
        if why:
            result["unproven"].append({"rule_id": rule.id, "reason": why})
    if result["unproven"]:
        return result
    if not isinstance(max_paths, int) or isinstance(max_paths, bool) or max_paths < 1:
        result["unproven"].append("max_paths must be a positive integer")
        return result

    nodes = defn["nodes"]
    stack = [(defn["start"], (), ())]  # node, ordered tools, visited nodes
    while stack:
        nid, path, visited = stack.pop()
        if nid in visited:
            result["unproven"].append("cycle encountered")
            return result
        node = nodes[nid]
        if node["type"] == "parallel":
            result["unproven"].append("parallel execution order is not proven")
            return result
        if node["type"] == "tool":
            path += (node["tool"],)
        if node["type"] in ("finish", "fallback"):
            result["paths_checked"] += 1
            if result["paths_checked"] > max_paths:
                result["unproven"].append(f"path count exceeds {max_paths}")
                return result
            case = Case(f"path-{result['paths_checked']}", path, path)
            for rule in rules:
                if check_case(rule, case) is False:
                    result["violations"].append({"rule_id": rule.id, "exit": nid,
                                                  "path": list(path)})
            continue
        edges = targets(node)
        if not edges:
            result["unproven"].append(f"node {nid} has no exit")
            return result
        for _, target in edges:
            stack.append((target, path, visited + (nid,)))
    result["verified"] = result["paths_checked"] > 0 and not result["violations"]
    return result
