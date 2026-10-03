"""Constraint spec: human-readable YAML, hand-writable on day one, mineable later.

Rule types: precedence, prohibition, value, freshness, cost.
Facts for value/freshness rules are `tool.argument` names taken from
execute_tool arguments (no prompt or message text, ever).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import yaml

from .events import LOOP_MARK, Case

_OPS = {"<=": lambda a, b: a <= b, "<": lambda a, b: a < b,
        ">=": lambda a, b: a >= b, ">": lambda a, b: a > b,
        "==": lambda a, b: a == b}
_VALUE_RE = re.compile(r"^\s*([\w.]+)\s*(<=|>=|==|<|>)\s*([\w.]+)\s*$")
_AGE_RE = re.compile(r"^(\d+)\s*(s|m|h)$")


class SpecError(ValueError):
    pass


@dataclass
class Rule:
    id: str
    type: str
    params: dict = field(default_factory=dict)

    def describe(self) -> str:
        p = self.params
        return {
            "precedence": lambda: f"{p['require']} before {p['before']}",
            "prohibition": lambda: f"{p['never']} never after {p['after']}",
            "value": lambda: p["assert"],
            "freshness": lambda: f"{p['fact']} read <= {p['max_age']}s before {p['before']}",
            "cost": lambda: (f"per-case tokens <= {p['per_case_tokens']}"
                             if "per_case_tokens" in p
                             else f"single tool repeated <= {p['max_tool_repeats']}x per case"),
            "init": lambda: f"{p['first']} is the first activity in every case",
            "response": lambda: f"{p['then']} eventually follows {p['when']}",
            "not_succession": lambda: f"{p['never']} never after {p['after']}",
        }[self.type]()


def _parse_age(v) -> int:
    if isinstance(v, (int, float)):
        return int(v)
    m = _AGE_RE.match(str(v))
    if not m:
        raise SpecError(f"bad max_age {v!r} (use e.g. 60s, 5m)")
    n, unit = int(m.group(1)), m.group(2)
    return n * {"s": 1, "m": 60, "h": 3600}[unit]


def load_spec(text: str) -> list[Rule]:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise SpecError(f"spec is not valid YAML: {e}") from e
    if not isinstance(doc, dict) or "constraints" not in doc:
        raise SpecError("spec must be a mapping with a `constraints:` list")
    rules: list[Rule] = []
    for i, entry in enumerate(doc["constraints"] or []):
        where = f"constraints[{i}]" + (f" (id {entry.get('id')})" if isinstance(entry, dict) else "")
        if not isinstance(entry, dict) or "id" not in entry or "type" not in entry:
            raise SpecError(f"{where}: every rule needs `id` and `type`")
        rid, rtype = str(entry["id"]), str(entry["type"])
        p = {k: v for k, v in entry.items() if k not in ("id", "type")}
        required = {"precedence": ("require", "before"),
                    "prohibition": ("never", "after"),
                    "value": ("assert",),
                    "freshness": ("fact", "max_age", "before"),
                    "cost": ()}
        if rtype not in required:
            raise SpecError(f"{where}: unknown type {rtype!r}")
        for k in required[rtype]:
            if k not in p:
                raise SpecError(f"{where}: {rtype} rule needs `{k}`")
        if rtype == "value" and not _VALUE_RE.match(p["assert"]):
            raise SpecError(f"{where}: cannot parse value assertion {p['assert']!r}")
        if rtype == "freshness":
            p["max_age"] = _parse_age(p["max_age"])
        if rtype == "precedence":
            from .policycore import validate_predicate
            if "resource" in p and (not isinstance(p["resource"], str) or not p["resource"]):
                raise SpecError(f"{where}: `resource` names the tool argument that scopes it")
            if "success" in p:
                bad = validate_predicate(p["success"])
                if bad or callable(p["success"]):
                    raise SpecError(f"{where}: success predicate: {'; '.join(bad)}")
            if "max_age" in p:
                p["max_age_s"] = _parse_age(p.pop("max_age"))
        if rtype == "cost" and not ({"per_case_tokens", "max_tool_repeats"} & set(p)):
            raise SpecError(f"{where}: cost rule needs per_case_tokens or max_tool_repeats")
        rules.append(Rule(rid, rtype, p))
    return rules


def load_spec_file(path: str) -> list[Rule]:
    with open(path) as f:
        return load_spec(f.read())


def dump_spec(rules: list[Rule], version: int = 1) -> str:
    entries = []
    for r in rules:
        p = dict(r.params)
        p.pop("confidence", None), p.pop("support", None)
        entries.append({"id": r.id, "type": r.type, **p})
    return yaml.safe_dump({"version": version, "constraints": entries}, sort_keys=False)


# ---------------------------------------------------------------- evaluation

def _facts_of(case: Case) -> list[tuple[str, float, int]]:
    """(fact_name, numeric value, ts) triples from tool arguments."""
    out = []
    for e in case.events:
        if e.kind == "execute_tool" and e.args:
            try:
                args = json.loads(e.args)
            except (json.JSONDecodeError, TypeError):
                continue
            for k, v in args.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    out.append((f"{e.activity}.{k}", float(v), e.ts))
    return out


def _max_run(raw_path: tuple[str, ...]) -> int:
    best = run = 0
    prev = None
    for a in raw_path:
        run = run + 1 if a == prev else 1
        prev = a
        best = max(best, run)
    return best


@dataclass
class RuleResult:
    rule: Rule
    applicable: int = 0
    violations: list[str] = field(default_factory=list)

    @property
    def held_ratio(self) -> float | None:
        if self.applicable == 0:
            return None
        return 1 - len(self.violations) / self.applicable


def check_case(rule: Rule, case: Case) -> bool | None:
    """True=held, False=violated, None=not applicable to this case."""
    p = rule.params
    raw = [a.removesuffix(LOOP_MARK) for a in case.raw_path]
    if rule.type == "precedence":
        if p["before"] not in raw:
            return None
        for i, a in enumerate(raw):
            if a == p["before"] and p["require"] not in raw[:i]:
                return False
        return True
    if rule.type in ("prohibition", "not_succession"):
        if p["after"] not in raw:
            return None
        first_after = raw.index(p["after"])
        return p["never"] not in raw[first_after + 1:]
    if rule.type == "response":
        if p["when"] not in raw:
            return None
        last_when = len(raw) - 1 - raw[::-1].index(p["when"])
        return p["then"] in raw[last_when + 1:]
    if rule.type == "init":
        return bool(raw) and raw[0] == p["first"] if raw else None
    if rule.type == "value":
        m = _VALUE_RE.match(p["assert"])
        lhs, op, rhs = m.group(1), m.group(2), m.group(3)
        latest: dict[str, float] = {}
        ok, seen = True, False
        by_ts: dict[int, dict[str, float]] = {}
        for name, val, ts in _facts_of(case):
            by_ts.setdefault(ts, {})[name] = val
        for ts in sorted(by_ts):
            latest.update(by_ts[ts])       # a step's own facts land together
            if lhs in by_ts[ts] and rhs in latest:
                seen = True
                ok = ok and _OPS[op](latest[lhs], latest[rhs])
        return ok if seen else None
    if rule.type == "freshness":
        max_ns = p["max_age"] * 1_000_000_000
        fact_ts = None
        seen = False
        ok = True
        for e in case.events:
            if e.kind != "execute_tool":
                continue
            if e.activity == p["fact"].split(".")[0]:
                fact_ts = e.ts
            if e.activity == p["before"]:
                seen = True
                ok = ok and fact_ts is not None and (e.ts - fact_ts) <= max_ns
        return ok if seen else None
    if rule.type == "cost":
        if "per_case_tokens" in p:
            return case.tokens <= p["per_case_tokens"]
        return _max_run(case.raw_path) <= p["max_tool_repeats"]
    return None


def evaluate(rules: list[Rule], cases: list[Case]) -> list[RuleResult]:
    results = []
    for rule in rules:
        rr = RuleResult(rule=rule)
        for c in cases:
            v = check_case(rule, c)
            if v is None:
                continue
            rr.applicable += 1
            if v is False:
                rr.violations.append(c.case_id)
        results.append(rr)
    return results
