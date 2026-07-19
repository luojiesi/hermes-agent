"""Tests for the /geminiflash emergency model-switch command.

This fork feature rewrites config.yaml to point Hermes at Gemini 2.5 Flash
through Google's OpenAI-compatible endpoint, so the user can recover when
both Anthropic and OpenAI providers are down. It must work WITHOUT calling
an LLM (pure config + env mutation).
"""

import os

import pytest
import yaml

from gateway.config import Platform
from gateway.platforms.base import MessageEvent
from gateway.session import SessionSource


GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"


def _make_event(text: str = "/geminiflash") -> MessageEvent:
    return MessageEvent(
        text=text,
        source=SessionSource(
            platform=Platform.DISCORD,
            chat_id="chat-1",
            user_id="user-1",
            user_name="tester",
            chat_type="dm",
        ),
    )


def _make_runner():
    from gateway.run import GatewayRunner

    return object.__new__(GatewayRunner)


# --- Command registration ---------------------------------------------------

def test_geminiflash_is_registered():
    from hermes_cli.commands import resolve_command

    cmd = resolve_command("geminiflash")
    assert cmd is not None
    assert cmd.name == "geminiflash"


def test_gf_alias_resolves_to_geminiflash():
    """The short `gf` alias must resolve to the same command."""
    from hermes_cli.commands import resolve_command

    cmd = resolve_command("gf")
    assert cmd is not None
    assert cmd.name == "geminiflash"


# --- Gateway handler behavior ----------------------------------------------

@pytest.mark.asyncio
async def test_geminiflash_errors_without_api_key(monkeypatch, tmp_path):
    """With no GEMINI_API_KEY set, the command must refuse and not touch config."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    config_path = tmp_path / "config.yaml"
    monkeypatch.setattr("gateway.run._hermes_home", tmp_path)

    result = await _make_runner()._handle_geminiflash_command(_make_event())

    assert "GEMINI_API_KEY" in result
    assert not config_path.exists()


@pytest.mark.asyncio
async def test_geminiflash_rewrites_config_and_env(monkeypatch, tmp_path):
    """Happy path: writes gemini-2.5-flash + custom endpoint into config.yaml
    and exports the OpenAI-compatible env vars for in-process pickup."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-123")
    monkeypatch.setattr("gateway.run._hermes_home", tmp_path)

    # Seed an existing config to prove we merge, not clobber unrelated keys.
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        yaml.dump({"model": {"default": "claude-opus-4", "provider": "anthropic"},
                   "unrelated": {"keep": "me"}})
    )

    # Clear env vars the handler is expected to set.
    for var in ("HERMES_MODEL", "HERMES_INFERENCE_PROVIDER",
                "OPENAI_BASE_URL", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)

    result = await _make_runner()._handle_geminiflash_command(_make_event())

    # config.yaml rewritten correctly
    cfg = yaml.safe_load(config_path.read_text())
    assert cfg["model"]["default"] == "gemini-2.5-flash"
    assert cfg["model"]["provider"] == "custom"
    assert cfg["custom_endpoint"]["base_url"] == GEMINI_BASE_URL
    assert cfg["custom_endpoint"]["api_key_env"] == "GEMINI_API_KEY"
    # unrelated config preserved
    assert cfg["unrelated"]["keep"] == "me"

    # env vars exported for immediate effect
    assert os.environ["HERMES_MODEL"] == "gemini-2.5-flash"
    assert os.environ["HERMES_INFERENCE_PROVIDER"] == "custom"
    assert os.environ["OPENAI_BASE_URL"] == GEMINI_BASE_URL
    assert os.environ["OPENAI_API_KEY"] == "test-key-123"

    # status message reflects the old model it replaced
    assert "claude-opus-4" in result
    assert "gemini-2.5-flash" in result


@pytest.mark.asyncio
async def test_geminiflash_creates_config_when_missing(monkeypatch, tmp_path):
    """When no config.yaml exists yet, the command creates one from scratch."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-123")
    monkeypatch.setattr("gateway.run._hermes_home", tmp_path)
    config_path = tmp_path / "config.yaml"
    assert not config_path.exists()

    await _make_runner()._handle_geminiflash_command(_make_event())

    cfg = yaml.safe_load(config_path.read_text())
    assert cfg["model"]["default"] == "gemini-2.5-flash"
    assert cfg["custom_endpoint"]["base_url"] == GEMINI_BASE_URL
