"""Tests for CLI subtitle stage resolution, free translation without LLM key, and blank URL normalization."""

from __future__ import annotations

from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest

from videocaptioner.cli import exit_codes as EXIT
from videocaptioner.cli.commands.process import run as process_run
from videocaptioner.cli.commands.subtitle import run as subtitle_run
from videocaptioner.cli.main import _build_cli_overrides, build_parser
from videocaptioner.cli.validators import (
    resolve_subtitle_stages,
    validate_llm,
    validate_subtitle,
)
from videocaptioner.core.asr.asr_data import ASRData, ASRDataSeg
from videocaptioner.core.asr.whisper_api import WhisperAPI
from videocaptioner.core.llm import client as llm_client


def _config(**overrides):
    cfg = {
        "llm": {"service": "openai", "api_key": "", "api_base": "", "model": ""},
        "subtitle": {
            "optimize": True,
            "translate": False,
            "split": True,
            "thread_num": 2,
            "batch_size": 5,
            "max_word_count_cjk": 18,
            "max_word_count_english": 12,
        },
        "translate": {
            "service": "bing",
            "target_language": "zh-Hans",
            "reflect": False,
        },
        "transcribe": {"asr": "bijian", "language": "en"},
        "output": {"format": "srt"},
        "synthesize": {"layout": "target-above"},
    }
    for key, value in overrides.items():
        section, field = key.split(".", 1)
        cfg.setdefault(section, {})[field] = value
    return cfg


class TestResolveSubtitleStages:
    @pytest.mark.parametrize("translator", ["bing", "google"])
    def test_free_translator_without_llm_skips_only_optimize_and_keeps_split(self, translator):
        cfg = _config(
            **{
                "subtitle.optimize": True,
                "subtitle.split": True,
                "subtitle.translate": True,
                "translate.service": translator,
            }
        )
        stages = resolve_subtitle_stages(cfg)
        assert stages.optimize is False
        assert stages.split is True
        assert stages.translate is True
        assert stages.skipped_llm == ("optimization",)
        assert validate_subtitle(cfg) is True

    def test_free_translator_with_llm_key_keeps_all_stages(self):
        cfg = _config(
            **{
                "llm.api_key": "sk-test",
                "llm.model": "gpt-4o-mini",
                "subtitle.optimize": True,
                "subtitle.split": True,
                "subtitle.translate": True,
                "translate.service": "bing",
            }
        )
        stages = resolve_subtitle_stages(cfg)
        assert stages.optimize is True
        assert stages.split is True
        assert stages.translate is True
        assert stages.skipped_llm == ()
        assert validate_subtitle(cfg) is True

    def test_immersive_llm_passes_validation_without_api_key(self):
        cfg = _config(
            **{
                "llm.service": "immersive",
                "subtitle.optimize": True,
                "subtitle.translate": True,
                "translate.service": "llm",
            }
        )
        assert validate_llm(cfg) is True
        assert validate_subtitle(cfg) is True
        stages = resolve_subtitle_stages(cfg)
        assert stages.optimize is True
        assert stages.skipped_llm == ()

    def test_llm_translator_without_key_fails_validation(self):
        cfg = _config(
            **{
                "subtitle.optimize": False,
                "subtitle.translate": True,
                "translate.service": "llm",
            }
        )
        assert validate_subtitle(cfg) is False

    def test_optimize_only_without_key_fails_validation(self):
        cfg = _config(
            **{
                "subtitle.optimize": True,
                "subtitle.translate": False,
                "translate.service": "bing",
            }
        )
        assert validate_subtitle(cfg) is False


def test_cli_overrides_enable_translate_for_translator_or_target_language():
    parser = build_parser()
    args = parser.parse_args(["subtitle", "demo.srt", "--translator", "bing", "--target-language", "zh-Hans"])
    overrides = _build_cli_overrides(args)
    assert overrides["subtitle"]["translate"] is True
    assert overrides["translate"]["service"] == "bing"

    args_no = parser.parse_args(["subtitle", "demo.srt", "--translator", "bing", "--no-translate"])
    overrides_no = _build_cli_overrides(args_no)
    assert overrides_no["subtitle"]["translate"] is False


def test_subtitle_command_free_translate_without_llm_preserves_short_cues_and_splits_oversized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    short_srt = tmp_path / "short.srt"
    short_srt.write_text(
        "1\n00:00:00,500 --> 00:00:02,000\nGood morning.\n\n"
        "2\n00:00:02,200 --> 00:00:04,000\nHow are you?\n",
        encoding="utf-8",
    )
    long_srt = tmp_path / "oversized.srt"
    long_srt.write_text(
        "1\n00:00:00,000 --> 00:00:10,000\n"
        "One two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen.\n",
        encoding="utf-8",
    )

    split_models: list[str] = []

    class _FakeSplitter:
        def __init__(self, *, model="", **_kw):
            split_models.append(model)

        def split_subtitle(self, data: ASRData) -> ASRData:
            return ASRData([ASRDataSeg("Split chunk", 0, 5000)])

    class _FakeTranslator:
        def translate_subtitle(self, data: ASRData) -> ASRData:
            return ASRData(
                [ASRDataSeg(s.text, s.start_time, s.end_time, f"译:{s.text}") for s in data.segments]
            )

    monkeypatch.setattr("videocaptioner.core.split.split.SubtitleSplitter", _FakeSplitter)
    monkeypatch.setattr(
        "videocaptioner.core.translate.factory.TranslatorFactory.create_translator",
        lambda **_kw: _FakeTranslator(),
    )

    # 1) 已按句切好且未超长：无 LLM 时保留原句界，不误合并
    out_short = tmp_path / "short.zh.srt"
    rc1 = subtitle_run(
        Namespace(
            input=str(short_srt),
            output=str(out_short),
            translator="bing",
            target_language="zh-Hans",
            no_translate=False,
            layout=None,
            prompt=None,
            prompt_file=None,
            verbose=False,
            quiet=True,
        ),
        _config(),
    )
    assert rc1 == EXIT.SUCCESS
    assert split_models == []
    short_out_text = out_short.read_text(encoding="utf-8")
    assert "Good morning" in short_out_text and "How are you" in short_out_text

    # 2) 超长整段：无 LLM 时走规则断句（model=""，绝不硬调 LLM 报错）
    out_long = tmp_path / "oversized.zh.srt"
    rc2 = subtitle_run(
        Namespace(
            input=str(long_srt),
            output=str(out_long),
            translator="bing",
            target_language="zh-Hans",
            no_translate=False,
            layout=None,
            prompt=None,
            prompt_file=None,
            verbose=False,
            quiet=True,
        ),
        _config(),
    )
    assert rc2 == EXIT.SUCCESS
    assert split_models == [""]
    assert "译:Split chunk" in out_long.read_text(encoding="utf-8")


def test_process_command_free_translate_without_llm_key_passes_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    audio = tmp_path / "demo.wav"
    audio.write_bytes(b"RIFF")

    seen = {}

    def _fake_transcribe(tr_args, _cfg):
        Path(tr_args.output).write_text(
            "1\n00:00:00,000 --> 00:00:02,000\nHello\n", encoding="utf-8"
        )
        seen["word_ts"] = tr_args.word_timestamps
        return EXIT.SUCCESS

    def _fake_subtitle(sub_args, _cfg):
        seen["no_optimize"] = sub_args.no_optimize
        seen["no_split"] = sub_args.no_split
        seen["no_translate"] = sub_args.no_translate
        Path(sub_args.output).write_text(
            "1\n00:00:00,000 --> 00:00:02,000\n你好\nHello\n", encoding="utf-8"
        )
        return EXIT.SUCCESS

    monkeypatch.setattr("videocaptioner.cli.commands.transcribe.run", _fake_transcribe)
    monkeypatch.setattr("videocaptioner.cli.commands.subtitle.run", _fake_subtitle)

    args = SimpleNamespace(
        input=str(audio),
        output=str(tmp_path),
        verbose=False,
        quiet=True,
        config=None,
        asr="bijian",
        language="en",
        translator="bing",
        target_language="zh-Hans",
        no_translate=False,
        no_synthesize=True,
        dub=False,
        dub_only=False,
    )
    rc = process_run(args, _config())
    assert rc == EXIT.SUCCESS
    assert seen == {"word_ts": True, "no_optimize": True, "no_split": False, "no_translate": False}


class TestNormalizeBaseUrlBlankInput:
    @pytest.mark.parametrize("blank_url", ["", "   ", "\t\n"])
    def test_normalize_base_url_returns_empty_for_blank_input(self, blank_url: str):
        assert llm_client.normalize_base_url(blank_url) == ""

    @pytest.mark.parametrize("blank_url", ["", "   "])
    def test_get_llm_client_rejects_blank_base_url(
        self, monkeypatch: pytest.MonkeyPatch, blank_url: str
    ):
        monkeypatch.setattr(llm_client, "_global_client", None)
        monkeypatch.setattr(llm_client, "_client_fingerprint", None)
        monkeypatch.setenv("OPENAI_BASE_URL", blank_url)
        monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")
        with pytest.raises(ValueError, match="OPENAI_BASE_URL"):
            llm_client.get_llm_client()
        assert llm_client._global_client is None

    @pytest.mark.parametrize("blank_url", ["", "   "])
    def test_whisper_api_rejects_blank_base_url(self, blank_url: str):
        with pytest.raises(ValueError, match="BASE_URL"):
            WhisperAPI(
                audio_input=b"fake-audio",
                whisper_model="whisper-1",
                base_url=blank_url,
                api_key="sk-test-key",
            )
