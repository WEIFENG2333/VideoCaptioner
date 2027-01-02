from videocaptioner.core.application import TaskBuilder
from videocaptioner.core.entities import TranscribeModelEnum
from videocaptioner.ui.common import config
from videocaptioner.ui.config_adapter import app_config_from_ui


def test_saved_local_provider_never_falls_back_to_online(monkeypatch):
    # A packaged desktop build may open a config from a Python installation.
    monkeypatch.setattr(
        config, "get_available_transcribe_models", lambda: [TranscribeModelEnum.BIJIAN]
    )
    validator = config.PlatformAwareTranscribeModelValidator()
    assert TranscribeModelEnum.SENSEVOICE not in validator.options
    saved = config.transcribe_model_from_cli("sensevoice")
    assert validator.correct(saved) == TranscribeModelEnum.SENSEVOICE
    assert saved in validator.options


def test_sensevoice_ui_reaches_local_task(monkeypatch):
    from types import SimpleNamespace

    cfg = config.cfg
    for name, value in (
        ("transcribe_model", TranscribeModelEnum.SENSEVOICE),
        ("sensevoice_model", "my model"),
        ("sensevoice_device", "cpu"),
    ):
        monkeypatch.setattr(cfg, name, SimpleNamespace(value=value))
    task = TaskBuilder(app_config_from_ui(cfg)).create_transcribe_config(
        need_word_timestamp=True
    )
    assert task.transcribe_model == TranscribeModelEnum.SENSEVOICE
    assert task.sensevoice_model == "my model"
    assert task.sensevoice_device == "cpu"

