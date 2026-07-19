"""Tests for the Discord /history slash command.

/history loads recent channel messages into Hermes context so the agent can
"see" what was said in the channel (Hermes otherwise only receives messages
addressed to it). The handler fetches channel history, skips the /history
invocation itself, orders oldest-first, formats the lines, injects them as a
TEXT MessageEvent, and hands that to handle_message().
"""

import types

import pytest

from gateway.platforms.base import MessageType


# --- Lightweight async fakes for the discord.py surface ---------------------

class _FakeAuthor:
    def __init__(self, name):
        self.display_name = name


class _FakeInteractionMeta:
    def __init__(self, name):
        self.name = name


class _FakeMessage:
    def __init__(self, author, content, ts, interaction_name=None):
        self.author = _FakeAuthor(author)
        self.content = content
        self.created_at = ts
        self.interaction = _FakeInteractionMeta(interaction_name) if interaction_name else None


class _FakeHistory:
    """Async iterator returned by channel.history(...)."""
    def __init__(self, messages):
        # channel.history(oldest_first=False) yields newest-first
        self._messages = list(reversed(messages))

    def __aiter__(self):
        async def gen():
            for m in self._messages:
                yield m
        return gen()


class _FakeChannel:
    def __init__(self, messages):
        self._messages = messages
        self.history_calls = []

    def history(self, limit=None, oldest_first=False):
        self.history_calls.append({"limit": limit, "oldest_first": oldest_first})
        return _FakeHistory(self._messages)


class _FakeResponse:
    async def send(self, *a, **k):
        pass


class _FakeFollowup:
    def __init__(self):
        self.sent = []

    async def send(self, content, ephemeral=False):
        self.sent.append({"content": content, "ephemeral": ephemeral})


class _FakeInteraction:
    def __init__(self, channel):
        self.channel = channel
        self.response = _FakeResponse()
        self.followup = _FakeFollowup()


def _dt(hour, minute):
    import datetime
    return datetime.datetime(2026, 7, 18, hour, minute, 0)


def _make_adapter():
    """Build a DiscordAdapter shell without running __init__."""
    from plugins.platforms.discord.adapter import DiscordAdapter
    adapter = object.__new__(DiscordAdapter)
    return adapter


# --- Tests ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_history_none_channel_reports_error():
    adapter = _make_adapter()
    interaction = _FakeInteraction(channel=None)

    await adapter._handle_history_slash(interaction, limit=30)

    assert interaction.followup.sent
    assert "Could not access channel" in interaction.followup.sent[0]["content"]


@pytest.mark.asyncio
async def test_history_empty_channel_reports_no_messages():
    adapter = _make_adapter()
    interaction = _FakeInteraction(channel=_FakeChannel([]))

    await adapter._handle_history_slash(interaction, limit=30)

    assert any("No messages found" in s["content"] for s in interaction.followup.sent)


@pytest.mark.asyncio
async def test_history_injects_ordered_context(monkeypatch):
    """Happy path: messages formatted oldest-first, /history invocation skipped,
    injected as a TEXT event through handle_message()."""
    adapter = _make_adapter()

    msgs = [
        _FakeMessage("Alice", "first message", _dt(9, 0)),
        _FakeMessage("Bob", "second message", _dt(9, 5)),
        # the /history slash invocation itself must be skipped
        _FakeMessage("Jiesi", "", _dt(9, 6), interaction_name="history"),
    ]
    channel = _FakeChannel(msgs)
    interaction = _FakeInteraction(channel=channel)

    # Stub _build_slash_event to return a mutable event carrier
    built = {}

    def _fake_build(inter, text):
        ev = types.SimpleNamespace(message_type=None, text=text)
        built["event"] = ev
        return ev

    adapter._build_slash_event = _fake_build

    handled = {}

    async def _fake_handle(event):
        handled["event"] = event

    adapter.handle_message = _fake_handle

    await adapter._handle_history_slash(interaction, limit=30)

    # handle_message was called with the injected event
    assert "event" in handled
    injected = handled["event"]
    assert injected.message_type == MessageType.TEXT

    # Context text has both real messages, oldest first, and skipped the invocation
    text = built["event"].text
    assert "first message" in text
    assert "second message" in text
    assert text.index("first message") < text.index("second message")
    assert "Alice" in text and "Bob" in text
    # Only 2 messages counted (invocation skipped)
    assert "last 2 messages" in text

    # User got the ephemeral confirmation
    assert any("Loaded 2 messages" in s["content"] for s in interaction.followup.sent)


@pytest.mark.asyncio
async def test_history_requests_limit_plus_one(monkeypatch):
    """The handler over-fetches by one so skipping the invocation still yields
    the requested count."""
    adapter = _make_adapter()
    channel = _FakeChannel([_FakeMessage("Alice", "hi", _dt(9, 0))])
    interaction = _FakeInteraction(channel=channel)

    adapter._build_slash_event = lambda inter, text: types.SimpleNamespace(message_type=None, text=text)

    async def _fake_handle(event):
        pass

    adapter.handle_message = _fake_handle

    await adapter._handle_history_slash(interaction, limit=30)

    assert channel.history_calls
    assert channel.history_calls[0]["limit"] == 31
    assert channel.history_calls[0]["oldest_first"] is False
