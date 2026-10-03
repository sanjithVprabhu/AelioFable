"""Execution identity: exact structural equivalence, honest abstraction, bounded search."""
from aelio import evgraph


def _node(i, kind, label, start, attempt=1):
    return {"id": i, "kind": kind, "name": label.split(":")[-1], "label": label,
            "start_ns": start, "end_ns": start + 1, "attempt": attempt, "status": "ok"}


def serial_graph(order):
    nodes = [_node("m", "model", "model", 1)]
    nodes += [_node(t, "tool", f"tool:{t}", 3 + 2 * i) for i, t in enumerate(order)]
    edges = [{"src": "m", "dst": t, "type": "dispatches"} for t in order]
    edges += [{"src": order[0], "dst": order[1], "type": "observed_before"}]
    groups = [{"batch_id": "m", "members": list(order), "ordered": list(order),
               "overlap": "serial"}]
    return {"nodes": nodes, "edges": edges, "groups": groups, "completeness": "complete"}


def label_graph(edges, n=4):
    nodes = [_node(f"s{i}", "tool", "tool:source", 1) for i in range(n)]
    nodes += [_node(f"t{i}", "tool", "tool:target", 5) for i in range(n)]
    return {"nodes": nodes, "groups": [], "completeness": "complete",
            "edges": [{"src": s, "dst": d, "type": "consumes"} for s, d in edges]}


CONNECTED = [(f"s{i}", f"t{j}") for i in range(4) for j in (i, (i + 1) % 4)]
TWO_K22 = [(f"s{i}", f"t{j}") for i in range(4) for j in (i // 2 * 2, i // 2 * 2 + 1)]


def test_serial_order_distinguishes_execution_variant():
    a = evgraph.fingerprints(serial_graph(("A", "B")), "completed")
    b = evgraph.fingerprints(serial_graph(("B", "A")), "completed")
    assert a["preview"] == "LLM → [A ; B] → done"
    assert b["preview"] == "LLM → [B ; A] → done"
    assert a["exec_variant"] != b["exec_variant"]
    assert a["identity_status"] == b["identity_status"] == "resolved"


def test_tool_strategy_abstracts_scheduling_explicitly():
    a = evgraph.fingerprints(serial_graph(("A", "B")), "completed")
    b = evgraph.fingerprints(serial_graph(("B", "A")), "completed")
    assert a["tool_variant"] == b["tool_variant"]
    assert "scheduling" in a["tool_structure"]["abstracts"]


def test_overlap_modes_are_distinct_execution_variants():
    seen = {}
    for overlap in ("serial", "concurrent", "unknown"):
        g = serial_graph(("A", "B"))
        g["groups"][0]["overlap"] = overlap
        seen[overlap] = evgraph.fingerprints(g, "completed")
    assert len({f["exec_variant"] for f in seen.values()}) == 3
    assert len({f["tool_variant"] for f in seen.values()}) == 1


def test_values_are_never_tie_breakers():
    a, b = label_graph(TWO_K22), label_graph(TWO_K22)
    for i, n in enumerate(a["nodes"]):
        n.update(arguments={"q": f"value-{i}"}, result={"n": i})
    for i, n in enumerate(reversed(b["nodes"])):
        n.update(arguments={"q": f"other-{i * 7}"}, result={"n": -i})
    fa, fb = evgraph.fingerprints(a, "completed"), evgraph.fingerprints(b, "completed")
    assert fa["exec_variant"] == fb["exec_variant"]
    assert fa["tool_variant"] == fb["tool_variant"]


def test_repeated_label_collision():
    a = evgraph.fingerprints(label_graph(CONNECTED), "completed")
    b = evgraph.fingerprints(label_graph(TWO_K22), "completed")
    assert len(CONNECTED) == len(TWO_K22) == 8
    assert a["exec_variant"] != b["exec_variant"]
    assert a["tool_variant"] != b["tool_variant"]


def _oracle_equal(la, ea, lb, eb):
    import itertools
    from collections import Counter
    na, nb = sorted(la), sorted(lb)
    if len(na) != len(nb) or Counter(la.values()) != Counter(lb.values()):
        return False
    target = Counter(eb)
    for perm in itertools.permutations(nb):
        m = dict(zip(na, perm))
        if all(la[x] == lb[m[x]] for x in na) and \
                Counter((m[s], m[d], t) for s, d, t in ea) == target:
            return True
    return False


def test_canonical_form_matches_brute_force_oracle():
    import random
    rng = random.Random(20261002)
    for _ in range(400):
        n = rng.randint(1, 6)
        labels = {f"n{i}": rng.choice("AAB") for i in range(n)}
        edges = [(f"n{rng.randrange(n)}", f"n{rng.randrange(n)}", rng.choice(("c", "d")))
                 for _ in range(rng.randint(0, 2 * n))]
        perm = list(labels)
        rng.shuffle(perm)
        ren = dict(zip(labels, perm))
        if rng.random() < 0.5:
            labels2 = {ren[k]: v for k, v in labels.items()}
            edges2 = [(ren[s], ren[d], t) for s, d, t in edges]
        else:
            labels2 = {f"n{i}": rng.choice("AAB") for i in range(n)}
            edges2 = [(f"n{rng.randrange(n)}", f"n{rng.randrange(n)}", rng.choice(("c", "d")))
                      for _ in range(len(edges))]
        a = evgraph.canonical_form(labels, edges)
        b = evgraph.canonical_form(labels2, edges2)
        assert a["status"] == b["status"] == "resolved"
        assert (a["form"] == b["form"]) == _oracle_equal(labels, edges, labels2, edges2)


def test_state_limit_yields_unresolved_run_scoped_identity():
    g = label_graph(CONNECTED)
    a = evgraph.fingerprints(g, "completed", run_key="run-a", state_limit=1)
    b = evgraph.fingerprints(g, "completed", run_key="run-b", state_limit=1)
    assert a["identity_status"] == b["identity_status"] == "unresolved"
    assert "states" in a["identity_reason"]
    assert a["exec_variant"].startswith("exv3u_") and a["exec_variant"] != b["exec_variant"]
    full = evgraph.fingerprints(g, "completed", run_key="run-a")
    assert full["identity_status"] == "resolved"
    assert full["exec_variant"].startswith("exv3_")


def test_cyclic_evidence_is_reported():
    assert evgraph._has_cycle([{"src": "a", "dst": "b", "type": "consumes"},
                               {"src": "b", "dst": "a", "type": "consumes"}])
    assert not evgraph._has_cycle([{"src": "a", "dst": "b", "type": "consumes"}])


def _chain(ids=("m", "a", "b"), t0=1, retry=False, consumes=True, model_turns=1):
    m, a, b = ids
    nodes = [_node(f"{m}{k}", "model", "model", t0 + 10 * k) for k in range(model_turns)]
    nodes += [_node(a, "tool", "tool:search", t0 + 2), _node(b, "tool", "tool:rank", t0 + 4)]
    edges = [{"src": f"{m}0", "dst": a, "type": "dispatches"},
             {"src": f"{m}0", "dst": b, "type": "dispatches"}]
    for k in range(1, model_turns):
        edges.append({"src": f"{m}{k - 1}", "dst": f"{m}{k}", "type": "control"})
    if consumes:
        edges.append({"src": a, "dst": b, "type": "consumes"})
    if retry:
        nodes.append(_node(a + "r", "tool", "tool:search", t0 + 3, attempt=2))
        edges.append({"src": a, "dst": a + "r", "type": "retry_of"})
    return {"nodes": nodes, "edges": edges, "groups": [], "completeness": "complete"}


def test_ids_and_timestamps_do_not_change_identity():
    a = evgraph.fingerprints(_chain(), "completed")
    b = evgraph.fingerprints(_chain(ids=("X", "Q", "Z"), t0=999), "completed")
    assert (a["exec_variant"], a["tool_variant"]) == (b["exec_variant"], b["tool_variant"])


def test_model_turns_retries_and_dependencies_are_distinguished():
    base = evgraph.fingerprints(_chain(), "completed")
    for variant in (_chain(retry=True), _chain(consumes=False), _chain(model_turns=2)):
        assert evgraph.fingerprints(variant, "completed")["exec_variant"] != base["exec_variant"]
    assert evgraph.fingerprints(_chain(retry=True), "completed")["tool_variant"] != \
        base["tool_variant"]
    assert evgraph.fingerprints(_chain(consumes=False), "completed")["tool_variant"] != \
        base["tool_variant"]
    assert evgraph.fingerprints(_chain(model_turns=2), "completed")["tool_variant"] == \
        base["tool_variant"], "model turns are an abstracted dimension of tool strategy"


def test_terminal_state_is_part_of_execution_identity():
    assert evgraph.fingerprints(_chain(), "completed")["exec_variant"] != \
        evgraph.fingerprints(_chain(), "failed")["exec_variant"]
