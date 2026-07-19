"""Tests for config-driven local Whisper device/compute_type selection.

_load_local_whisper_model() must honor stt.local.device and
stt.local.compute_type from config.yaml (so a CPU-only host can pin
device='cpu'/compute_type='int8' and skip a doomed CUDA probe), while
still preserving upstream's CUDA→CPU graceful fallback when 'auto' is used
on a box whose ctranslate2 wheel ships CUDA libs but lacks the runtime.
"""

import sys
import types

import pytest


def _install_fake_whisper(monkeypatch, fail_first_with=None):
    """Install a fake faster_whisper module capturing WhisperModel(**kwargs).

    Returns a list that records each construction's (args, kwargs). If
    fail_first_with is set, the first construction raises that exception.
    """
    calls = []
    state = {"first": True}

    class _FakeWhisperModel:
        def __init__(self, model_name, device=None, compute_type=None):
            calls.append({"model": model_name, "device": device, "compute_type": compute_type})
            if fail_first_with is not None and state["first"]:
                state["first"] = False
                raise fail_first_with

    fake_mod = types.ModuleType("faster_whisper")
    fake_mod.WhisperModel = _FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_mod)
    return calls


def test_honors_explicit_cpu_int8_from_config(monkeypatch):
    import tools.transcription_tools as tt

    calls = _install_fake_whisper(monkeypatch)
    monkeypatch.setattr(
        tt, "_load_stt_config",
        lambda: {"local": {"device": "cpu", "compute_type": "int8"}},
    )

    tt._load_local_whisper_model("large-v3-turbo")

    assert len(calls) == 1
    assert calls[0]["device"] == "cpu"
    assert calls[0]["compute_type"] == "int8"
    assert calls[0]["model"] == "large-v3-turbo"


def test_defaults_to_auto_when_config_absent(monkeypatch):
    import tools.transcription_tools as tt

    calls = _install_fake_whisper(monkeypatch)
    monkeypatch.setattr(tt, "_load_stt_config", lambda: {})

    tt._load_local_whisper_model("base")

    assert calls[0]["device"] == "auto"
    assert calls[0]["compute_type"] == "auto"


def test_empty_string_device_falls_back_to_auto(monkeypatch):
    """A blank device value in config must not be passed through verbatim."""
    import tools.transcription_tools as tt

    calls = _install_fake_whisper(monkeypatch)
    monkeypatch.setattr(
        tt, "_load_stt_config",
        lambda: {"local": {"device": "", "compute_type": ""}},
    )

    tt._load_local_whisper_model("base")

    assert calls[0]["device"] == "auto"
    assert calls[0]["compute_type"] == "auto"


def test_cuda_failure_falls_back_to_cpu_int8(monkeypatch):
    """With device='auto' and a CUDA-lib load failure, we retry on cpu/int8."""
    import tools.transcription_tools as tt

    cuda_err = RuntimeError("Unable to load libcublas.so.12")
    calls = _install_fake_whisper(monkeypatch, fail_first_with=cuda_err)
    monkeypatch.setattr(tt, "_load_stt_config", lambda: {"local": {"device": "auto"}})
    # Force the error to be recognized as a CUDA lib error.
    monkeypatch.setattr(tt, "_looks_like_cuda_lib_error", lambda exc: True)

    tt._load_local_whisper_model("base")

    assert len(calls) == 2
    assert calls[0]["device"] == "auto"
    assert calls[1]["device"] == "cpu"
    assert calls[1]["compute_type"] == "int8"


def test_non_cuda_error_is_reraised(monkeypatch):
    """A non-CUDA construction error must propagate, not silently fall back."""
    import tools.transcription_tools as tt

    other_err = ValueError("bad model name")
    _install_fake_whisper(monkeypatch, fail_first_with=other_err)
    monkeypatch.setattr(tt, "_load_stt_config", lambda: {"local": {"device": "cpu"}})
    monkeypatch.setattr(tt, "_looks_like_cuda_lib_error", lambda exc: False)

    with pytest.raises(ValueError, match="bad model name"):
        tt._load_local_whisper_model("base")
