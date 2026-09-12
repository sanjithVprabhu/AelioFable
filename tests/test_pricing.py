"""Token rates, and the ways a spend column goes quietly wrong.

Spend is the product's headline number, so the two failure modes that matter
are a rate that is stale and a model that is missing. The first is invisible —
a wrong price produces a confident, wrong dollar figure — which is why the map
is dated and versioned. The second is visible, because an unpriced model
reports `unknown` rather than zero, and is fixed with a rate file instead of a
release.
"""
import json

import pytest

from aelio import pricing
from aelio.pricing import (PRICE_MAP, PRICES_AS_OF, describe_prices,
                           load_prices, step_cost)


@pytest.fixture(autouse=True)
def _clean_overrides():
    """Overrides are process-global; no test may leak into another."""
    pricing._OVERRIDES.clear()
    pricing._OVERRIDE_BY_MODEL.clear()
    yield
    pricing._OVERRIDES.clear()
    pricing._OVERRIDE_BY_MODEL.clear()


def test_current_anthropic_list_prices():
    """Pinned against the published first-party rates as of PRICES_AS_OF.

    These were wrong by 3x for `claude-opus-5` and 1.5x for `claude-sonnet-5`,
    which no test or demo could surface: an inflated price produces a plausible
    number, and every figure downstream simply inherits it.
    """
    assert PRICE_MAP[("anthropic", "claude-opus-5")] == (5.0, 25.0)
    assert PRICE_MAP[("anthropic", "claude-sonnet-5")] == (2.0, 10.0)
    assert PRICE_MAP[("anthropic", "claude-haiku-4-5")] == (1.0, 5.0)
    assert PRICE_MAP[("anthropic", "claude-fable-5-1")] == (10.0, 50.0)
    assert PRICES_AS_OF, "a rate with no date cannot be audited"


def test_cost_is_per_million_tokens():
    # 1M in + 1M out on Opus 5 = $5 + $25
    assert step_cost("anthropic", "claude-opus-5", 1_000_000, 1_000_000) == 30.0
    assert step_cost("anthropic", "claude-sonnet-5", 500_000, 0) == 1.0


def test_unknown_model_is_unknown_not_free():
    assert step_cost("anthropic", "no-such-model", 10_000, 10_000) is None
    assert step_cost(None, None, 10, 10) is None


def test_a_gateway_provider_still_matches_on_the_model_id():
    """Harnesses report providers like 'openrouter', 'bedrock' or 'function'
    while the model id stays authoritative."""
    assert step_cost("function", "claude-sonnet-5", 1_000_000, 0) == 2.0
    assert step_cost("openrouter", "claude-opus-5", 0, 1_000_000) == 25.0


# ------------------------------------------------------------- rate files

def test_a_rate_file_prices_a_model_the_built_ins_never_heard_of(tmp_path):
    f = tmp_path / "rates.json"
    f.write_text(json.dumps({"acme/llama-9": [0.5, 1.5]}))
    assert step_cost("acme", "llama-9", 1_000_000, 1_000_000) is None
    assert load_prices(str(f)) == 1
    assert step_cost("acme", "llama-9", 1_000_000, 1_000_000) == 2.0


def test_a_rate_file_overrides_a_built_in_rate(tmp_path):
    """Negotiated enterprise rates are not list prices."""
    f = tmp_path / "rates.json"
    f.write_text(json.dumps({"anthropic/claude-opus-5": {"input": 4.0, "output": 20.0}}))
    load_prices(str(f))
    assert step_cost("anthropic", "claude-opus-5", 1_000_000, 1_000_000) == 24.0


def test_a_bare_model_name_in_a_rate_file_matches_any_provider(tmp_path):
    f = tmp_path / "rates.json"
    f.write_text(json.dumps({"gpt-4o": [2.5, 10.0]}))
    load_prices(str(f))
    assert step_cost("azure", "gpt-4o", 1_000_000, 0) == 2.5
    assert step_cost("openai", "gpt-4o", 1_000_000, 0) == 2.5


def test_yaml_rate_files_work_too(tmp_path):
    f = tmp_path / "rates.yaml"
    f.write_text("prices:\n  acme/m1: [1.0, 2.0]\n  acme/m2:\n    input: 3.0\n"
                 "    output: 4.0\n")
    assert load_prices(str(f)) == 2
    assert step_cost("acme", "m1", 1_000_000, 0) == 1.0
    assert step_cost("acme", "m2", 0, 1_000_000) == 4.0


def test_a_malformed_rate_is_rejected_rather_than_half_applied(tmp_path):
    f = tmp_path / "bad.json"
    f.write_text(json.dumps({"acme/m1": [1.0]}))
    with pytest.raises(ValueError):
        load_prices(str(f))


def test_env_var_is_honoured(tmp_path, monkeypatch):
    f = tmp_path / "rates.json"
    f.write_text(json.dumps({"acme/m9": [1.0, 1.0]}))
    monkeypatch.setenv("AELIO_PRICES", str(f))
    assert pricing.load_prices_from_env() == 1
    assert step_cost("acme", "m9", 1_000_000, 0) == 1.0
    monkeypatch.delenv("AELIO_PRICES")
    assert pricing.load_prices_from_env() == 0


def test_spend_figures_are_attributable_to_a_dated_table():
    d = describe_prices()
    assert d["version"] >= 2 and d["as_of"] == PRICES_AS_OF
    assert d["built_in"] == len(PRICE_MAP) and d["overrides"] == 0


# ------------------------------------------------------------------ dotenv

def test_a_dotenv_file_is_read_without_a_dependency(tmp_path, monkeypatch):
    from aelio.cli import load_dotenv
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SOME_KEY", raising=False)
    (tmp_path / ".env").write_text(
        '# a comment\n\nSOME_KEY=abc123\nexport QUOTED="with spaces"\nbroken line\n')
    assert load_dotenv() == 2
    import os
    assert os.environ["SOME_KEY"] == "abc123"
    assert os.environ["QUOTED"] == "with spaces"


def test_an_exported_value_always_beats_the_file(tmp_path, monkeypatch):
    """A file on disk must never silently override a key someone set for this
    shell on purpose."""
    from aelio.cli import load_dotenv
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SOME_KEY", "from-the-shell")
    (tmp_path / ".env").write_text("SOME_KEY=from-the-file\n")
    assert load_dotenv() == 0
    import os
    assert os.environ["SOME_KEY"] == "from-the-shell"


def test_a_missing_dotenv_is_not_an_error(tmp_path, monkeypatch):
    from aelio.cli import load_dotenv
    monkeypatch.chdir(tmp_path)
    assert load_dotenv() == 0
