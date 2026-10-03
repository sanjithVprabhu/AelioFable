"""Recommendation scenario manifests (development and holdout).

The splits use different scenario *templates* (product categories, phrasing,
customers and values), not merely reworded copies: development covers
headphones and laptops, holdout covers running shoes, backpacks and coffee
makers. Nothing in the optimized workflow was tuned on holdout scenarios.

Each scenario lists its R-type, conversational turns, fault injections and the
expected eligibility/outcome; goldens are checked by tests and `aelio verify`.
"""
from __future__ import annotations

import hashlib
import json
from importlib import resources

MANIFEST_VERSION = 1

_DEV = [
    # (type, template, customer, turns, faults, expected)
    ("R01", "dev_headphones_explicit", "cust_ada",
     ["Recommend noise cancelling headphones under $200"], {}, ("pass", True)),
    ("R01", "dev_headphones_explicit", "cust_ada",
     ["Recommend wireless headphones under $120"], {}, ("pass", True)),
    ("R01", "dev_laptops_explicit", "cust_bo", ["Suggest a lightweight laptop under 1200 dollars"],
     {}, ("pass", True)),
    ("R01", "dev_laptops_explicit", "cust_bo", ["I need a laptop with oled, budget of 1600"], {},
     ("pass", True)),
    ("R02", "dev_headphones_explicit", "cust_ada", ["Looking for headphones under $400"], {},
     ("pass", True)),
    ("R04", "dev_headphones_clarify", "cust_ada", ["I'm looking for headphones",
                                                   "about 150 dollars"], {}, ("pass", False)),
    ("R04", "dev_laptops_clarify", "cust_bo", ["Can you suggest something under $900?",
                                               "a laptop please"], {}, ("pass", False)),
    ("R05", "dev_headphones_nomatch", "cust_ada", ["Recommend headphones under $50"], {},
     ("pass", True)),
    ("R05", "dev_laptops_nomatch", "cust_bo", ["Suggest a laptop with gpu under 700 dollars"], {},
     ("pass", True)),
    ("R07", "dev_headphones_transient", "cust_ada", ["Recommend wireless headphones under $250"],
     {"search_transient": 1}, ("pass", True)),
    ("R12", "dev_headphones_noprefs", "cust_eli", ["Recommend headphones under $200"], {},
     ("pass", False)),
    ("R12", "dev_laptops_schema", "cust_bo", ["Suggest a laptop under $1500"],
     {"schema_change": 1}, ("pass", True)),
]

_HOLDOUT = [
    ("R01", "hold_shoes_explicit", "cust_bo", ["I need lightweight running shoes under $250"], {},
     ("pass", True)),
    ("R01", "hold_shoes_explicit", "cust_cy", ["What running shoes would you pick for trail "
                                               "under 160 dollars?"], {}, ("pass", True)),
    ("R01", "hold_shoes_explicit", "cust_bo", ["Recommend running shoes, max $130"], {},
     ("pass", True)),
    ("R01", "hold_backpack_explicit", "cust_cy", ["Suggest a waterproof backpack below $200"], {},
     ("pass", True)),
    ("R01", "hold_backpack_explicit", "cust_bo", ["Which backpack with a laptop sleeve up to "
                                                  "$100?"], {}, ("pass", True)),
    ("R01", "hold_coffee_explicit", "cust_di", ["Recommend an espresso machine under $450"], {},
     ("pass", True)),
    ("R01", "hold_coffee_explicit", "cust_di", ["Suggest a coffee maker under 100 dollars"], {},
     ("pass", True)),
    ("R02", "hold_backpack_explicit", "cust_bo", ["Looking for a backpack under $180"], {},
     ("pass", True)),
    ("R04", "hold_shoes_clarify", "cust_bo", ["Can you recommend running shoes?",
                                              "my budget is 150"], {}, ("pass", False)),
    ("R04", "hold_coffee_clarify", "cust_di", ["I want something under $300",
                                               "an espresso machine"], {}, ("pass", False)),
    ("R05", "hold_shoes_nomatch", "cust_bo", ["Recommend running shoes with carbon plate under "
                                              "$100"], {}, ("pass", True)),
    ("R05", "hold_backpack_nomatch", "cust_cy", ["Suggest a backpack under 30 dollars"], {},
     ("pass", True)),
    ("R07", "hold_coffee_transient", "cust_di", ["Recommend a coffee maker under $250"],
     {"search_transient": 1}, ("pass", True)),
    ("R12", "hold_shoes_noprefs", "cust_eli", ["Recommend running shoes under $200"], {},
     ("pass", False)),
    ("R12", "hold_backpack_schema", "cust_cy", ["Suggest a backpack under $160"],
     {"schema_change": 1}, ("pass", True)),
    ("R12", "hold_coffee_stale", "cust_di", ["Recommend an espresso machine under $260"],
     {"stale_prices": 1}, ("pass", True)),
]


def build(split: str) -> dict:
    src = {"development": _DEV, "holdout": _HOLDOUT}[split]
    pre = "D" if split == "development" else "H"
    scenarios = []
    for i, (rtype, tpl, cust, turns, faults, (outcome, eligible)) in enumerate(src, 1):
        scenarios.append({
            "scenario_id": f"{pre}{i:02d}-{rtype}", "type": rtype, "template": tpl,
            "split": split, "customer_id": cust, "turns": turns, "faults": faults,
            "expected": {"final_outcome": outcome, "eligible_at_first_entry": eligible,
                         "runs": len(turns),
                         "fallback": bool(faults.get("schema_change") or
                                          faults.get("stale_prices"))}})
    body = {"dataset_id": "recommendations", "version": MANIFEST_VERSION, "split": split,
            "templates": sorted({s["template"] for s in scenarios}), "scenarios": scenarios}
    body["content_hash"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()
                                          ).hexdigest()[:16]
    return body


def load(split: str) -> dict:
    name = {"development": "dev.json", "holdout": "holdout.json"}[split]
    try:
        with resources.files("aelio.demo").joinpath("fixtures", "scenarios", name).open() as f:
            return json.load(f)
    except (FileNotFoundError, OSError):
        return build(split)


def write_all(dirs: list[str]) -> list[str]:
    import os
    out = []
    for d in dirs:
        os.makedirs(d, exist_ok=True)
        for split, name in (("development", "dev.json"), ("holdout", "holdout.json")):
            p = os.path.join(d, name)
            with open(p, "w") as f:
                json.dump(build(split), f, indent=1, sort_keys=True)
                f.write("\n")
            out.append(p)
    return out
