"""Tests for the TrustedRouter provider entry + multi-level model routing.

TrustedRouter serves many vendors' models behind one OpenAI-compatible
endpoint. Like OpenRouter, the first segment of
`trustedrouter/<vendor>/<model>` is the provider and the rest is passed through
verbatim as the model ID (`trustedrouter/deepseek/deepseek-v4-flash`).
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from cheetahclaws.providers import (
    PROVIDERS, AssistantTurn, TextChunk,
    bare_model, detect_provider, stream,
)


# ── Provider registration ────────────────────────────────────────────────


def test_trustedrouter_provider_entry_present():
    assert "trustedrouter" in PROVIDERS
    e = PROVIDERS["trustedrouter"]
    assert e["type"] == "openai"
    assert e["base_url"] == "https://api.trustedrouter.com/v1"
    assert e["api_key_env"] == "TRUSTEDROUTER_API_KEY"
    assert len(e["models"]) >= 5, "expect a curated model list for the /model picker"


@pytest.mark.parametrize("model_id,expected_bare", [
    ("trustedrouter/deepseek/deepseek-v4-flash", "deepseek/deepseek-v4-flash"),
    ("trustedrouter/z-ai/glm-5.4",                "z-ai/glm-5.4"),
    ("trustedrouter/openai/gpt-6.2-sol",           "openai/gpt-6.2-sol"),
])
def test_trustedrouter_routing_strips_only_first_segment(model_id, expected_bare):
    """`trustedrouter/<vendor>/<model>` must route to trustedrouter and
    keep the rest verbatim, including the vendor segment."""
    assert detect_provider(model_id) == "trustedrouter"
    assert bare_model(model_id) == expected_bare


def _fake_stream(captured):
    def fake_stream(api_key, base_url, model, system, messages, tool_schemas, config):
        captured["api_key"] = api_key
        captured["base_url"] = base_url
        captured["model"] = model
        captured["config"] = config
        yield TextChunk("hi")
        yield AssistantTurn("hi", [], in_tokens=1, out_tokens=1)
    return fake_stream


@pytest.mark.parametrize("model_id,expected_model", [
    ("trustedrouter/deepseek/deepseek-v4-flash", "deepseek/deepseek-v4-flash"),
    ("trustedrouter/qwen/qwen4-max",              "qwen/qwen4-max"),
])
def test_stream_dispatches_to_trustedrouter_endpoint(monkeypatch, model_id, expected_model):
    """`stream()` must resolve trustedrouter/... to the TrustedRouter base_url and pass
    the model ID through unchanged, using the trustedrouter_api_key."""
    captured = {}
    monkeypatch.setattr("cheetahclaws.providers.stream_openai_compat",
                        _fake_stream(captured))

    cfg = {"trustedrouter_api_key": "tr_test_123"}
    events = list(stream(model_id, "sys", [], [], cfg))

    assert captured["api_key"] == "tr_test_123"
    assert captured["base_url"] == "https://api.trustedrouter.com/v1"
    assert captured["model"] == expected_model
    assert "_openrouter_provider" not in captured["config"]
    assert any(isinstance(ev, AssistantTurn) for ev in events)


def test_trustedrouter_api_key_from_env(monkeypatch):
    captured = {}
    monkeypatch.setattr("cheetahclaws.providers.stream_openai_compat",
                        _fake_stream(captured))
    monkeypatch.setenv("TRUSTEDROUTER_API_KEY", "tr_env_456")

    list(stream("trustedrouter/z-ai/glm-5.4", "sys", [], [], {}))

    assert captured["api_key"] == "tr_env_456"


# ── Provider identity must survive the prefix strip ──────────────────────


def _capture_request(monkeypatch):
    """Patch openai.OpenAI and return the dict that receives create()'s kwargs."""
    captured: dict = {}

    class FakeCompletions:
        def create(self, **kwargs):
            captured["kwargs"] = kwargs
            return []

    class FakeChat:
        completions = FakeCompletions()

    class FakeOpenAI:
        def __init__(self, *args, **kwargs):
            captured["client"] = kwargs
            self.chat = FakeChat

    monkeypatch.setattr("openai.OpenAI", FakeOpenAI)
    return captured


def test_trustedrouter_deepseek_route_omits_deepseek_only_fields(monkeypatch):
    """A trustedrouter/deepseek/... route must not pick up the DeepSeek API
    fields (extra_body.thinking, reasoning_effort)."""
    captured = _capture_request(monkeypatch)

    list(stream(
        "trustedrouter/deepseek/deepseek-v4-flash", "sys", [], [],
        {"trustedrouter_api_key": "tr_test_x", "thinking": False,
         "reasoning_effort": "high"},
    ))

    kwargs = captured["kwargs"]
    assert "thinking" not in (kwargs.get("extra_body") or {})
    assert "reasoning_effort" not in kwargs
    assert captured["client"]["base_url"] == "https://api.trustedrouter.com/v1"


def test_trustedrouter_uses_max_tokens_and_its_own_cap(monkeypatch):
    """A route whose vendor segment is "openai" must send `max_tokens`, not
    the OpenAI-only `max_completion_tokens`, capped by the trustedrouter entry."""
    captured = _capture_request(monkeypatch)

    list(stream("trustedrouter/openai/gpt-6.2-sol", "sys", [], [],
                {"trustedrouter_api_key": "tr_test_x", "max_tokens": 64000}))

    kwargs = captured["kwargs"]
    assert "max_completion_tokens" not in kwargs
    assert kwargs["max_tokens"] <= PROVIDERS["trustedrouter"]["max_completion_tokens"]


def test_only_trustedrouter_requests_carry_the_app_title(monkeypatch):
    captured = _capture_request(monkeypatch)

    list(stream("trustedrouter/deepseek/deepseek-v4-flash", "sys", [], [],
                {"trustedrouter_api_key": "k"}))
    assert captured["client"]["default_headers"] == {"X-Title": "CheetahClaws"}

    list(stream("openrouter/deepseek/deepseek-v4-flash", "sys", [], [],
                {"openrouter_api_key": "k"}))
    assert "default_headers" not in captured["client"]
