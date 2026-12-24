"""Tests for skipping LLM-only stages when free translation has no LLM key."""

from types import SimpleNamespace

import pytest

from videocaptioner.cli import exit_codes as EXIT
from videocaptioner.cli.commands.process import run as process_run
from videocaptioner.cli.main import _build_cli_overrides, build_parser, main
from videocaptioner.cli.validators import (
    resolve_subtitle_stages,
    validate_subtitle,
)
from videocaptioner.core.asr.asr_data import ASRData, ASRDataSeg


def _config(**overrides):
    config = {
        "llm": {"api_key": "", "api_base": "", "model": ""},
        "transcribe": {"asr": "bijian"},
        "subtitle": {
            "optimize": True,
            "split": True,
            "translate": False,
            "thread_num": 1,
            "batch_size": 2,
            "max_word_count_cjk": 30,
            "max_word_count_english": 20,
        },
        "translate": {"service": "bing", "target_language": "zh-Hans", "reflect": False},
    }
    for section, values in overrides.items():
        config.setdefault(section, {}).update(values)
    return config


class TestResolveSubtitleStages:
    @pytest.mark.parametrize("translator", ["bing", "google"])
    def test_free_translation_without_key_skips_llm_stages(self, translator):
        config = _config(
            subtitle={"translate": True}, translate={"service": translator}
        )

        stages = resolve_subtitle_stages(config)

        assert (stages.optimize, stages.split, stages.translate) == (False, False, True)
        assert stages.skipped_llm == ("optimization", "split")

    def test_only_requested_stages_are_reported_skipped(self):
        config = _config(
            subtitle={"translate": True, "optimize": False},
            translate={"service": "bing"},
        )

        stages = resolve_subtitle_stages(config)

        assert stages.skipped_llm == ("split",)

    def test_explicit_translate_argument_overrides_config_flag(self):
        config = _config(translate={"service": "google"})

        stages = resolve_subtitle_stages(config, translate=True)

        assert stages.translate is True
        assert stages.optimize is False

    def test_llm_key_keeps_requested_llm_stages(self):
        config = _config(
            subtitle={"translate": True},
            translate={"service": "bing"},
            llm={"api_key": "sk-test"},
        )

        stages = resolve_subtitle_stages(config)

        assert (stages.optimize, stages.split, stages.translate) == (True, True, True)
        assert stages.skipped_llm == ()

    def test_whitespace_key_is_treated_as_missing(self):
        config = _config(
            subtitle={"translate": True},
            translate={"service": "bing"},
            llm={"api_key": "   "},
        )

        stages = resolve_subtitle_stages(config)

        assert stages.translate is True
        assert stages.optimize is False

    def test_llm_translator_still_requires_key(self):
        config = _config(subtitle={"translate": True}, translate={"service": "llm"})

        stages = resolve_subtitle_stages(config)

        assert stages.translate is True
        assert validate_subtitle(config) is False

    def test_optimize_without_translation_still_requires_key(self):
        config = _config(subtitle={"optimize": True, "translate": False})

        assert validate_subtitle(config) is False

    def test_free_translation_without_key_passes_validation(self):
        config = _config(subtitle={"translate": True}, translate={"service": "bing"})

        assert validate_subtitle(config) is True


class TestSubtitleCommand:
    def test_free_translation_runs_without_llm_key(
        self, monkeypatch, capsys, tmp_path
    ):
        import videocaptioner.core.llm as llm
        from videocaptioner.cli.commands.subtitle import run

        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        monkeypatch.delenv("VIDEOCAPTIONER_LLM_API_KEY", raising=False)
        calls = {"translator": 0, "llm": 0}

        class FakeTranslator:
            def translate_subtitle(self, asr_data):
                calls["translator"] += 1
                for seg in asr_data.segments:
                    seg.translated_text = "你好"
                return asr_data

        def fail_if_llm_called(*args, **kwargs):
            calls["llm"] += 1
            raise AssertionError("LLM must not be called for free translation")

        monkeypatch.setattr(
            "videocaptioner.core.translate.factory.TranslatorFactory.create_translator",
            lambda **kwargs: FakeTranslator(),
        )
        monkeypatch.setattr(llm, "call_llm", fail_if_llm_called)

        srt = tmp_path / "in.srt"
        srt.write_text(
            "1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8"
        )
        out = tmp_path / "out.srt"
        args = SimpleNamespace(
            input=str(srt),
            output=str(out),
            quiet=True,
            verbose=False,
            translator=None,
            target_language=None,
            no_translate=False,
            no_optimize=False,
            no_split=False,
            prompt=None,
            prompt_file=None,
            layout=None,
        )
        result = run(
            args,
            _config(subtitle={"translate": True}, translate={"service": "bing"}),
        )

        assert result == EXIT.SUCCESS
        assert calls == {"translator": 1, "llm": 0}
        assert "你好" in out.read_text(encoding="utf-8")
        assert "skipping LLM subtitle optimization and split" in capsys.readouterr().err


class TestCliOverrides:
    def test_free_translator_flag_sets_translate_true(self):
        args = build_parser().parse_args(
            ["subtitle", "in.srt", "--translator", "bing", "--no-optimize", "--no-split"]
        )

        overrides = _build_cli_overrides(args)

        assert overrides["translate"]["service"] == "bing"
        assert overrides["subtitle"]["translate"] is True
        assert overrides["subtitle"]["optimize"] is False
        assert overrides["subtitle"]["split"] is False


class TestProcessCommand:
    def test_process_skips_llm_and_warns_once(self, monkeypatch, tmp_path):
        from videocaptioner.cli.commands import process as process_module

        warnings = []
        monkeypatch.setattr(
            process_module.output, "warn", lambda msg: warnings.append(msg)
        )
        calls = {"translate": 0, "llm": 0, "word_timestamps": None}

        class FakeTranslator:
            def translate_subtitle(self, asr_data):
                calls["translate"] += 1
                for seg in asr_data.segments:
                    seg.translated_text = "你好"
                return asr_data

        def fail_if_llm_called(*args, **kwargs):
            calls["llm"] += 1
            raise AssertionError("LLM must not be called")

        def fake_transcribe(audio_path, config, callback=None):
            calls["word_timestamps"] = config.need_word_time_stamp
            return ASRData([ASRDataSeg("Hello", 0, 1000)])

        monkeypatch.setattr(
            "videocaptioner.core.translate.factory.TranslatorFactory.create_translator",
            lambda **kwargs: FakeTranslator(),
        )
        monkeypatch.setattr("videocaptioner.core.llm.call_llm", fail_if_llm_called)
        monkeypatch.setattr(
            "videocaptioner.core.asr.transcribe", fake_transcribe
        )
        wav = tmp_path / "in.wav"
        wav.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        args = SimpleNamespace(
            input=str(wav),
            output=str(out_dir),
            translator="bing",
            target_language="zh-Hans",
            no_translate=False,
            no_optimize=False,
            no_split=False,
            no_synthesize=True,
            dub=False,
            dub_only=False,
            config=None,
            asr="bijian",
            language="en",
            verbose=False,
            quiet=True,
            whisper_api_key=None,
            whisper_api_base=None,
        )

        original_config = _config(translate={"service": "bing"})
        result = process_run(args, original_config)

        assert result == EXIT.SUCCESS
        assert original_config["subtitle"]["optimize"] is True
        assert original_config["subtitle"]["translate"] is False
        assert calls["translate"] == 1
        assert calls["llm"] == 0
        assert calls["word_timestamps"] is False
        assert len(warnings) == 1
        assert "optimization and split" in warnings[0]
        processed = (out_dir / "in_processed.srt").read_text(encoding="utf-8")
        assert "你好" in processed

    def test_process_does_not_warn_when_translation_is_disabled(
        self, monkeypatch, tmp_path
    ):
        from videocaptioner.cli.commands import process as process_module

        warnings = []
        monkeypatch.setattr(
            process_module.output, "warn", lambda msg: warnings.append(msg)
        )
        monkeypatch.setattr(
            "videocaptioner.core.asr.transcribe",
            lambda audio_path, config, callback=None: ASRData(
                [ASRDataSeg("Hello", 0, 1000)]
            ),
        )
        wav = tmp_path / "in.wav"
        wav.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
        args = SimpleNamespace(
            input=str(wav),
            output=str(tmp_path),
            translator=None,
            target_language=None,
            no_translate=False,
            no_optimize=False,
            no_split=False,
            no_synthesize=True,
            dub=False,
            dub_only=False,
            config=None,
            asr="bijian",
            language="en",
            verbose=False,
            quiet=True,
            whisper_api_key=None,
            whisper_api_base=None,
        )
        config = _config(subtitle={"optimize": False, "split": False})

        result = process_run(args, config)

        assert result == EXIT.SUCCESS
        assert warnings == []


def test_cli_free_translation_end_to_end(monkeypatch, tmp_path, capsys):
    from videocaptioner.core.translate.factory import TranslatorFactory

    for key in ("OPENAI_API_KEY", "VIDEOCAPTIONER_LLM_API_KEY", "OPENAI_BASE_URL"):
        monkeypatch.delenv(key, raising=False)

    class FakeTranslator:
        def translate_subtitle(self, asr_data):
            for seg in asr_data.segments:
                seg.translated_text = "你好"
            return asr_data

    monkeypatch.setattr(
        TranslatorFactory, "create_translator", lambda **kwargs: FakeTranslator()
    )
    srt = tmp_path / "in.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
    out = tmp_path / "out.srt"
    empty_config = tmp_path / "empty.toml"
    empty_config.write_text("", encoding="utf-8")

    result = main(
        [
            "subtitle",
            str(srt),
            "--config",
            str(empty_config),
            "--translator",
            "bing",
            "--target-language",
            "zh-Hans",
            "-o",
            str(out),
            "-q",
        ]
    )

    assert result == EXIT.SUCCESS
    assert out.is_file()
    assert "你好" in out.read_text(encoding="utf-8")
    err = capsys.readouterr().err
    assert "skipping LLM subtitle optimization and split" in err
