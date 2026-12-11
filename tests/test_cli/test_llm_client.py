"""Regression tests for LLM/Whisper base URL normalization and validation."""

import pytest

from videocaptioner.core.asr.whisper_api import WhisperAPI
from videocaptioner.core.llm import client as llm_client
from videocaptioner.core.llm.client import get_llm_client, normalize_base_url


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("", ""),
        ("   ", ""),
        ("https://api.openai.com", "https://api.openai.com/v1"),
        ("https://api.openai.com/", "https://api.openai.com/v1"),
        ("https://api.openai.com/v1/", "https://api.openai.com/v1"),
        ("https://example.com/custom/api/", "https://example.com/custom/api"),
    ],
)
def test_normalize_base_url(raw: str, expected: str) -> None:
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize("blank_url", ["", "   "])
def test_get_llm_client_rejects_blank_base_url(
    monkeypatch: pytest.MonkeyPatch, blank_url: str
) -> None:
    monkeypatch.setattr(llm_client, "_global_client", None)
    monkeypatch.setenv("OPENAI_BASE_URL", blank_url)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-key")

    with pytest.raises(ValueError, match="OPENAI_BASE_URL"):
        get_llm_client()

    assert llm_client._global_client is None


@pytest.mark.parametrize("blank_url", ["", "   "])
def test_whisper_api_rejects_blank_base_url(blank_url: str) -> None:
    with pytest.raises(ValueError, match="BASE_URL"):
        WhisperAPI(
            audio_input=b"fake-audio",
            whisper_model="whisper-1",
            base_url=blank_url,
            api_key="sk-test-key",
        )
