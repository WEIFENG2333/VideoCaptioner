from typing import Any, Callable, List, Optional, Union

from openai import OpenAI

from videocaptioner.core.llm.client import normalize_base_url

from ..utils.logger import setup_logger
from .asr_data import ASRDataSeg
from .base import BaseASR

logger = setup_logger("whisper_api")


class WhisperAPI(BaseASR):
    """OpenAI-compatible Whisper API implementation.

    Supports any OpenAI-compatible ASR API endpoint.
    """

    def __init__(
        self,
        audio_input: Union[str, bytes],
        whisper_model: str,
        need_word_time_stamp: bool = False,
        language: str = "zh",
        prompt: str = "",
        base_url: str = "",
        api_key: str = "",
        use_cache: bool = False,
    ):
        """Initialize Whisper API.

        Args:
            audio_input: Path to audio file or raw audio bytes
            whisper_model: Model name
            need_word_time_stamp: Return word-level timestamps
            language: Language code (default: zh)
            prompt: Initial prompt for model
            base_url: API base URL
            api_key: API key
            use_cache: Enable caching
        """
        super().__init__(audio_input, use_cache)

        self.base_url = normalize_base_url(base_url)
        self.api_key = api_key.strip()

        if not self.base_url or not self.api_key:
            raise ValueError("Whisper BASE_URL and API_KEY must be set")

        self.model = whisper_model
        self.language = language
        self.prompt = prompt
        self.need_word_time_stamp = need_word_time_stamp

        self.client = OpenAI(base_url=self.base_url, api_key=self.api_key)

    def _run(
        self, callback: Optional[Callable[[int, str], None]] = None, **kwargs: Any
    ) -> dict:
        """Execute ASR via API."""
        return self._submit()

    def _make_segments(self, resp_data: dict) -> List[ASRDataSeg]:
        """Convert API response to segments."""
        words = resp_data.get("words") or []
        segments = resp_data.get("segments") or []
        if self.need_word_time_stamp and words:
            return [
                ASRDataSeg(
                    text=word["word"],
                    start_time=int(float(word["start"]) * 1000),
                    end_time=int(float(word["end"]) * 1000),
                )
                for word in words
            ]
        if segments:
            return [
                ASRDataSeg(
                    text=seg["text"].strip(),
                    start_time=int(float(seg["start"]) * 1000),
                    end_time=int(float(seg["end"]) * 1000),
                )
                for seg in segments
            ]
        if words:
            return [
                ASRDataSeg(
                    text=word["word"],
                    start_time=int(float(word["start"]) * 1000),
                    end_time=int(float(word["end"]) * 1000),
                )
                for word in words
            ]
        # 部分 OpenAI 兼容端点（如 SiliconFlow SenseVoiceSmall / gpt-4o-transcribe）
        # 只返回顶层 text（不含 segments）；用上报时长兜底为单段，避免 KeyError。
        text = str(resp_data.get("text") or "").strip()
        if not text:
            return []
        duration_sec = resp_data.get("duration")
        if duration_sec is None and isinstance(resp_data.get("usage"), dict):
            duration_sec = resp_data["usage"].get("seconds")
        try:
            end_ms = max(1000, int(float(duration_sec) * 1000)) if duration_sec else 3000
        except (TypeError, ValueError):
            end_ms = 3000
        return [ASRDataSeg(text=text, start_time=0, end_time=end_ms)]

    def _get_key(self) -> str:
        """Get cache key including model and language."""
        return f"{self.crc32_hex}-{self.model}-{self.language}-{self.prompt}"

    def _submit(self) -> dict:
        """Submit audio for transcription."""
        try:
            if self.language == "zh" and not self.prompt:
                self.prompt = "你好，我们需要使用简体中文，以下是普通话的句子"

            if not self.base_url:
                raise ValueError("Whisper BASE_URL must be set")

            raw = self.file_binary or b""
            if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
                file_tuple = ("audio.wav", raw, "audio/wav")
            else:
                file_tuple = ("audio.mp3", raw, "audio/mpeg")

            api_kwargs: dict[str, Any] = {
                "model": self.model,
                "response_format": "verbose_json",
                "file": file_tuple,
                "prompt": self.prompt,
                "timestamp_granularities": ["word", "segment"],
            }
            # 空字符串表示自动检测，不传 language 参数让 API 自行判断
            if self.language:
                api_kwargs["language"] = self.language

            completion = self.client.audio.transcriptions.create(**api_kwargs)
            if isinstance(completion, str):
                raise ValueError(
                    "WhisperAPI returned type error, please check your base URL."
                )
            return completion.to_dict()
        except Exception:
            logger.exception("WhisperAPI failed")
            raise
