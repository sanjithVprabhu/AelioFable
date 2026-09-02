"""Gate M1: the M0 pipeline, unchanged, against the ABM paper's 371-case log.

The deviation list below was transcribed AFTER the first run, from the paper's
induced exceptions (complaints -> remake, refunds, partial refunds,
out-of-stock -> alternatives, order retry loops). The pipeline must surface
each as a distinct variant without having been told where they are.
"""
import json
import os

import pytest

from aelio.events import LOOP_MARK, abstract
from aelio.loaders import load_abm_csv
from aelio.variants import variant_table

LOG = "testdata/ABM/assets/Case Study Agent Event Log.csv"
GOLDEN = "testdata/abm_variants_golden.json"

pytestmark = pytest.mark.skipif(not os.path.exists(LOG),
                                reason="ABM repo not cloned (testdata/ABM)")


@pytest.fixture(scope="module")
def rows():
    cases = abstract(load_abm_csv(LOG))
    assert len(cases) == 371, "the paper's log has 371 cases"
    return variant_table(cases, sort="freq")


def _paths(rows):
    return {r.path for r in rows}


def test_happy_path_is_a_top_variant(rows):
    happy = ("process_order", "check_inventory", "update_stock", "prepare_order")
    top5 = [r.path for r in rows[:5]]
    assert happy in top5


def test_retry_loop_deviation_surfaces_and_collapses(rows):
    looped = [r for r in rows if any(a.endswith(LOOP_MARK) for a in r.path)]
    assert looped, "order-retry loops must surface"
    modal_loop = ("process_order" + LOOP_MARK, "check_inventory",
                  "update_stock", "prepare_order")
    assert modal_loop in _paths(rows)


def test_induced_exceptions_surface_as_distinct_variants(rows):
    paths = _paths(rows)
    def occurs(tool):  # tool participates in at least one variant path
        return any(any(a.removesuffix(LOOP_MARK) == tool for a in p) for p in paths)
    for tool in ("offer_refund", "offer_partial_refund",
                 "remake_order_item", "get_alternatives"):
        assert occurs(tool), f"induced exception via {tool} did not surface"
    # refund is its own variant, not folded into the happy path
    assert ("offer_refund",) in paths


def test_variant_table_matches_golden_snapshot(rows):
    snapshot = [{"path": list(r.path), "n": r.n} for r in rows[:20]]
    if not os.path.exists(GOLDEN):
        with open(GOLDEN, "w") as f:
            json.dump(snapshot, f, indent=1)
        pytest.skip("golden written on first run")
    with open(GOLDEN) as f:
        golden = json.load(f)
    assert snapshot == golden, "variant table changed - must be a deliberate change"
