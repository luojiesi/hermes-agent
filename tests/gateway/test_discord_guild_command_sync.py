"""Tests for the discord guild-scoped instant slash-command sync feature.

Verifies _read_command_sync_guild() correctly parses the
discord.command_sync_guild config option and falls back to None (global
sync) for missing/empty/malformed values.
"""
from unittest.mock import patch

import plugins.platforms.discord.adapter as adapter


def _with_config(cfg):
    """Patch read_raw_config used inside _read_command_sync_guild."""
    return patch("hermes_cli.config.read_raw_config", return_value=cfg)


def test_valid_guild_id_int():
    with _with_config({"discord": {"command_sync_guild": 1485870804657766502}}):
        assert adapter._read_command_sync_guild() == 1485870804657766502


def test_valid_guild_id_numeric_string():
    with _with_config({"discord": {"command_sync_guild": "1485870804657766502"}}):
        assert adapter._read_command_sync_guild() == 1485870804657766502


def test_missing_key_returns_none():
    with _with_config({"discord": {}}):
        assert adapter._read_command_sync_guild() is None


def test_no_discord_section_returns_none():
    with _with_config({}):
        assert adapter._read_command_sync_guild() is None


def test_empty_string_returns_none():
    with _with_config({"discord": {"command_sync_guild": ""}}):
        assert adapter._read_command_sync_guild() is None


def test_none_value_returns_none():
    with _with_config({"discord": {"command_sync_guild": None}}):
        assert adapter._read_command_sync_guild() is None


def test_malformed_value_returns_none():
    with _with_config({"discord": {"command_sync_guild": "not-a-number"}}):
        assert adapter._read_command_sync_guild() is None


def test_zero_or_negative_returns_none():
    with _with_config({"discord": {"command_sync_guild": 0}}):
        assert adapter._read_command_sync_guild() is None
    with _with_config({"discord": {"command_sync_guild": -5}}):
        assert adapter._read_command_sync_guild() is None


def test_config_read_exception_returns_none():
    with patch("hermes_cli.config.read_raw_config", side_effect=RuntimeError("boom")):
        assert adapter._read_command_sync_guild() is None
