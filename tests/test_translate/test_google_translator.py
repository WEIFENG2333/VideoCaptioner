"""Google Translator integration tests."""

import os
from typing import Dict, List

import pytest

from tests.conftest import assert_translation_quality
from videocaptioner.core.asr.asr_data import ASRData
from videocaptioner.core.translate import SubtitleProcessData, TargetLanguage
from videocaptioner.core.translate import google_translator as gt_module
from videocaptioner.core.translate.google_translator import GoogleTranslator


class TestGoogleTranslatorOffline:
    """Offline tests for multi-endpoint fallback (gtx -> clients5 -> mobile)."""

    def test_falls_back_to_clients5_when_gtx_fails(self, monkeypatch):
        class _Resp:
            def __init__(self, status=200, payload=None):
                self.status_code = status
                self._payload = payload
                self.text = ""

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise RuntimeError(f"HTTP {self.status_code}")

            def json(self):
                return self._payload

        seen_urls = []

        class _Sess:
            def get(self, url, **kwargs):
                seen_urls.append(url)
                if "translate.googleapis.com" in url:
                    return _Resp(429)
                if "clients5.google.com" in url:
                    return _Resp(200, [["你好世界", "en"]])
                raise AssertionError(f"unexpected url: {url}")

        monkeypatch.setattr(gt_module.requests, "Session", lambda: _Sess())
        tr = GoogleTranslator(
            thread_num=1,
            batch_num=5,
            target_language=TargetLanguage.SIMPLIFIED_CHINESE,
            timeout=10,
            update_callback=None,
        )
        out = tr._translate_chunk(
            [SubtitleProcessData(index=1, original_text="Hello world", translated_text="")]
        )
        assert out[0].translated_text == "你好世界"
        assert len(seen_urls) == 2


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("RUN_LIVE_TRANSLATION_TESTS") != "1"
    and os.getenv("RUN_GOOGLE_TRANSLATOR_TESTS") != "1",
    reason="Google free translation endpoint is network-dependent; set RUN_GOOGLE_TRANSLATOR_TESTS=1 to run.",
)
class TestGoogleTranslator:
    """Test suite for GoogleTranslator using public API endpoints."""

    @pytest.fixture
    def google_translator(self, target_language: TargetLanguage) -> GoogleTranslator:
        """Create GoogleTranslator instance for testing."""
        return GoogleTranslator(
            thread_num=2,
            batch_num=5,
            target_language=target_language,
            timeout=20,
            update_callback=None,
        )

    @pytest.mark.parametrize(
        "target_language",
        [TargetLanguage.SIMPLIFIED_CHINESE, TargetLanguage.JAPANESE],
    )
    def test_translate_simple_text(
        self,
        google_translator: GoogleTranslator,
        sample_asr_data: ASRData,
        expected_translations: Dict[str, Dict[str, List[str]]],
        target_language: TargetLanguage,
    ) -> None:
        """Test translating simple ASR data with quality validation."""
        result = google_translator.translate_subtitle(sample_asr_data)

        print("\n" + "=" * 60)
        print(f"Google Translation Results (to {target_language.value}):")
        for i, seg in enumerate(result.segments, 1):
            print(f"  [{i}] {seg.text} → {seg.translated_text}")
        print("=" * 60)

        assert len(result.segments) == len(sample_asr_data.segments)

        # Get expected keywords for target language
        lang_expectations = expected_translations.get(target_language.value, {})

        # Validate translation quality
        for seg in result.segments:
            if seg.text in lang_expectations:
                assert_translation_quality(
                    seg.text, seg.translated_text, lang_expectations[seg.text]
                )
            else:
                assert seg.translated_text, f"Translation is empty for: {seg.text}"

    def test_translate_chunk(
        self,
        google_translator: GoogleTranslator,
        sample_translate_data: list[SubtitleProcessData],
        expected_translations: Dict[str, Dict[str, List[str]]],
        target_language: TargetLanguage,
    ) -> None:
        """Test translating a single chunk of data with quality validation."""
        result = google_translator._translate_chunk(sample_translate_data)

        print("\n" + "=" * 60)
        print(f"Google Chunk Translation Results (to {target_language.value}):")
        for data in result:
            print(f"  [{data.index}] {data.original_text} → {data.translated_text}")
        print("=" * 60)

        assert len(result) == len(sample_translate_data)

        # Get expected keywords for target language
        lang_expectations = expected_translations.get(target_language.value, {})

        # Validate translation quality
        for data in result:
            if data.original_text in lang_expectations:
                assert_translation_quality(
                    data.original_text,
                    data.translated_text,
                    lang_expectations[data.original_text],
                )
            else:
                assert (
                    data.translated_text
                ), f"Translation is empty for: {data.original_text}"
