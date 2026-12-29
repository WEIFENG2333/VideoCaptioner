"""Local SenseVoice configuration, CLI routing and dependency preflight."""

import pytest

from videocaptioner.cli import validators
from videocaptioner.cli.commands import doctor
from videocaptioner.cli.config_adapter import app_config_from_cli
from videocaptioner.cli.main import _load_config, build_parser, main
from videocaptioner.core.application import TaskBuilder
from videocaptioner.core.application.config_store import load_config_file, save_config_value
from videocaptioner.core.entities import TranscribeModelEnum


@pytest.mark.parametrize("command", ["transcribe", "process"])
def test_sensevoice_settings_reach_task(command, tmp_path, monkeypatch):
    path = tmp_path / "local.toml"
    save_config_value("transcribe.sensevoice.model", "local model", config_path=path)
    save_config_value("transcribe.sensevoice.device", "mps", config_path=path)
    argv = [command, "input.wav", "--config", str(path), "--asr", "sensevoice"]
    parser = build_parser()

    def settings(*options):
        config = _load_config(parser.parse_args([*argv, *options]))
        app = app_config_from_cli(config)
        return TaskBuilder(app).create_transcribe_config(need_word_timestamp=True)

    monkeypatch.delenv("VIDEOCAPTIONER_SENSEVOICE_MODEL", raising=False)
    monkeypatch.delenv("VIDEOCAPTIONER_SENSEVOICE_DEVICE", raising=False)
    saved = settings()
    assert (saved.sensevoice_model, saved.sensevoice_device) == ("local model", "mps")
    monkeypatch.setenv("VIDEOCAPTIONER_SENSEVOICE_MODEL", "env-model")
    monkeypatch.setenv("VIDEOCAPTIONER_SENSEVOICE_DEVICE", "cuda")
    env = settings()
    assert (env.sensevoice_model, env.sensevoice_device) == ("env-model", "cuda")

    cli = settings("--sensevoice-model", "cli-model", "--sensevoice-device", "cpu")
    assert cli.transcribe_model == TranscribeModelEnum.SENSEVOICE
    assert (cli.sensevoice_model, cli.sensevoice_device) == ("cli-model", "cpu")
    assert cli.need_word_time_stamp


def test_sensevoice_config_template(tmp_path, capsys):
    args = ["config", "init", "--non-interactive", "--print-template", "--asr", "sensevoice"]
    assert main(args) == 0
    path = tmp_path / "defaults.toml"
    path.write_text(capsys.readouterr().out, encoding="utf-8")
    config = load_config_file(path)["transcribe"]
    assert config["asr"] == "sensevoice"
    assert config["sensevoice"] == {"model": "iic/SenseVoiceSmall", "device": "auto"}


def test_sensevoice_missing_runtime_stays_local(monkeypatch, capsys):
    monkeypatch.setattr(validators, "missing_sensevoice_dependencies", lambda: ["torch", "torchaudio"])
    config = {"transcribe": {"asr": "sensevoice"}}
    assert app_config_from_cli(config).transcribe.model == TranscribeModelEnum.SENSEVOICE
    assert not validators.validate_transcribe(config)
    captured = capsys.readouterr()
    assert "videocaptioner[sensevoice]" in captured.out + captured.err
    errors = [check for check in doctor._check_transcribe(config) if check.status == "error"]
    assert len(errors) == 1
    assert "torch, torchaudio" in errors[0].message
    assert "videocaptioner[sensevoice]" in errors[0].fix
    assert doctor._check_api_transcribe(config)[0].status == "warn"


def test_sensevoice_preflight_is_distinct_from_bailian(monkeypatch):
    monkeypatch.setattr(validators, "missing_sensevoice_dependencies", lambda: [])
    config = {"transcribe": {"asr": "sensevoice"}}
    for language in ("auto", "zh", "en", "yue", "ja", "ko"):
        config["transcribe"]["language"] = language
        assert validators.validate_transcribe(config)
    config["transcribe"]["language"] = "fr"
    assert not validators.validate_transcribe(config)
    config["transcribe"]["language"] = "auto"
    config["transcribe"]["sensevoice"] = {"device": "unknown"}
    assert not validators.validate_transcribe(config)
    config["transcribe"]["asr"] = "fun-asr"
    assert not validators.validate_transcribe(config)
    config["fun_asr"] = {"api_key": "test"}
    assert validators.validate_transcribe(config)
    assert app_config_from_cli(config).transcribe.model == TranscribeModelEnum.BAILIAN_FUN_ASR
