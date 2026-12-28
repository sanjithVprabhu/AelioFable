"""Exact declared-rule guard for offline read-only Flow IR dispatch.

This uses the same bounded YAML rule subset and case semantics as static proof.
It supplements the catalog PolicyGate; it does not establish that a production
gate loaded this rule file or authorize live traffic.
"""
from __future__ import annotations

from .constraints import check_case, load_spec
from .events import Case
from .flow_ir_proof import _supported, prove_flow


class DeclaredRuleGuard:
    def __init__(self, flow: dict, registry, rule_file: bytes):
        proof = prove_flow(flow, registry, rule_file)
        if not proof["verified"]:
            raise ValueError("exact declared rule proof unavailable")
        rules = load_spec(rule_file.decode("utf-8"))
        if not rules or any(_supported(rule) for rule in rules):
            raise ValueError("declared rule semantics unsupported")
        self.rules = rules
        self.attempted: list[str] = []

    def admit(self, tool: str) -> str | None:
        """Reserve one attempted tool name, refusing a rule-violating prefix."""
        path = (*self.attempted, tool)
        case = Case("flow-runtime-prefix", path, path)
        for rule in self.rules:
            if check_case(rule, case) is False:
                return rule.id
        self.attempted.append(tool)
        return None
