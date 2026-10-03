"""Workflow DSL v1: schema, static validator, template and draft-from-variant.

Node types: tool, model, branch, parallel, join, validate, wait_input, finish,
fallback. Arguments bind with typed reference objects only:
  {"ref": "input.<field>"} | {"ref": "input"} | {"ref": "nodes.<id>.output"} |
  {"ref": "facts.<name>"}  | {"value": <literal>}
No expression language exists, so nothing can evaluate arbitrary code.
Conditions are declarative: {fact, op, value} combined with all/any/not and
evaluated three-valued (true/false/unknown); an unknown fact never satisfies
a guard. Retries are bounded node policy, never back edges: any cycle in the
node graph is rejected.
"""
from __future__ import annotations

import copy
import hashlib
import json

import yaml

from . import conditions
from .conditions import CONDITION_OPS, FACTS  # noqa: F401 - re-exported
from .tools import Registry

SCHEMA_VERSION = 1
NODE_TYPES = ("tool", "model", "branch", "parallel", "join", "validate", "wait_input",
              "finish", "fallback")
INPUT_SCHEMAS = {
    "recommendation_request_v1": {
        "type": "object", "required": ["category", "budget"],
        "properties": {"category": {"type": "string"}, "budget": {"type": "number"},
                       "features": {"type": "array", "items": {"type": "string"}},
                       "customer_id": {"type": ["string", "null"]},
                       "text": {"type": ["string", "null"]}}}}
OUTPUT_SCHEMAS = ("recommendation_result_v1",)
PROMPTS = {"grounded_recommendation_v2": {"output_schema": "recommendation_result_v1",
                                          "contract": "selection only; text rendered by "
                                          "recommendation_renderer_v2"},
           "grounded_recommendation_v1": {"output_schema": "recommendation_result_v1",
                                          "contract": "compatibility: read as v2, model prose "
                                          "is discarded"}}
EVALUATORS = ("recommendation_correctness_v1",)
ADAPTERS = ("default_agent",)
MAX_NODES = 64
PARALLEL_BRANCH_TYPES = ("tool", "model")
DESCRIPTOR_VERSION = "wfcap/1"
CLARIFICATION_EXPIRY_BOUNDS = (60, 7 * 86400)
LIMIT_FIELDS = {"deadline_ms": 1, "max_model_calls": 1, "max_tool_attempts": 1,
                "max_fallbacks": 0}
WORKFLOW_FIELDS = ("schema_version", "id", "version", "name", "family", "input_schema",
                   "output_schema", "compatibility", "eligibility", "limits", "start", "nodes",
                   "unresolved", "source", "description")
#: field -> editor kind; the console renders forms from this table and the
#: validator flags any other key as an unsupported (preserved) field.
NODE_FIELDS = {
    "tool": {"tool": "tool", "arguments": "arguments", "retry": "retry",
             "timeout_ms": "timeout", "next": "target", "on_error": "target!"},
    "model": {"prompt_version": "prompt", "output_schema": "output_schema", "inputs": "bindings",
              "timeout_ms": "timeout", "next": "target", "on_error": "target!"},
    "branch": {"condition": "condition", "on_true": "target!", "on_false": "target!",
               "on_unknown": "target!"},
    "parallel": {"branches": "branches", "join": "join"},
    "join": {"requires": "requires", "next": "target!"},
    "validate": {"evaluator": "evaluator", "input": "ref", "on_pass": "target!",
                 "on_fail": "target!"},
    "wait_input": {"fields": "input_fields", "prompt": "text", "resume": "target!"},
    "finish": {"result": "ref"},
    "fallback": {"adapter": "adapter", "reason": "text", "transfer_completed_results": "bool"},
}
NODE_HELP = {
    "tool": "Calls one registry tool with typed arguments. Retries are bounded node policy "
            "(0-2) and never apply to side-effecting tools.",
    "model": "Calls a versioned prompt; output must match the output schema.",
    "branch": "Three-valued condition over entry facts: true, false and unknown each need a "
              "destination.",
    "parallel": "Runs independent tool/model branches together; they continue only through the "
                "join.",
    "join": "Waits for exactly the parallel branches; their outputs become available after it.",
    "validate": "Runs a registered evaluator. Anything other than pass follows on_fail.",
    "wait_input": "Pauses the task and asks for input fields; the same task resumes at the "
                  "resume node or expires.",
    "finish": "Ends the workflow with the bound result.",
    "fallback": "Hands the task to the baseline agent with remaining budget; completed results "
                "transfer only when allowed.",
}

TEMPLATE_YAML = """\
schema_version: 1
id: recommend_from_catalog
version: 1
name: Grounded catalog recommendation
family: {id: product_recommendation, version: 1}
input_schema: recommendation_request_v1
output_schema: recommendation_result_v1
compatibility:
  tool_schema_version: demo_catalog_v1
eligibility:
  all:
    - {fact: budget_known, op: eq, value: true}
    - {fact: category_known, op: eq, value: true}
    - {fact: preferences_available, op: eq, value: true}
limits:
  deadline_ms: 15000
  max_model_calls: 4
  max_tool_attempts: 8
  max_fallbacks: 1
start: gather
nodes:
  gather:
    type: parallel
    branches: [catalog, preferences]
    join: gathered
  catalog:
    type: tool
    tool: search_catalog
    arguments:
      category: {ref: input.category}
      max_price: {ref: input.budget}
    retry: {max: 1}
    on_error: fallback
  preferences:
    type: tool
    tool: get_preferences
    arguments:
      customer_id: {ref: input.customer_id}
    on_error: fallback
  gathered:
    type: join
    requires: [catalog, preferences]
    next: rank
  rank:
    type: tool
    tool: rank_candidates
    arguments:
      request: {ref: input}
      products: {ref: nodes.catalog.output}
      preferences: {ref: nodes.preferences.output}
    next: compose
    on_error: fallback
  compose:
    type: model
    prompt_version: grounded_recommendation_v2
    output_schema: recommendation_result_v1
    inputs:
      request: {ref: input}
      products: {ref: nodes.rank.output}
      preferences: {ref: nodes.preferences.output}
    next: check
    on_error: fallback
  check:
    type: validate
    evaluator: recommendation_correctness_v1
    input: {ref: nodes.compose.output}
    on_pass: finish
    on_fail: fallback
  finish:
    type: finish
    result: {ref: nodes.compose.output}
  fallback:
    type: fallback
    adapter: default_agent
    transfer_completed_results: true
"""


def template() -> dict:
    return yaml.safe_load(TEMPLATE_YAML)


def content_hash(defn: dict) -> str:
    body = {k: v for k, v in defn.items() if k not in ("version",)}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


def parse(text_or_obj) -> dict:
    if isinstance(text_or_obj, dict):
        return copy.deepcopy(text_or_obj)
    try:
        obj = yaml.safe_load(text_or_obj)
    except yaml.YAMLError as e:
        raise ValueError(f"YAML parse error: {e}") from None
    if not isinstance(obj, dict):
        raise ValueError("workflow definition must be a mapping")
    return obj


def _err(errs, node, field, msg):
    errs.append({"node": node, "field": field, "message": msg})


def _refs(obj):
    if isinstance(obj, dict):
        if set(obj) == {"ref"}:
            yield obj["ref"]
        else:
            for v in obj.values():
                yield from _refs(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _refs(v)


def check_condition(cond, errs, node="eligibility", field="eligibility") -> None:
    for f, msg in conditions.problems(cond, field):
        _err(errs, node, f, msg)


def evaluate_condition(cond: dict, facts: dict):
    """Three-valued: True, False or None (unknown). Unknown never satisfies a guard."""
    return conditions.evaluate(cond, facts)


def targets(node: dict) -> list[tuple[str, str]]:
    out = []
    for f in ("next", "on_error", "on_pass", "on_fail", "on_true", "on_false", "on_unknown",
              "resume", "join"):
        if node.get(f):
            out.append((f, node[f]))
    for b in node.get("branches") or []:
        out.append(("branches", b))
    return out


def validate(defn: dict, registry: Registry) -> dict:
    """Static validation. Returns {valid, errors[{node, field, message}], warnings, order}."""
    errs: list[dict] = []
    warns: list[dict] = []
    if defn.get("schema_version") != SCHEMA_VERSION:
        _err(errs, None, "schema_version", f"must be {SCHEMA_VERSION}")
    for f in ("id", "version", "family", "input_schema", "output_schema", "start", "nodes",
              "limits", "eligibility", "compatibility"):
        if f not in defn:
            _err(errs, None, f, "required")
    if errs:
        return {"valid": False, "errors": errs, "warnings": warns}
    if not isinstance(defn["version"], int) or defn["version"] < 1:
        _err(errs, None, "version", "positive integer required")
    fam = defn["family"]
    if not isinstance(fam, dict) or not fam.get("id") or not isinstance(fam.get("version"), int):
        _err(errs, None, "family", "{id, version} required")
    if defn["input_schema"] not in INPUT_SCHEMAS:
        _err(errs, None, "input_schema", f"unknown schema {defn['input_schema']!r}")
    if defn["output_schema"] not in OUTPUT_SCHEMAS:
        _err(errs, None, "output_schema", f"unknown schema {defn['output_schema']!r}")
    tv = (defn.get("compatibility") or {}).get("tool_schema_version")
    if tv != registry.version:
        _err(errs, None, "compatibility.tool_schema_version",
             f"{tv!r} is not the deployed tool schema {registry.version!r}")
    check_condition(defn["eligibility"], errs)
    lim = defn["limits"] or {}
    for f in ("deadline_ms", "max_model_calls", "max_tool_attempts", "max_fallbacks"):
        v = lim.get(f)
        if not isinstance(v, int) or v < (0 if f == "max_fallbacks" else 1):
            _err(errs, None, f"limits.{f}", "bounded non-negative integer required")
    if "clarification_expiry_s" in lim:
        v, (lo, hi) = lim["clarification_expiry_s"], CLARIFICATION_EXPIRY_BOUNDS
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            _err(errs, None, "limits.clarification_expiry_s", f"integer from {lo} to {hi}")
    for k in defn:
        if k not in WORKFLOW_FIELDS:
            warns.append({"node": None, "field": k, "message": f"{k!r} is not a workflow field; "
                          "it is preserved but has no effect"})
    for u in defn.get("unresolved") or []:
        _err(errs, u.get("node"), u.get("field", "unresolved"),
             f"unresolved requirement: {u.get('message')}")
    nodes = defn["nodes"]
    if not isinstance(nodes, dict) or not nodes:
        _err(errs, None, "nodes", "non-empty mapping required")
        return {"valid": False, "errors": errs, "warnings": warns}
    if len(nodes) > MAX_NODES:
        _err(errs, None, "nodes", f"at most {MAX_NODES} nodes")
    if defn["start"] not in nodes:
        _err(errs, None, "start", f"start node {defn['start']!r} does not exist")
    input_props = set((INPUT_SCHEMAS.get(defn["input_schema"]) or {}).get("properties", {}))
    for nid, n in nodes.items():
        if not isinstance(n, dict):
            _err(errs, nid, "type", "node must be a mapping")
            continue
        t = n.get("type")
        if t not in NODE_TYPES:
            _err(errs, nid, "type", f"unknown node type {t!r}")
            continue
        for f, tgt in targets(n):
            if tgt not in nodes:
                _err(errs, nid, f, f"target {tgt!r} does not exist")
        for k in n:
            if k != "type" and k not in NODE_FIELDS[t]:
                warns.append({"node": nid, "field": k, "message": f"{k!r} is not a {t} field; "
                              "it is preserved but has no effect"})
        for r in _refs(n):
            _check_ref(r, nid, nodes, input_props, errs)
        if "timeout_ms" in n:
            tm = n["timeout_ms"]
            if t not in ("tool", "model"):
                _err(errs, nid, "timeout_ms", "only tool and model nodes take a timeout")
            elif not isinstance(tm, int) or isinstance(tm, bool) or tm < 1 or \
                    tm > (defn["limits"] or {}).get("deadline_ms", 0):
                _err(errs, nid, "timeout_ms", "positive integer no larger than "
                     "limits.deadline_ms")
        if t == "tool":
            spec = registry.get(n.get("tool"))
            if spec is None:
                _err(errs, nid, "tool", f"unknown tool {n.get('tool')!r}")
            else:
                args = n.get("arguments") or {}
                for req in spec.input_schema.get("required", []):
                    if req not in args:
                        _err(errs, nid, f"arguments.{req}", f"required by {spec.name}")
                for k, v in args.items():
                    if k not in spec.input_schema.get("properties", {}):
                        _err(errs, nid, f"arguments.{k}", f"{spec.name} has no argument {k!r}")
                    if not (isinstance(v, dict) and (set(v) == {"ref"} or set(v) == {"value"})):
                        _err(errs, nid, f"arguments.{k}", "use {ref: ...} or {value: ...}")
                retry = (n.get("retry") or {}).get("max", 0)
                if not isinstance(retry, int) or retry < 0 or retry > 2:
                    _err(errs, nid, "retry.max", "must be 0, 1 or 2")
                if spec.side_effect and retry:
                    _err(errs, nid, "retry.max", "side-effecting tools are never auto-retried")
            if not n.get("on_error"):
                _err(errs, nid, "on_error", "tool nodes must declare an error handler")
        elif t == "model":
            if n.get("prompt_version") not in PROMPTS:
                _err(errs, nid, "prompt_version", f"unknown prompt {n.get('prompt_version')!r}")
            if n.get("output_schema") not in OUTPUT_SCHEMAS:
                _err(errs, nid, "output_schema", "unknown output schema")
            in_parallel = any(nid in (m.get("branches") or []) for m in nodes.values()
                              if isinstance(m, dict))
            for f in (("on_error",) if in_parallel else ("next", "on_error")):
                if not n.get(f):
                    _err(errs, nid, f, "required")
        elif t == "parallel":
            br = n.get("branches") or []
            if len(br) < 2:
                _err(errs, nid, "branches", "parallel needs at least two branches")
            j = nodes.get(n.get("join") or "")
            if not j or j.get("type") != "join":
                _err(errs, nid, "join", "must name a join node")
            elif sorted(j.get("requires") or []) != sorted(br):
                _err(errs, n.get("join"), "requires", "must list exactly the parallel branches")
            writers: dict[str, str] = {}
            for b in br:
                bn = nodes.get(b) or {}
                if bn.get("type") not in PARALLEL_BRANCH_TYPES:
                    _err(errs, b, "type", "parallel branches must be tool or model nodes")
                    continue
                if bn.get("next"):
                    _err(errs, b, "next", "a parallel branch continues only through its join")
                for r in _refs(bn.get("inputs") or {}):
                    dep = r.split(".")[1] if r.startswith("nodes.") else None
                    if dep in br:
                        _err(errs, b, "inputs", f"depends on sibling branch {dep}: use a "
                             f"sequential step instead")
                if bn.get("type") == "model":
                    continue
                spec = registry.get(bn.get("tool"))
                if spec and spec.side_effect:
                    for w in spec.writes or ("unknown",):
                        if w in writers:
                            _err(errs, b, "tool", f"conflicting parallel writers of {w!r}: "
                                 f"{writers[w]} and {b}")
                        writers[w] = b
                    if not spec.idempotent:
                        _err(errs, b, "tool", "non-idempotent side effects cannot run in "
                             "parallel")
                if spec:
                    for r in _refs(bn.get("arguments") or {}):
                        dep = r.split(".")[1] if r.startswith("nodes.") else None
                        if dep in br:
                            _err(errs, b, "arguments", f"depends on sibling branch {dep}: use a "
                                 f"sequential step instead")
        elif t == "join":
            if not n.get("next"):
                _err(errs, nid, "next", "required")
        elif t == "branch":
            check_condition(n.get("condition"), errs, nid, "condition")
            for f in ("on_true", "on_false", "on_unknown"):
                if not n.get(f):
                    _err(errs, nid, f, "required (three-valued branch)")
        elif t == "validate":
            if n.get("evaluator") not in EVALUATORS:
                _err(errs, nid, "evaluator", f"unknown evaluator {n.get('evaluator')!r}")
            for f in ("input", "on_pass", "on_fail"):
                if not n.get(f):
                    _err(errs, nid, f, "required")
        elif t == "wait_input":
            if not n.get("fields") or not n.get("resume"):
                _err(errs, nid, "fields", "wait_input needs fields and a resume node")
            for f in n.get("fields") or []:
                if f not in input_props:
                    _err(errs, nid, "fields", f"{f!r} is not a field of {defn['input_schema']}")
            if "prompt" in n and not isinstance(n["prompt"], str):
                _err(errs, nid, "prompt", "text required")
        elif t == "finish":
            if "result" not in n:
                _err(errs, nid, "result", "required")
        elif t == "fallback":
            if n.get("adapter") not in ADAPTERS:
                _err(errs, nid, "adapter", f"unknown adapter {n.get('adapter')!r}")
    order = []
    if not errs:
        order = _graph_checks(defn, errs)
    return {"valid": not errs, "errors": errs, "warnings": warns, "order": order}


def _check_ref(r, nid, nodes, input_props, errs):
    if not isinstance(r, str):
        _err(errs, nid, "ref", "reference must be a string")
        return
    parts = r.split(".")
    if parts[0] == "input":
        if len(parts) > 1 and parts[1] not in input_props:
            _err(errs, nid, "ref", f"{r}: input has no field {parts[1]!r}")
    elif parts[0] == "nodes":
        if len(parts) != 3 or parts[2] != "output" or parts[1] not in nodes:
            _err(errs, nid, "ref", f"{r}: unresolved node reference")
    elif parts[0] == "facts":
        if len(parts) != 2 or parts[1] not in FACTS:
            _err(errs, nid, "ref", f"{r}: unknown fact")
    else:
        _err(errs, nid, "ref", f"{r}: references must start with input, nodes or facts")


def _graph_checks(defn, errs) -> list[str]:
    nodes = defn["nodes"]
    adj = {nid: [t for f, t in targets(n) if f != "join"] + ([n["join"]] if n.get("join") else [])
           for nid, n in nodes.items()}
    color: dict[str, int] = {}
    order: list[str] = []

    def dfs(u, stack):
        color[u] = 1
        for v in adj.get(u, []):
            if color.get(v) == 1:
                _err(errs, u, "next", f"cycle {' -> '.join(stack + [u, v])}: retries must be "
                     f"node policy, not back edges")
            elif color.get(v) is None:
                dfs(v, stack + [u])
        color[u] = 2
        order.append(u)
    dfs(defn["start"], [])
    for nid in nodes:
        if nid not in color:
            errs.append({"node": nid, "field": None, "message": "unreachable from start"})
    exits = {nid for nid, n in nodes.items() if n.get("type") in ("finish", "fallback",
                                                                  "wait_input")}
    if not exits:
        _err(errs, None, "nodes", "no exit: add a finish or fallback node")
    for nid, n in nodes.items():
        if n.get("type") in ("finish", "fallback", "wait_input") or n.get("type") == "parallel":
            continue
        if not adj.get(nid) and nid not in exits:
            branch_of = any(nid in (m.get("branches") or []) for m in nodes.values())
            if not branch_of:
                _err(errs, nid, "next", "dead end: no exit from this node")
    order.reverse()
    if not errs:
        _availability(defn, order, errs)
    return order


def _gives(nid: str, n: dict, edge: str) -> set:
    """Outputs guaranteed available after leaving `nid` along `edge`."""
    if n.get("type") in ("tool", "model") and edge == "next":
        return {nid}
    if n.get("type") == "join" and edge == "next":
        return set(n.get("requires") or [])
    return set()


def _availability(defn: dict, order: list[str], errs: list) -> None:
    """A `nodes.X.output` reference must be available on every path to its node.

    Success edges (`next`) make a tool/model output available, a join makes its
    required branches available, error/fail/branch edges add nothing, and a
    parallel branch sees what its parallel node sees."""
    nodes = defn["nodes"]
    preds: dict[str, list[tuple[str, set]]] = {nid: [] for nid in nodes}
    for nid, n in nodes.items():
        for f, tgt in targets(n):
            if f == "join":
                continue
            preds[tgt].append((nid, _gives(nid, n, f)))
    avail: dict[str, set | None] = {nid: None for nid in nodes}
    avail[defn["start"]] = set()
    for nid in order:
        if nid != defn["start"]:
            sets = [avail[p] | g for p, g in preds[nid] if avail.get(p) is not None]
            if nid in [j for m in nodes.values() if m.get("type") == "parallel"
                       for j in [m.get("join")]]:
                par = [p for p, m in nodes.items() if m.get("join") == nid]
                sets = [(avail[p] or set()) | set(nodes[p].get("branches") or [])
                        for p in par if avail.get(p) is not None]
            avail[nid] = set.intersection(*sets) if sets else set()
        for r in _refs(nodes[nid]):
            if r.startswith("nodes."):
                dep = r.split(".")[1]
                if dep not in (avail[nid] or set()):
                    _err(errs, nid, "ref", f"{r}: {dep} has not definitely succeeded on "
                         f"every path to {nid}")


def node_ref_deps(node: dict) -> list[str]:
    return sorted({r.split(".")[1] for r in _refs(node) if r.startswith("nodes.")})


def descriptor(registry: Registry) -> dict:
    """Editor capabilities from the same tables the validator and runtime use."""
    return {"version": DESCRIPTOR_VERSION, "schema_version": SCHEMA_VERSION,
            "node_types": [{"type": t, "fields": [{"name": k, "kind": v.rstrip("!"),
                                                   "required": v.endswith("!")}
                                                  for k, v in NODE_FIELDS[t].items()],
                            "help": NODE_HELP[t]} for t in NODE_TYPES],
            "tools": registry.public(), "tool_schema_version": registry.version,
            "input_schemas": INPUT_SCHEMAS, "output_schemas": list(OUTPUT_SCHEMAS),
            "prompts": [{"version": k, **v} for k, v in PROMPTS.items()],
            "evaluators": [{"version": e, "outcomes": ["pass", "fail"],
                            "unknown": "anything other than pass follows on_fail"}
                           for e in EVALUATORS],
            "adapters": [{"name": a, "budget": "inherits the remaining task budget"}
                         for a in ADAPTERS],
            "conditions": conditions.descriptor(),
            "references": ["input", "input.<field>", "nodes.<id>.output", "facts.<name>"],
            "limits": {"fields": LIMIT_FIELDS,
                       "clarification_expiry_s": list(CLARIFICATION_EXPIRY_BOUNDS)},
            "retry_max": [0, 1, 2], "max_nodes": MAX_NODES,
            "parallel_branch_types": list(PARALLEL_BRANCH_TYPES)}


def available_refs(defn: dict) -> dict:
    """Per node: references guaranteed available there (input, facts, and outputs
    of nodes that definitely succeeded on every path). Best effort on drafts."""
    nodes = defn.get("nodes") if isinstance(defn.get("nodes"), dict) else {}
    props = sorted((INPUT_SCHEMAS.get(defn.get("input_schema")) or {}).get("properties", {}))
    base = ["input"] + [f"input.{p}" for p in props] + [f"facts.{f}" for f in FACTS]
    start = defn.get("start")
    if start not in nodes:
        return {nid: base for nid in nodes}
    preds: dict[str, list[tuple[str, set]]] = {nid: [] for nid in nodes}
    for nid, n in nodes.items():
        if not isinstance(n, dict):
            continue
        for f, tgt in targets(n):
            if f != "join" and tgt in preds:
                preds[tgt].append((nid, _gives(nid, n, f)))
    joins = {n.get("join"): p for p, n in nodes.items()
             if isinstance(n, dict) and n.get("type") == "parallel"}
    avail: dict[str, set | None] = {nid: None for nid in nodes}
    avail[start] = set()
    for _ in range(len(nodes) + 1):
        changed = False
        for nid in nodes:
            if nid == start:
                continue
            if nid in joins:
                p = joins[nid]
                sets = [(avail[p] or set()) | set(nodes[p].get("branches") or [])] \
                    if avail.get(p) is not None else []
            else:
                sets = [avail[p] | g for p, g in preds[nid] if avail.get(p) is not None]
            new = set.intersection(*sets) if sets else None
            if new != avail[nid]:
                avail[nid], changed = new, True
        if not changed:
            break
    return {nid: base + [f"nodes.{d}.output" for d in sorted(avail[nid] or ())]
            for nid in nodes}


def impact(defn: dict, node_id: str) -> list[dict]:
    """Every place that names `node_id`: targets, branch/join lists, start and references."""
    out = []
    if defn.get("start") == node_id:
        out.append({"node": None, "field": "start"})
    for nid, n in (defn.get("nodes") or {}).items():
        if not isinstance(n, dict) or nid == node_id:
            continue
        for f, tgt in targets(n):
            if tgt == node_id:
                out.append({"node": nid, "field": f})
        if node_id in (n.get("requires") or []):
            out.append({"node": nid, "field": "requires"})
        for r in _refs(n):
            if isinstance(r, str) and r == f"nodes.{node_id}.output":
                out.append({"node": nid, "field": "ref", "ref": r})
    return out


def draft_from_variant(variant: dict, family_id: str, family_version: int,
                       registry: Registry) -> dict:
    """Pre-populate a draft from an observed variant. Never invents bindings.

    Observed tool nodes become tool nodes with empty arguments; every required
    argument, the eligibility guard, success criteria and any concurrency are
    listed as unresolved, so the draft cannot validate until a person fills them.
    """
    struct = variant.get("structure") or {}
    tools = [n.split(":", 1)[1].split("|")[0] for n in struct.get("nodes", [])
             if n.startswith("tool:")]
    seen, ordered = set(), []
    for t in tools:
        if t not in seen:
            seen.add(t)
            ordered.append(t)
    nodes: dict = {}
    unresolved = [{"node": None, "field": "eligibility",
                   "message": "entry facts required for eligibility were not inferred"},
                  {"node": None, "field": "success_criteria",
                   "message": "confirm the evaluator; observed outcomes are not criteria"}]
    prev = None
    for i, t in enumerate(ordered):
        nid = f"step_{i + 1}_{t}"
        spec = registry.get(t)
        nodes[nid] = {"type": "tool", "tool": t, "arguments": {}, "on_error": "fallback"}
        if spec:
            for req in spec.input_schema.get("required", []):
                unresolved.append({"node": nid, "field": f"arguments.{req}",
                                   "message": f"binding for {req} was not observed as a typed "
                                              f"reference"})
        else:
            unresolved.append({"node": nid, "field": "tool",
                               "message": f"{t} is not in the deployed tool registry"})
        if prev:
            nodes[prev]["next"] = nid
        prev = nid
    nodes["compose"] = {"type": "model", "prompt_version": "grounded_recommendation_v2",
                        "output_schema": "recommendation_result_v1", "inputs": {},
                        "next": "check", "on_error": "fallback"}
    if prev:
        nodes[prev]["next"] = "compose"
    nodes["check"] = {"type": "validate", "evaluator": "recommendation_correctness_v1",
                      "input": {"ref": "nodes.compose.output"}, "on_pass": "finish",
                      "on_fail": "fallback"}
    nodes["finish"] = {"type": "finish", "result": {"ref": "nodes.compose.output"}}
    nodes["fallback"] = {"type": "fallback", "adapter": "default_agent",
                         "transfer_completed_results": True}
    unresolved.append({"node": "compose", "field": "inputs",
                       "message": "choose which step outputs the model receives"})
    if any(g for g in struct.get("nodes", []) if "fan=concurrent" in g or "fan=serial" in g):
        unresolved.append({"node": None, "field": "parallel",
                           "message": "the variant dispatched tools together; safe concurrency "
                                      "needs declared independence, not observed overlap"})
    return {"schema_version": 1, "id": f"draft_{variant['variant_id'][5:13]}", "version": 1,
            "name": f"Draft from {variant['variant_id']}",
            "family": {"id": family_id, "version": family_version},
            "input_schema": "recommendation_request_v1",
            "output_schema": "recommendation_result_v1",
            "compatibility": {"tool_schema_version": registry.version},
            "eligibility": {"all": [{"fact": "category_known", "op": "eq", "value": True}]},
            "limits": {"deadline_ms": 15000, "max_model_calls": 4, "max_tool_attempts": 8,
                       "max_fallbacks": 1},
            "start": next(iter(nodes)), "nodes": nodes, "unresolved": unresolved,
            "source": {"variant_id": variant["variant_id"],
                       "structure": struct.get("edges", [])[:40]}}


def to_yaml(defn: dict) -> str:
    return yaml.safe_dump(defn, sort_keys=False, default_flow_style=None, width=100)
