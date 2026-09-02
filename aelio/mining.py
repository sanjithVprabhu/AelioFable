"""DECLARE-style constraint mining by counting, plus value invariants.

Mined rules are suggestions for a human to review into the spec — thresholds
are deliberately strict so the output reads as obviously correct business
rules or nothing (Gate M3).
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from .constraints import Rule
from .events import LOOP_MARK, Case


@dataclass
class MinedRule:
    rule: Rule
    support: int          # cases where the rule was applicable
    confidence: float     # fraction of applicable cases where it held


def _paths(cases: list[Case]) -> list[list[str]]:
    return [[a.removesuffix(LOOP_MARK) for a in c.raw_path] for c in cases]


def mine(cases: list[Case], min_support: int = 10,
         min_confidence: float = 0.98) -> list[MinedRule]:
    paths = _paths(cases)
    alphabet = sorted({a for p in paths for a in p})
    mined: list[MinedRule] = []

    def add(rule: Rule, applicable: int, held: int):
        if applicable >= min_support and held / applicable >= min_confidence:
            mined.append(MinedRule(rule, applicable, held / applicable))

    # init: same first activity everywhere
    non_empty = [p for p in paths if p]
    for a in alphabet:
        held = sum(1 for p in non_empty if p[0] == a)
        add(Rule(f"mined-init-{a}", "init", {"first": a}), len(non_empty), held)

    for a in alphabet:
        for b in alphabet:
            if a == b:
                continue
            # precedence(a, b): every b is preceded by an earlier a
            applicable = held = 0
            for p in paths:
                if b not in p:
                    continue
                applicable += 1
                if all(a in p[:i] for i, x in enumerate(p) if x == b):
                    held += 1
            add(Rule(f"mined-prec-{a}-{b}", "precedence",
                     {"require": a, "before": b}), applicable, held)
            # not_succession(a, b): a never occurs after b.
            # Applicable only where a and b co-occur: a pair that never
            # co-occurs would make the rule vacuously true (that is a
            # co-existence property, not an ordering one).
            applicable = held = 0
            for p in paths:
                if b not in p or a not in p:
                    continue
                applicable += 1
                if a not in p[p.index(b) + 1:]:
                    held += 1
            add(Rule(f"mined-nsucc-{a}-{b}", "not_succession",
                     {"never": a, "after": b}), applicable, held)

    mined.extend(mine_value_invariants(cases, min_support, min_confidence))
    mined.sort(key=lambda m: (-m.confidence, -m.support))
    return mined


def mine_value_invariants(cases: list[Case], min_support: int = 10,
                          min_confidence: float = 0.98) -> list[MinedRule]:
    """Numeric argument pairs of one tool where `x <= y` held across the log."""
    pair_stats: dict[tuple[str, str, str], list[int]] = {}
    for c in cases:
        for e in c.events:
            if e.kind != "execute_tool" or not e.args:
                continue
            try:
                args = json.loads(e.args)
            except (json.JSONDecodeError, TypeError):
                continue
            nums = {k: float(v) for k, v in args.items()
                    if isinstance(v, (int, float)) and not isinstance(v, bool)}
            keys = sorted(nums)
            for i, x in enumerate(keys):
                for y in keys[i + 1:]:
                    for lhs, rhs in ((x, y), (y, x)):
                        st = pair_stats.setdefault((e.activity, lhs, rhs), [0, 0])
                        st[0] += 1
                        if nums[lhs] <= nums[rhs]:
                            st[1] += 1
    out = []
    for (tool, lhs, rhs), (n, held) in pair_stats.items():
        conf = held / n
        if n >= min_support and conf >= min_confidence and conf > 0:
            # skip the mirror rule when both directions hold (equality-only pairs)
            mirror = pair_stats.get((tool, rhs, lhs))
            if mirror and mirror[1] / mirror[0] >= conf and (rhs, lhs) < (lhs, rhs):
                continue
            expr = f"{tool}.{lhs} <= {tool}.{rhs}"
            out.append(MinedRule(Rule(f"mined-val-{tool}-{lhs}-{rhs}", "value",
                                      {"assert": expr}), n, conf))
    return out
