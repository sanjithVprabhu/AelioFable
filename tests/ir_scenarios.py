"""Ground-truth executions with KNOWN families.

Every scenario is labelled with what the IR must conclude, so "is the
abstraction right?" is a test run rather than an opinion. This is Gate M0 for
the IR: build the test before the thing it tests.
"""
from __future__ import annotations

import json

from aelio.events import Event

BASE_TS = 1_800_000_000_000_000_000
STEP = 1_000_000_000


def ev(case: str, kind: str, activity: str, i: int, *, args=None, result=None,
       provider=None, model=None, tokens=(0, 0), ts=None) -> Event:
    e = Event(
        case_id=case, kind=kind, activity=activity,
        ts=BASE_TS + (i * STEP if ts is None else ts),
        in_tokens=tokens[0] or None, out_tokens=tokens[1] or None,
        provider=provider, model=model,
        args=json.dumps(args) if args is not None else None,
    )
    # results ride as hashes in production; tests set the raw form and let the
    # IR hash it, which exercises the same path
    if result is not None:
        e.result = json.dumps(result)          # type: ignore[attr-defined]
    return e


def case(name: str, steps: list[tuple], provider=None) -> list[Event]:
    """steps: (kind, activity, args, result)"""
    out = [ev(name, "agent_start", "agent_start", 0)]
    for i, (kind, activity, args, result) in enumerate(steps, start=1):
        out.append(ev(name, "call_llm", "call_llm", i * 2 - 1,
                      model="m1", provider=provider, tokens=(500, 60)))
        out.append(ev(name, kind, activity, i * 2, args=args, result=result,
                      provider=provider))
    out.append(ev(name, "agent_finish", "agent_finish", len(steps) * 2 + 1))
    return out


# ---------------------------------------------------------------- 1 & 2

def same_shape_different_domain() -> tuple[list[Event], list[Event]]:
    """Flights and restaurants: identical execution shape, different world."""
    air = case("air", [
        ("execute_tool", "check_flight_availability",
         {"route": "BLR-DEL", "passengers": 2}, {"flight_id": 774421}),
        ("execute_tool", "reserve_seat", {"flight_id": 774421}, {"pnr": 998877}),
        ("execute_tool", "notify_customer", {"channel": "email"}, {"sent": True}),
    ], provider="amadeus")
    food = case("food", [
        ("execute_tool", "lookup_stock",
         {"restaurant": "R-9", "covers": 2}, {"item_id": 551122}),
        ("execute_tool", "reserve_table", {"item_id": 551122}, {"booking": 443322}),
        ("execute_tool", "notify_customer", {"channel": "sms"}, {"sent": True}),
    ], provider="zomato")
    return air, food


def same_domain_different_shape() -> tuple[list[Event], list[Event]]:
    a = case("dshape_a", [
        ("execute_tool", "check_flight_availability", {"route": "BLR-DEL"},
         {"flight_id": 774421}),
        ("execute_tool", "reserve_seat", {"flight_id": 774421}, {"pnr": 998877}),
    ], provider="amadeus")
    b = case("dshape_b", [
        ("execute_tool", "check_flight_availability", {"route": "BLR-DEL"},
         {"flight_id": 774421}),
        ("execute_tool", "notify_customer", {"channel": "email"}, {"sent": True}),
        ("execute_tool", "reserve_seat", {"flight_id": 774421}, {"pnr": 998877}),
    ], provider="amadeus")
    return a, b


# ---------------------------------------------------------------- 3

def retry_counts_differ() -> tuple[list[Event], list[Event]]:
    """Three retries and five retries are the same behaviour, differently
    unlucky."""
    def mk(name, n):
        steps = [("execute_tool", "search_kb", {"query": "warranty policy"},
                  {"confidence": 3}) for _ in range(n)]
        steps.append(("execute_tool", "notify_customer", {"channel": "email"},
                      {"sent": True}))
        return case(name, steps, provider="kb")
    return mk("retry3", 3), mk("retry5", 5)


# ---------------------------------------------------------------- 4

def value_transformed_between_steps() -> list[Event]:
    """Step 1 produces 4565; step 2 consumes "order-4565". The edge must
    resolve — normalization, not semantics."""
    return case("xform", [
        ("execute_tool", "lookup_order", {"customer": "acme-corp"},
         {"order_id": 4565}),
        ("execute_tool", "issue_refund", {"order_ref": "order-4565",
                                          "amount": 219.5}, {"ok": True}),
    ], provider="shop")


# ---------------------------------------------------------------- 5

def concurrent_siblings_in_either_order() -> tuple[list[Event], list[Event]]:
    """Two independent tools overlapping in time, emitted in both orders."""
    def mk(name, first, second):
        evs = [ev(name, "agent_start", "agent_start", 0),
               ev(name, "call_llm", "call_llm", 1, model="m1", tokens=(500, 60))]
        # identical, overlapping time ranges -> no natural order
        evs.append(ev(name, "execute_tool", first, 2,
                      args={"q": f"{first}-query-9931"}, provider="p"))
        evs.append(ev(name, "execute_tool", second, 2,
                      args={"q": f"{second}-query-8842"}, provider="p"))
        evs.append(ev(name, "agent_finish", "agent_finish", 4))
        return evs
    return (mk("conc_a", "fetch_weather", "fetch_traffic"),
            mk("conc_b", "fetch_traffic", "fetch_weather"))


# ---------------------------------------------------------------- 6

def value_from_invisible_memory() -> list[Event]:
    """A high-entropy value consumed that no observed operation produced —
    the agent's invisible memory. Must be UNKNOWN, not a phantom edge."""
    return case("ghost", [
        ("execute_tool", "lookup_order", {"customer": "acme-corp"},
         {"order_id": 4565}),
        ("execute_tool", "apply_discount", {"loyalty_tier_id": 8829371},
         {"applied": True}),
    ], provider="shop")


# ---------------------------------------------------------------- 7

def shared_low_entropy_value() -> list[Event]:
    """Two unrelated steps both passing limit=10 are not related."""
    return case("lowent", [
        ("execute_tool", "search_products", {"limit": 10}, {"count": 4}),
        ("execute_tool", "search_reviews", {"limit": 10}, {"count": 7}),
    ], provider="shop")


# ---------------------------------------------------------------- 8 & 9

def redundant_identical_call() -> list[Event]:
    return case("redundant", [
        ("execute_tool", "lookup_order", {"order_id": 88413}, {"total": 219.5}),
        ("execute_tool", "check_inventory", {"sku": "LAP-14-XR"}, {"stock": 3}),
        ("execute_tool", "lookup_order", {"order_id": 88413}, {"total": 219.5}),
    ], provider="shop")


def independent_operations() -> list[Event]:
    return case("parallel", [
        ("execute_tool", "fetch_weather", {"city": "bengaluru"}, {"c": 27}),
        ("execute_tool", "fetch_traffic", {"road": "outer-ring-road"}, {"m": 42}),
    ], provider="p")


ALL_SCENARIOS = {
    "same_shape_different_domain": same_shape_different_domain,
    "same_domain_different_shape": same_domain_different_shape,
    "retry_counts_differ": retry_counts_differ,
    "value_transformed_between_steps": value_transformed_between_steps,
    "concurrent_siblings_in_either_order": concurrent_siblings_in_either_order,
    "value_from_invisible_memory": value_from_invisible_memory,
    "shared_low_entropy_value": shared_low_entropy_value,
    "redundant_identical_call": redundant_identical_call,
    "independent_operations": independent_operations,
}
