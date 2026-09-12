"""Versioned price map. Tokens are the primary unit; dollars are derived.

An unknown (provider, model) pair yields cost None — surfaced as `unknown`,
never silently billed at zero.

Two things follow from prices being data that goes stale:

  * the map is **dated and versioned**, so a spend figure can be traced to the
    rates it was computed from rather than to whenever the file was last
    edited; and
  * it is **overridable without a code change** — `AELIO_PRICES=rates.yaml`, or
    `--prices rates.yaml` on the CLI. A built-in table can only ever cover the
    models its authors happened to know about, and "unknown" for a model you
    run every day makes the spend column useless. Your own negotiated rates
    belong here too: list prices are not what an enterprise actually pays.
"""
from __future__ import annotations

import os

#: Bump whenever a rate changes, so a stored spend figure stays attributable.
PRICE_MAP_VERSION = 2
#: Rates below are Anthropic first-party API list prices as of this date.
PRICES_AS_OF = "2026-06-24"

# (provider, model) -> (usd per 1M input tokens, usd per 1M output tokens)
PRICE_MAP: dict[tuple[str, str], tuple[float, float]] = {
    ("anthropic", "claude-fable-5-1"): (10.0, 50.0),
    ("anthropic", "claude-fable-5"): (10.0, 50.0),
    ("anthropic", "claude-mythos-5-1"): (10.0, 50.0),
    ("anthropic", "claude-opus-5"): (5.0, 25.0),
    ("anthropic", "claude-opus-4-8"): (5.0, 25.0),
    ("anthropic", "claude-opus-4-7"): (5.0, 25.0),
    ("anthropic", "claude-opus-4-6"): (5.0, 25.0),
    ("anthropic", "claude-sonnet-5"): (2.0, 10.0),
    ("anthropic", "claude-sonnet-4-6"): (3.0, 15.0),
    ("anthropic", "claude-haiku-4-5"): (1.0, 5.0),
    # Not first-party-verifiable from here; override it with --prices if you
    # bill against it. Kept because removing a rate silently turns every past
    # figure into `unknown`, which is a worse failure than a stale one.
    ("openai", "gpt-5"): (5.0, 15.0),
}

#: Rates loaded from a user file, consulted before the built-ins.
_OVERRIDES: dict[tuple[str, str], tuple[float, float]] = {}


def _by_model(table: dict[tuple[str, str], tuple[float, float]]) -> dict:
    return {model: rates for (_prov, model), rates in table.items()}


_BY_MODEL = _by_model(PRICE_MAP)
_OVERRIDE_BY_MODEL: dict[str, tuple[float, float]] = {}


def load_prices(path: str) -> int:
    """Merge a YAML/JSON rate file over the built-in map. Returns rates added.

    Two accepted shapes, because both read naturally:

        anthropic/claude-opus-5: [5.0, 25.0]
        gpt-4o: {input: 2.5, output: 10.0}       # no provider: matches on model

    Rates are per 1M tokens, the same unit as the table above.
    """
    import json

    with open(path) as f:
        text = f.read()
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        import yaml
        doc = yaml.safe_load(text)
    if not isinstance(doc, dict):
        raise ValueError("price file must be a mapping of model -> rates")

    added = 0
    for key, val in (doc.get("prices") or doc).items():
        if isinstance(val, dict):
            pair = (float(val["input"]), float(val["output"]))
        else:
            rates = list(val)
            if len(rates) != 2:
                raise ValueError(f"{key}: expected [input, output], got {val!r}")
            pair = (float(rates[0]), float(rates[1]))
        provider, _, model = str(key).rpartition("/")
        _OVERRIDES[(provider or None, model)] = pair   # type: ignore[index]
        _OVERRIDE_BY_MODEL[model] = pair
        added += 1
    return added


def load_prices_from_env() -> int:
    """Honour $AELIO_PRICES, so a deployment can set rates once and forget."""
    path = os.environ.get("AELIO_PRICES")
    return load_prices(path) if path else 0


def describe_prices() -> dict:
    """What the current spend figures were computed from."""
    return {"version": PRICE_MAP_VERSION, "as_of": PRICES_AS_OF,
            "built_in": len(PRICE_MAP), "overrides": len(_OVERRIDES)}


def step_cost(provider: str | None, model: str | None,
              in_tokens: int, out_tokens: int) -> float | None:
    """Dollar cost of one LLM step, or None when the pair is unpriced.

    Falls back to a model-name-only match when the provider string is a
    wrapper (gateways and test harnesses report providers like 'openrouter',
    'bedrock' or 'function' while the model id stays authoritative). Unknown
    models remain None — surfaced as `unknown`, never billed at zero.
    """
    if model is None:
        return None
    rates = (
        (_OVERRIDES.get((provider, model)) if provider else None)
        or _OVERRIDE_BY_MODEL.get(model)
        or (PRICE_MAP.get((provider, model)) if provider else None)
        or _BY_MODEL.get(model)
    )
    if rates is None:
        return None
    return (in_tokens * rates[0] + out_tokens * rates[1]) / 1_000_000.0
