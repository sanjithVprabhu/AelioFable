"""Versioned price map. Tokens are the primary unit; dollars are derived.

An unknown (provider, model) pair yields cost None — surfaced as `unknown`,
never silently billed at zero.
"""
from __future__ import annotations

PRICE_MAP_VERSION = 1

# (provider, model) -> (usd per 1M input tokens, usd per 1M output tokens)
PRICE_MAP: dict[tuple[str, str], tuple[float, float]] = {
    ("anthropic", "claude-sonnet-5"): (3.0, 15.0),
    ("anthropic", "claude-opus-5"): (15.0, 75.0),
    ("anthropic", "claude-haiku-4-5"): (1.0, 5.0),
    ("openai", "gpt-5"): (5.0, 15.0),
}


_BY_MODEL = {model: rates for (_prov, model), rates in PRICE_MAP.items()}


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
    rates = (PRICE_MAP.get((provider, model)) if provider else None) or _BY_MODEL.get(model)
    if rates is None:
        return None
    return (in_tokens * rates[0] + out_tokens * rates[1]) / 1_000_000.0
