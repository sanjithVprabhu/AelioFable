"""Typed starting-condition language shared by cohort filters and workflow guards.

One AST, one fact schema, one truth table:

* A condition is `{"fact", "op", "value"}` or a combinator `{"all": [...]}`,
  `{"any": [...]}`, `{"not": cond}`.
* Facts have declared JSON types. `true`, `1` and `"true"` are different
  values: a boolean fact only equals a JSON boolean, a number fact only
  compares with numbers, a string fact only with strings.
* Evaluation is three-valued. A missing, null or wrongly typed fact is
  unknown; unknown never satisfies a guard or a filter (`ne` included). Use
  `op: "known"` with value true/false to select on presence.

The query-string form (`budget_known=true,locale=en-US`) parses to the same
AST and compiles to parameterised SQL over an allowlisted JSON path, using
`json_type` so the database applies the same typing as `evaluate`.
"""
from __future__ import annotations

import json
import re

CONDITION_VERSION = "conditions/2"
CONDITION_OPS = ("eq", "ne", "gt", "gte", "lt", "lte", "in", "known")
FACTS = {"budget_known": "boolean", "category_known": "boolean",
         "preferences_available": "boolean", "features_known": "boolean",
         "catalog_version": "string", "locale": "string"}
_ORDERED = {"gt", "gte", "lt", "lte"}
_SQL_OP = {"eq": "=", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
_JSON_TYPES = {"boolean": ("true", "false"), "number": ("integer", "real"),
               "string": ("text",)}
_CLAUSE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(!=|>=|<=|=|>|<)\s*(.*?)\s*$")
_TEXT_OP = {"=": "eq", "!=": "ne", ">": "gt", ">=": "gte", "<": "lt", "<=": "lte"}


class ConditionError(ValueError):
    def __init__(self, field: str, message: str):
        super().__init__(f"{field}: {message}")
        self.field = field
        self.message = message


def type_ok(kind: str, v) -> bool:
    if kind == "boolean":
        return isinstance(v, bool)
    if kind == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if kind == "string":
        return isinstance(v, str)
    return False


def problems(cond, field: str = "condition", facts: dict | None = None) -> list[tuple[str, str]]:
    """Field-level validation errors for a condition AST (empty when valid)."""
    facts = FACTS if facts is None else facts
    out: list[tuple[str, str]] = []
    if not isinstance(cond, dict):
        return [(field, "condition must be an object")]
    for key in ("all", "any"):
        if key in cond:
            if not isinstance(cond[key], list) or not cond[key]:
                return [(field, f"'{key}' needs a non-empty list")]
            for i, c in enumerate(cond[key]):
                out += problems(c, f"{field}.{key}[{i}]", facts)
            return out
    if "not" in cond:
        return problems(cond["not"], f"{field}.not", facts)
    fact, op = cond.get("fact"), cond.get("op")
    if fact not in facts:
        out.append((field, f"unknown fact {fact!r}; declared facts: {sorted(facts)}"))
    if op not in CONDITION_OPS:
        out.append((field, f"unknown operator {op!r}; allowed: {list(CONDITION_OPS)}"))
    if out:
        return out
    kind = facts[fact]
    if op == "known" and "value" not in cond:
        return out
    if "value" not in cond:
        return [(field, "value required")]
    want = cond["value"]
    if op == "known":
        if not isinstance(want, bool):
            out.append((field, "'known' takes true or false"))
    elif op == "in":
        if not isinstance(want, list) or not want:
            out.append((field, "'in' takes a non-empty list"))
        elif not all(type_ok(kind, w) for w in want):
            out.append((field, f"every value must be a JSON {kind} for {fact}"))
    else:
        if op in _ORDERED and kind != "number":
            out.append((field, f"{op} is only defined for number facts; {fact} is a {kind}"))
        elif not type_ok(kind, want):
            out.append((field, f"value must be a JSON {kind} for {fact}, got "
                        f"{json.dumps(want)}"))
    return out


def validate(cond, field: str = "condition") -> dict:
    errs = problems(cond, field)
    if errs:
        raise ConditionError(*errs[0])
    return cond


def evaluate(cond: dict, facts: dict, schema: dict | None = None):
    """True, False or None (unknown)."""
    schema = FACTS if schema is None else schema
    if "all" in cond:
        vals = [evaluate(c, facts, schema) for c in cond["all"]]
        if any(v is False for v in vals):
            return False
        return None if any(v is None for v in vals) else True
    if "any" in cond:
        vals = [evaluate(c, facts, schema) for c in cond["any"]]
        if any(v is True for v in vals):
            return True
        return None if any(v is None for v in vals) else False
    if "not" in cond:
        v = evaluate(cond["not"], facts, schema)
        return None if v is None else not v
    fact, op = cond["fact"], cond["op"]
    kind = schema.get(fact)
    v = facts.get(fact)
    known = v is not None and kind is not None and type_ok(kind, v)
    if op == "known":
        return known == bool(cond.get("value", True))
    if not known:
        return None
    want = cond.get("value")
    if op == "in":
        if not isinstance(want, list):
            return None
        return any(type_ok(kind, w) and w == v for w in want)
    if not type_ok(kind, want):
        return None
    if op in _ORDERED and kind != "number":
        return None
    return {"eq": v == want, "ne": v != want, "gt": v > want if op == "gt" else None,
            "gte": v >= want if op == "gte" else None, "lt": v < want if op == "lt" else None,
            "lte": v <= want if op == "lte" else None}[op]


def _typed(kind: str, raw: str, field: str):
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        raw_s = raw[1:-1]
        if kind != "string":
            raise ConditionError(field, f"expected a {kind}, got the string {raw}")
        return raw_s
    if kind == "boolean":
        if raw not in ("true", "false"):
            raise ConditionError(field, f"expected true or false, got {raw!r}")
        return raw == "true"
    if kind == "number":
        try:
            num = float(raw)
        except ValueError:
            raise ConditionError(field, f"expected a number, got {raw!r}") from None
        return int(num) if num.is_integer() and "." not in raw else num
    if raw == "":
        raise ConditionError(field, "value required")
    return raw


def parse(text: str) -> dict | None:
    """Parse `fact=value[,fact!=value...]` (AND). `fact=unknown` / `fact!=unknown`
    select on presence. Raises ConditionError with the offending clause."""
    if text is None or not str(text).strip():
        return None
    clauses = []
    for i, part in enumerate(str(text).split(",")):
        field = f"condition[{i}]"
        m = _CLAUSE.match(part)
        if not m:
            raise ConditionError(field, f"cannot parse {part.strip()!r}; use fact=value, "
                                 "e.g. budget_known=true")
        fact, sym, raw = m.groups()
        if fact not in FACTS:
            raise ConditionError(field, f"unknown starting fact {fact!r}; declared facts: "
                                 f"{sorted(FACTS)}")
        if raw == "unknown" and sym in ("=", "!="):
            clauses.append({"fact": fact, "op": "known", "value": sym == "!="})
            continue
        op = _TEXT_OP[sym]
        clause = {"fact": fact, "op": op, "value": _typed(FACTS[fact], raw, field)}
        errs = problems(clause, field)
        if errs:
            raise ConditionError(*errs[0])
        clauses.append(clause)
    return clauses[0] if len(clauses) == 1 else {"all": clauses}


def to_sql(cond: dict, column: str, prefix: str = "$.facts") -> tuple[str, list]:
    """Compile a validated AST to a SQL predicate that is TRUE exactly when
    `evaluate` is True. Each leaf yields 1, 0 or NULL (unknown) and SQLite's
    AND/OR/NOT already follow the same three-valued logic. `column` must be a
    trusted identifier; fact names come from the allowlist, values are bound."""
    validate(cond)
    expr, params = _sql(cond, column, prefix)
    return f"COALESCE({expr}, 0) = 1", params


def _sql(cond, column, prefix) -> tuple[str, list]:
    if "all" in cond or "any" in cond:
        key = "all" if "all" in cond else "any"
        parts = [_sql(c, column, prefix) for c in cond[key]]
        joiner = " AND " if key == "all" else " OR "
        return "(" + joiner.join(p for p, _ in parts) + ")", [x for _, ps in parts for x in ps]
    if "not" in cond:
        inner, params = _sql(cond["not"], column, prefix)
        return f"(NOT {inner})", params
    fact, op, want = cond["fact"], cond["op"], cond.get("value")
    kind = FACTS[fact]
    path = f"{prefix}.{fact}"
    types = _JSON_TYPES[kind]
    typed = f"COALESCE(json_type({column}, ?) IN ({','.join('?' * len(types))}), 0)"
    tparams = [path, *types]
    if op == "known":
        return (f"({typed} = {1 if want else 0})"), tparams
    if kind == "boolean":
        vals = want if op == "in" else [want]
        test = f"json_type({column}, ?) IN ({','.join('?' * len(vals))})"
        tp = [path, *("true" if w else "false" for w in vals)]
        if op == "ne":
            test = f"NOT ({test})"
        return f"(CASE WHEN {typed} THEN {test} END)", tparams + tp
    if op == "in":
        return (f"(CASE WHEN {typed} THEN json_extract({column}, ?) IN "
                f"({','.join('?' * len(want))}) END)", tparams + [path, *want])
    return (f"(CASE WHEN {typed} THEN json_extract({column}, ?) {_SQL_OP[op]} ? END)",
            tparams + [path, want])


def descriptor() -> dict:
    return {"version": CONDITION_VERSION, "facts": FACTS, "operators": list(CONDITION_OPS),
            "truth": "three-valued; unknown never satisfies a condition",
            "text_form": "fact=value[,fact!=value]; fact=unknown selects missing facts"}
