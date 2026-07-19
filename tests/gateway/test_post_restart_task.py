"""Tests for the post-restart task execution feature.

Before a gateway restart, a task can be queued at ~/.hermes/.post_restart_task.json.
On the next boot, _execute_post_restart_task() reads it, deletes it immediately
(so a crash-loop can't re-run it forever), and runs the prompt through an agent,
delivering the result to the resolved target.

These tests exercise the file lifecycle + delivery-target resolution without
spinning up a real AIAgent (the agent call is patched).
"""

import json

import pytest


def _make_runner():
    from gateway.run import GatewayRunner

    return object.__new__(GatewayRunner)


@pytest.mark.asyncio
async def test_noop_when_no_task_file(monkeypatch, tmp_path):
    """With no queued task file, the method must return quietly."""
    monkeypatch.setattr("gateway.run._hermes_home", tmp_path)
    runner = _make_runner()
    # Should not raise even though runner has no adapters/session_store set up.
    await runner._execute_post_restart_task()
    assert not (tmp_path / ".post_restart_task.json").exists()


@pytest.mark.asyncio
async def test_corrupt_task_file_is_deleted(monkeypatch, tmp_path):
    """A malformed JSON task file must be deleted and must not raise."""
    monkeypatch.setattr("gateway.run._hermes_home", tmp_path)
    task_path = tmp_path / ".post_restart_task.json"
    task_path.write_text("{ this is not valid json")

    runner = _make_runner()
    await runner._execute_post_restart_task()

    # File deleted so a restart loop can't keep choking on it.
    assert not task_path.exists()


@pytest.mark.asyncio
async def test_empty_prompt_does_not_execute(monkeypatch, tmp_path):
    """A task with an empty prompt deletes the file but runs no agent."""
    monkeypatch.setattr("gateway.run._hermes_home", tmp_path)
    task_path = tmp_path / ".post_restart_task.json"
    task_path.write_text(json.dumps({"prompt": "", "deliver": "origin"}))

    called = {"to_thread": False}

    async def _fake_to_thread(fn, *a, **k):
        called["to_thread"] = True
        return "should not run"

    monkeypatch.setattr("gateway.run.asyncio.to_thread", _fake_to_thread)

    runner = _make_runner()
    await runner._execute_post_restart_task()

    assert not task_path.exists()
    assert called["to_thread"] is False


@pytest.mark.asyncio
async def test_task_file_deleted_before_execution(monkeypatch, tmp_path):
    """The task file must be gone the moment the prompt starts running —
    proving a crash mid-execution cannot re-trigger the task on next boot."""
    monkeypatch.setattr("gateway.run._hermes_home", tmp_path)
    monkeypatch.setattr("gateway.run.asyncio.sleep", _noop_sleep)
    task_path = tmp_path / ".post_restart_task.json"
    task_path.write_text(json.dumps({
        "prompt": "do the thing",
        "deliver": "discord:chat-123",
    }))

    file_gone_at_exec = {"value": None}

    async def _fake_to_thread(fn, *a, **k):
        # By the time the agent runs, the task file must already be deleted.
        file_gone_at_exec["value"] = not task_path.exists()
        return "agent result"

    monkeypatch.setattr("gateway.run.asyncio.to_thread", _fake_to_thread)

    runner = _make_runner()
    # No adapters → delivery is skipped, but execution path still runs.
    runner.adapters = {}
    runner._session_db = None

    await runner._execute_post_restart_task()

    assert not task_path.exists()
    assert file_gone_at_exec["value"] is True


@pytest.mark.asyncio
async def test_explicit_platform_chat_delivery(monkeypatch, tmp_path):
    """deliver='discord:chat-123' must send the agent result to that chat."""
    monkeypatch.setattr("gateway.run._hermes_home", tmp_path)
    monkeypatch.setattr("gateway.run.asyncio.sleep", _noop_sleep)
    task_path = tmp_path / ".post_restart_task.json"
    task_path.write_text(json.dumps({
        "prompt": "summarize inbox",
        "deliver": "discord:chat-123",
    }))

    async def _fake_to_thread(fn, *a, **k):
        return "here is your summary"

    monkeypatch.setattr("gateway.run.asyncio.to_thread", _fake_to_thread)

    sent = []

    class _FakeAdapter:
        home_chat_id = "home-x"

        async def send(self, chat_id, text):
            sent.append((chat_id, text))

    # Adapter keyed by an object whose .value == "discord"
    class _P:
        value = "discord"

    runner = _make_runner()
    runner.adapters = {_P(): _FakeAdapter()}
    runner._session_db = None

    await runner._execute_post_restart_task()

    assert len(sent) == 1
    chat_id, text = sent[0]
    assert chat_id == "chat-123"
    assert "here is your summary" in text


async def _noop_sleep(*a, **k):
    return None
