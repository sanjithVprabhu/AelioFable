"""Regenerate the OTLP repair fixtures and their manifest (deterministic; no randomness).

    python testdata/repairs/generate.py

serial_ab / serial_ba: one model turn dispatches two tools in one batch, run
strictly one after the other, in opposite orders. Exact execution identity must
differ; the tool-strategy abstraction (which abstracts scheduling) may group them.

connected_dag / two_components: eight operations with repeated labels (four
`fetch_source`, four `merge_target`) and eight explicit `consumes` edges. In one
the bipartite graph is a single 8-cycle; in the other it is two disjoint K2,2.
Labels, counts and degrees are identical, so only exact canonical labeling can
tell them apart.
"""
from __future__ import annotations

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
T0 = 1_790_000_000_000_000_000
MS = 1_000_000
CONNECTED = [(i, j) for i in range(4) for j in (i, (i + 1) % 4)]
TWO_K22 = [(i, j) for i in range(4) for j in (i // 2 * 2, i // 2 * 2 + 1)]


def _a(k, v):
    if isinstance(v, int) and not isinstance(v, bool):
        return {"key": k, "value": {"intValue": str(v)}}
    if isinstance(v, (list, dict)):
        return {"key": k, "value": {"stringValue": json.dumps(v)}}
    return {"key": k, "value": {"stringValue": str(v)}}


class Trace:
    def __init__(self, n: int, rid: str):
        self.trace = f"{0xfe000 + n:032x}"
        self.root = f"{0xfe000 + n:012x}0000"
        self.rid, self.n, self.k = rid, n, 1
        self.ident = [_a("aelio.run_id", rid), _a("aelio.task_id", f"task-{rid}"),
                      _a("aelio.session_id", f"ses-{rid}")]
        self.spans = [{"traceId": self.trace, "spanId": self.root,
                       "name": "invoke_agent repair-fixture",
                       "startTimeUnixNano": str(T0), "endTimeUnixNano": str(T0 + 100 * MS),
                       "attributes": self.ident + [_a("gen_ai.operation.name", "invoke_agent"),
                                                   _a("aelio.family", "repair_fixtures"),
                                                   _a("aelio.run.status", "completed")]}]

    def span(self, name, start_ms, end_ms, attrs):
        self.spans.append({"traceId": self.trace, "spanId": f"{0xfe000 + self.n:012x}{self.k:04x}",
                           "parentSpanId": self.root, "name": name,
                           "startTimeUnixNano": str(T0 + start_ms * MS),
                           "endTimeUnixNano": str(T0 + end_ms * MS),
                           "attributes": self.ident + attrs})
        self.k += 1

    def model(self, op, start_ms):
        self.span("chat fixture-model", start_ms, start_ms + 1, [
            _a("gen_ai.operation.name", "chat"), _a("gen_ai.request.model", "fixture-model"),
            _a("gen_ai.usage.input_tokens", 100), _a("gen_ai.usage.output_tokens", 10),
            _a("aelio.operation_id", op)])

    def tool(self, op, tool, start_ms, end_ms, turn, consumes=()):
        attrs = [_a("gen_ai.operation.name", "execute_tool"), _a("gen_ai.tool.name", tool),
                 _a("aelio.operation_id", op), _a("aelio.model_turn_id", turn),
                 _a("aelio.tool_batch_id", turn)]
        if consumes:
            attrs.append(_a("aelio.consumes", list(consumes)))
        self.span(f"execute_tool {tool}", start_ms, end_ms, attrs)

    def doc(self):
        return {"resourceSpans": [{"resource": {"attributes": [
            _a("service.name", "repair-fixtures")]}, "scopeSpans": [{"spans": self.spans}]}]}


def serial(n, rid, order):
    t = Trace(n, rid)
    t.model("m1", 1)
    for i, tool in enumerate(order):
        t.tool(f"{rid}-{tool}", tool, 3 + 3 * i, 5 + 3 * i, "m1")
    t.model("m2", 20)
    return t.doc()


def bipartite(n, rid, edges):
    t = Trace(n, rid)
    t.model("m1", 1)
    for i in range(4):
        t.tool(f"{rid}-s{i}", "fetch_source", 3, 8, "m1")
    t.model("m2", 10)
    for j in range(4):
        t.tool(f"{rid}-t{j}", "merge_target", 12, 18, "m2",
               consumes=[f"{rid}-s{i}" for i, jj in edges if jj == j])
    t.model("m3", 30)
    return t.doc()


FIXTURES = {
    "serial_ab": (lambda: serial(1, "repair-serial-ab", ("check_stock", "get_reviews")),
                  "one turn dispatches check_stock then get_reviews serially",
                  {"preview_contains": "[check_stock ; get_reviews]",
                   "differs_from": "serial_ba", "same_tool_strategy_as": "serial_ba"}),
    "serial_ba": (lambda: serial(2, "repair-serial-ba", ("get_reviews", "check_stock")),
                  "same tools in the reverse serial order",
                  {"preview_contains": "[get_reviews ; check_stock]",
                   "differs_from": "serial_ab", "same_tool_strategy_as": "serial_ab"}),
    "connected_dag": (lambda: bipartite(3, "repair-connected-dag", CONNECTED),
                      "4 fetch_source -> 4 merge_target, consumes edges form one 8-cycle",
                      {"operations": 8, "consumes_edges": 8, "differs_from": "two_components"}),
    "two_components": (lambda: bipartite(4, "repair-two-components", TWO_K22),
                       "same labels/degrees, consumes edges form two disjoint K2,2",
                       {"operations": 8, "consumes_edges": 8, "differs_from": "connected_dag"}),
}


def main():
    manifest = {"fixtures": {}, "contracts": {"execution_identity": "execution_variant_v3",
                                              "tool_strategy": "tool_strategy_v3"},
                "generation": "deterministic; python testdata/repairs/generate.py",
                "maintained_tests": [
                    "tests/test_repair_fixtures.py::test_otlp_repair_fixtures_have_distinct_exact_identity",
                    "tests/test_variant_identity.py::test_serial_order_distinguishes_execution_variant",
                    "tests/test_variant_identity.py::test_repeated_label_collision"],
                "inline_fixtures": {
                    "visible_fabrications": "tests/test_visible_answer_evaluation.py",
                    "typed_facts": "tests/test_condition_filters.py",
                    "overlapping_message": "tests/test_atomic_operations.py",
                    "clarify_resume": "tests/test_workflow_resume.py",
                    "budget_and_timeout": "tests/test_execution_limits.py",
                    "mcp_scopes": "tests/test_mcp_policy_integration.py",
                    "frozen_cohort": "tests/test_analytics_snapshots.py",
                    "large_graph": "tests/browser/test_large_graph.py",
                    "legacy_workspace": "scripts/migration_drill.py (copy of a real schema-3 "
                                        "workspace plus labelled legacy rows) and "
                                        "tests/test_migrate.py",
                    "mixed_workflow": "tests/test_execution_limits.py::"
                                      "test_mixed_parallel_branches_execute_and_validate"}}
    for fid, (make, purpose, expected) in FIXTURES.items():
        doc = make()
        path = os.path.join(HERE, f"{fid}.json")
        with open(path, "w") as f:
            json.dump(doc, f, indent=1)
        manifest["fixtures"][fid] = {"file": f"{fid}.json", "purpose": purpose,
                                     "run_id": "otlp:" + doc["resourceSpans"][0]["scopeSpans"][0]
                                     ["spans"][0]["attributes"][0]["value"]["stringValue"],
                                     "expected": expected}
    with open(os.path.join(HERE, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=2)
    print(f"wrote {len(FIXTURES)} fixtures and manifest.json")


if __name__ == "__main__":
    main()
