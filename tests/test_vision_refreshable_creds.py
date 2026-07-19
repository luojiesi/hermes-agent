"""Tests for vision/auxiliary-client preferring refreshable Claude Code creds.

Bug: the credential pool handed _try_anthropic() the raw ANTHROPIC_TOKEN
env value, which could be a STALE OAuth setup token. That bypassed
resolve_anthropic_token()'s prefer-refreshable logic, so vision_analyze
401'd even though a valid refreshable credential sat in
~/.claude/.credentials.json.

Fix: when a pool entry provides an OAuth token, _try_anthropic() now runs
the same _prefer_refreshable_claude_code_token() check and swaps in the
refreshable credential.
"""

import time

import pytest

# Realistic token shapes for _is_oauth_token():
#   sk-ant-oat-*  → OAuth setup token  (is_oauth = True)
#   sk-ant-api-*  → console API key    (is_oauth = False)
STALE_OAUTH = "sk-ant-oat-STALE-0001"
FRESH_OAUTH = "sk-ant-oat-FRESH-0002"
CONSOLE_KEY = "sk-ant-api-CONSOLE-0003"


def _valid_creds(access_token=FRESH_OAUTH, refresh="refresh-abc"):
    creds = {
        "accessToken": access_token,
        # far-future expiry (ms) so is_claude_code_token_valid() passes
        "expiresAt": int((time.time() + 3600) * 1000),
    }
    if refresh is not None:
        creds["refreshToken"] = refresh
    return creds


# --- The prefer-refreshable primitive (pure function) -----------------------

def test_prefers_refreshable_over_stale_oauth_env_token():
    """A stale OAuth env token must be replaced by the valid Claude Code token."""
    from agent.anthropic_adapter import _prefer_refreshable_claude_code_token

    preferred = _prefer_refreshable_claude_code_token(STALE_OAUTH, _valid_creds())
    assert preferred == FRESH_OAUTH


def test_no_swap_when_env_token_is_plain_api_key():
    """A regular sk-ant-api console key is NOT OAuth — leave it untouched."""
    from agent.anthropic_adapter import _prefer_refreshable_claude_code_token

    assert _prefer_refreshable_claude_code_token(CONSOLE_KEY, _valid_creds()) is None


def test_no_swap_without_refresh_token():
    """No refreshToken in creds → nothing to prefer, keep the env token."""
    from agent.anthropic_adapter import _prefer_refreshable_claude_code_token

    creds = _valid_creds(refresh=None)
    assert _prefer_refreshable_claude_code_token(STALE_OAUTH, creds) is None


# --- Integration: _try_anthropic wires the swap in --------------------------

def test_try_anthropic_swaps_pool_token_for_refreshable(monkeypatch):
    """When the pool hands over a stale OAuth token but a refreshable Claude
    Code credential exists, the built client must use the refreshable token."""
    import agent.auxiliary_client as ac

    monkeypatch.setattr(ac, "_select_pool_entry", lambda provider: (True, {"id": "e1"}))
    monkeypatch.setattr(ac, "_pool_runtime_api_key", lambda entry: STALE_OAUTH)
    monkeypatch.setattr(
        "agent.anthropic_adapter.read_claude_code_credentials", lambda: _valid_creds()
    )

    captured = {}

    def _fake_build(token, base_url):
        captured["token"] = token
        return object()  # stand-in real client

    monkeypatch.setattr("agent.anthropic_adapter.build_anthropic_client", _fake_build)

    client, model = ac._try_anthropic()

    assert client is not None
    assert captured["token"] == FRESH_OAUTH, (
        f"expected refreshable token to win, got {captured['token']!r}"
    )


def test_try_anthropic_keeps_pool_token_when_no_creds(monkeypatch):
    """No Claude Code credential file → keep whatever the pool provided."""
    import agent.auxiliary_client as ac

    monkeypatch.setattr(ac, "_select_pool_entry", lambda provider: (True, {"id": "e1"}))
    monkeypatch.setattr(ac, "_pool_runtime_api_key", lambda entry: STALE_OAUTH)
    monkeypatch.setattr(
        "agent.anthropic_adapter.read_claude_code_credentials", lambda: None
    )

    captured = {}

    def _fake_build(token, base_url):
        captured["token"] = token
        return object()

    monkeypatch.setattr("agent.anthropic_adapter.build_anthropic_client", _fake_build)

    client, model = ac._try_anthropic()

    assert client is not None
    assert captured["token"] == STALE_OAUTH
