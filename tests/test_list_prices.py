"""Cost math for Anthropic, OpenAI and Gemini models (PR #203).

Before: every model in PROVIDERS that COSTS did not list (gpt-5, gpt-4.1, o3,
o4-mini, claude-opus-4-5, ...) cost $0.00, so cost budgets never moved, and
the typed Opus 4.6 row billed the retired Opus 4.0 rate.

Lookup order is COSTS → the optional ``llm-prices`` package (first-party
models only) → $0.  Most tests here use a fake ``llm_prices`` module so they
run, deterministically, whether or not the package is installed.
"""
import sys
import types

import pytest

from cheetahclaws import providers, quota
from cheetahclaws.providers import COSTS, PROVIDERS, calc_cost, model_rates

M = 1_000_000


# ── A fake llm_prices module ─────────────────────────────────────────────

class _Row:
    def __init__(self, provider, input, output, cache_read=None, cache_write_5m=None):
        self.provider, self.input, self.output = provider, input, output
        self.cache_read, self._cw = cache_read, cache_write_5m

    def rate(self, name, ttl=None):
        assert (name, ttl) == ("cache_write", "5m")
        return self._cw


def _install_fake(monkeypatch, table=None, raises=None):
    mod = types.ModuleType("llm_prices")

    def lookup(model):
        if raises:
            raise raises
        return (table or {}).get(model)

    mod.lookup = lookup
    monkeypatch.setitem(sys.modules, "llm_prices", mod)
    return mod


@pytest.fixture
def no_package(monkeypatch):
    # None in sys.modules makes `import llm_prices` raise ImportError.
    monkeypatch.setitem(sys.modules, "llm_prices", None)


# ── COSTS: no package needed ─────────────────────────────────────────────

@pytest.mark.parametrize("model", [
    "gpt-5", "gpt-5-mini", "gpt-5-nano", "gpt-4.1", "gpt-4.1-mini", "gpt-4-turbo",
    "o3", "o4-mini", "o1", "claude-opus-4-5", "claude-sonnet-4-5",
])
def test_models_offered_in_providers_are_no_longer_free(no_package, model):
    assert calc_cost(model, M, M) > 0


def test_every_first_party_model_in_providers_has_a_costs_row():
    for prov in ("anthropic", "openai", "gemini"):
        for model in PROVIDERS[prov]["models"]:
            assert model in COSTS, f"{prov} offers {model} but COSTS has no row"


def test_list_prices(no_package):
    assert calc_cost("claude-opus-4-6", M, M) == pytest.approx(5 + 25)
    assert calc_cost("claude-haiku-4-5-20251001", M, M) == pytest.approx(1 + 5)
    assert calc_cost("gpt-5", M, M) == pytest.approx(1.25 + 10)
    assert calc_cost("gemini-2.5-pro", M, M) == pytest.approx(1.25 + 10)


def test_gateway_routes_price_like_the_upstream_model(no_package):
    direct = calc_cost("claude-sonnet-4-6", M, M)
    assert calc_cost("openrouter/anthropic/claude-sonnet-4-6", M, M) == pytest.approx(direct)


def test_anthropic_cache_multipliers(no_package):
    # Sonnet 4.6: cache read $0.30, 5-minute cache write $3.75 per 1M.
    assert calc_cost("claude-sonnet-4-6", 0, 0, M, 0) == pytest.approx(0.30)
    assert calc_cost("claude-sonnet-4-6", 0, 0, 0, M) == pytest.approx(3.75)


def test_other_providers_keep_their_costs_rows(no_package):
    assert model_rates("deepseek-v4-flash") == COSTS["deepseek-v4-flash"]
    assert model_rates("nim/meta/llama-3.3-70b-instruct") == (0.0, 0.0)
    assert model_rates("qwen-max") == COSTS["qwen-max"]
    assert model_rates("not-a-model") == (0.0, 0.0)


def test_cost_budget_room_uses_the_output_price(no_package):
    with quota._lock:
        quota._sess_cost["lp"] = 0.0
    # gpt-5 output is $10 per 1M: $0.10 leaves 10k output tokens. It used to
    # return None (no cost cap applied) because gpt-5 had no COSTS row.
    room = quota.output_room("lp", {"model": "gpt-5", "session_cost_budget": 0.10})
    assert room == 10_000


def test_cost_budget_room_follows_gateway_routes(no_package):
    # output_room used to look up COSTS by bare_model only, so a gateway
    # route ("openrouter/openai/gpt-5") got no cost cap at all.
    with quota._lock:
        quota._sess_cost["lp-gw"] = 0.0
    room = quota.output_room("lp-gw", {"model": "openrouter/openai/gpt-5",
                                       "session_cost_budget": 0.10})
    assert room == 10_000


# ── llm-prices fallback (fake module) ────────────────────────────────────

def test_package_prices_first_party_models_missing_from_costs(monkeypatch):
    _install_fake(monkeypatch, {"gpt-9": _Row("openai", 3.0, 12.0)})
    assert "gpt-9" not in COSTS
    assert model_rates("gpt-9") == (3.0, 12.0)
    assert calc_cost("gpt-9", M, M) == pytest.approx(15.0)
    assert calc_cost("openrouter/openai/gpt-9", M, M) == pytest.approx(15.0)


def test_costs_row_wins_over_the_package(monkeypatch):
    # A price fixed in COSTS must not be overridden by a package upgrade.
    _install_fake(monkeypatch, {"gpt-5": _Row("openai", 99.0, 99.0)})
    assert model_rates("gpt-5") == COSTS["gpt-5"]
    assert calc_cost("gpt-5", M, M) == pytest.approx(1.25 + 10)


def test_package_never_prices_other_providers(monkeypatch):
    # A reseller/open-weight row must not put a price on a local model.
    _install_fake(monkeypatch, {"gemma3": _Row("groq", 0.5, 0.5)})
    assert model_rates("ollama/gemma3") == (0.0, 0.0)
    assert calc_cost("ollama/gemma3", M, M) == 0.0


def test_package_rows_without_prices_are_ignored(monkeypatch):
    _install_fake(monkeypatch, {"text-embedding-9": _Row("openai", 0.02, None)})
    assert model_rates("text-embedding-9") == (0.0, 0.0)


def test_package_published_cache_rates(monkeypatch):
    _install_fake(monkeypatch, {"claude-new": _Row("anthropic", 4.0, 20.0,
                                                   cache_read=0.1, cache_write_5m=7.0)})
    assert calc_cost("claude-new", 0, 0, M, 0) == pytest.approx(0.1)
    assert calc_cost("claude-new", 0, 0, 0, M) == pytest.approx(7.0)


def test_package_without_cache_rates_uses_multipliers(monkeypatch):
    _install_fake(monkeypatch, {"claude-new": _Row("anthropic", 4.0, 20.0)})
    assert calc_cost("claude-new", 0, 0, M, 0) == pytest.approx(0.4)
    assert calc_cost("claude-new", 0, 0, 0, M) == pytest.approx(5.0)


def test_a_broken_package_never_breaks_cost_math(monkeypatch):
    _install_fake(monkeypatch, raises=RuntimeError("incompatible release"))
    assert model_rates("gpt-9") == (0.0, 0.0)
    assert calc_cost("gpt-9", M, M) == 0.0
    assert calc_cost("gpt-5", M, M) == pytest.approx(1.25 + 10)


def test_without_the_package_costs_rows_still_apply(no_package):
    assert providers._list_price("gpt-5") is None
    assert model_rates("gpt-4o") == COSTS["gpt-4o"]


# ── The real package, when installed (pip install cheetahclaws[pricing]) ─

def test_real_package_agrees_with_costs_for_listed_models():
    llm_prices = pytest.importorskip("llm_prices")
    for model in ("claude-opus-4-6", "claude-sonnet-4-6", "gpt-5", "gpt-4.1", "o3",
                  "gemini-2.5-pro"):
        row = llm_prices.lookup(model)
        assert row is not None, model
        assert (float(row.input), float(row.output)) == pytest.approx(COSTS[model]), model
