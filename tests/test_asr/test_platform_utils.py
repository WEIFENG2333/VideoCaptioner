import importlib.util

from videocaptioner.core.entities import TranscribeModelEnum
from videocaptioner.core.utils import platform_utils


def test_sensevoice_is_hidden_when_runtime_is_incomplete(monkeypatch):
    monkeypatch.setattr(platform_utils, "is_macos", lambda: False)
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name: object() if name in {"funasr", "torch"} else None,
    )

    assert TranscribeModelEnum.SENSEVOICE not in platform_utils.get_available_transcribe_models()
    assert platform_utils.is_model_available(TranscribeModelEnum.SENSEVOICE) is False


def test_sensevoice_is_available_when_runtime_is_complete(monkeypatch):
    monkeypatch.setattr(platform_utils, "is_macos", lambda: False)
    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: object())

    assert TranscribeModelEnum.SENSEVOICE in platform_utils.get_available_transcribe_models()
    assert platform_utils.is_model_available(TranscribeModelEnum.SENSEVOICE) is True


def test_dependency_probe_does_not_hide_cloud_or_enable_faster_whisper_on_mac(monkeypatch):
    monkeypatch.setattr(platform_utils, "is_macos", lambda: True)
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object() if name == "torch" else None)

    assert platform_utils.missing_sensevoice_dependencies() == ["funasr", "torchaudio"]
    available = platform_utils.get_available_transcribe_models()
    assert TranscribeModelEnum.BAILIAN_FUN_ASR in available
    assert TranscribeModelEnum.FASTER_WHISPER not in available
    assert TranscribeModelEnum.SENSEVOICE not in available
