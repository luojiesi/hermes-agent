"""Tests for Discord reply-target-aware inbound filtering.

The production logic lives inline in the on_message handler in
plugins/platforms/discord/adapter.py. Following the pattern of
test_discord_bot_filter.py, this test mirrors the exact decision predicate
as a standalone function and exercises the full decision table, so a change
to the predicate's intent will fail loudly.

Decision table (non-DM messages that are replies):
  - reply to another user (not us, not the sender)  -> silent  (return)
  - reply to the bot itself                          -> respond (fall through)
  - reply to one's own earlier message               -> respond (fall through)
  - not a reply / no resolved author                 -> respond (fall through)
"""
from unittest.mock import MagicMock

BOT_UID = 99999
SENDER_UID = 12345
OTHER_UID = 55555


def _reply_target_says_silent(ref_author_id, sender_id, bot_uid=BOT_UID):
    """Mirror of the inline reply-target predicate in adapter.on_message.

    Returns True when the message should be silently dropped.
    """
    return (
        ref_author_id is not None
        and ref_author_id != bot_uid
        and ref_author_id != sender_id
    )


def _make_reply_message(*, ref_author_id, sender_id=SENDER_UID):
    """Build a mock message that is a reply to a message by ref_author_id."""
    msg = MagicMock()
    msg.author.id = sender_id
    if ref_author_id is None:
        msg.reference = None
    else:
        ref_author = MagicMock()
        ref_author.id = ref_author_id
        resolved = MagicMock()
        resolved.author = ref_author
        msg.reference.resolved = resolved
    return msg


def _decide(msg, bot_uid=BOT_UID):
    ref = getattr(msg, "reference", None)
    resolved = getattr(ref, "resolved", None) if ref else None
    ref_author = getattr(resolved, "author", None) if resolved else None
    ref_author_id = getattr(ref_author, "id", None) if ref_author else None
    sender_id = getattr(msg.author, "id", None)
    return _reply_target_says_silent(ref_author_id, sender_id, bot_uid)


def test_reply_to_other_user_is_silent():
    msg = _make_reply_message(ref_author_id=OTHER_UID)
    assert _decide(msg) is True  # silent


def test_reply_to_bot_responds():
    msg = _make_reply_message(ref_author_id=BOT_UID)
    assert _decide(msg) is False  # respond


def test_reply_to_own_message_responds():
    msg = _make_reply_message(ref_author_id=SENDER_UID)
    assert _decide(msg) is False  # respond (normal follow-up)


def test_non_reply_responds():
    msg = _make_reply_message(ref_author_id=None)
    assert _decide(msg) is False  # respond (no reply reference)


def test_predicate_direct_table():
    # reply to other -> silent
    assert _reply_target_says_silent(OTHER_UID, SENDER_UID) is True
    # reply to bot -> respond
    assert _reply_target_says_silent(BOT_UID, SENDER_UID) is False
    # reply to self -> respond
    assert _reply_target_says_silent(SENDER_UID, SENDER_UID) is False
    # no reference -> respond
    assert _reply_target_says_silent(None, SENDER_UID) is False


def test_production_predicate_present_in_source():
    """Guard: the inline reply-target predicate must exist in the adapter
    source so the mirror above stays representative. If upstream refactors
    the handler, this fails and prompts re-verification.
    """
    import inspect
    import plugins.platforms.discord.adapter as adapter
    src = inspect.getsource(adapter)
    assert "_ref_author_id != _bot_uid" in src
    assert "_ref_author_id != _sender_id" in src
    assert "Reply-target filtering" in src
