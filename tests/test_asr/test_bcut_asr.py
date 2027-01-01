"""BcutASR unit & integration tests."""

import os
from pathlib import Path

import pytest

from tests.test_asr.conftest import assert_asr_result_valid
from videocaptioner.core.asr import BcutASR
from videocaptioner.core.asr import bcut as bcut_module
from videocaptioner.core.asr.asr_data import ASRData


class _DummyResponse:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"{self.status_code} Error")

    def json(self):
        return self._payload


class TestBcutASROffline:
    """Offline contract tests: direct session, buvid injection, 412 retry & error handling."""

    def test_session_direct_connect_and_buvid_injection(self, monkeypatch):
        buvid_calls = []
        monkeypatch.setattr(
            bcut_module.net,
            "fetch_bilibili_buvid",
            lambda: buvid_calls.append(1) or {"buvid3": "B3-TEST", "buvid4": "B4-TEST"},
        )
        asr = BcutASR(b"FAKE_AUDIO", use_cache=False)
        assert asr.session.trust_env is False

        seen_headers = []

        def fake_request(method, url, **kwargs):
            seen_headers.append((method, url, kwargs.get("headers", {})))
            return _DummyResponse(200, {"code": 0, "data": {"state": 4, "result": "{}"}})

        monkeypatch.setattr(asr.session, "request", fake_request)
        data = asr.result(task_id="t1")
        assert data["state"] == 4
        assert len(buvid_calls) == 1
        assert asr.session.cookies.get("buvid3", domain=".bilibili.com") == "B3-TEST"
        assert asr.session.cookies.get("buvid4", domain=".bilibili.com") == "B4-TEST"
        assert seen_headers[0][2]["Referer"] == "https://member.bilibili.com/"
        assert "Chrome/" in seen_headers[0][2]["User-Agent"]

    def test_412_refreshes_buvid_and_retries_to_success(self, monkeypatch):
        buvid_seq = iter(
            [
                {"buvid3": "OLD-B3"},
                {"buvid3": "FRESH-B3", "buvid4": "FRESH-B4"},
            ]
        )
        monkeypatch.setattr(
            bcut_module.net, "fetch_bilibili_buvid", lambda: next(buvid_seq)
        )
        monkeypatch.setattr(bcut_module.time, "sleep", lambda _s: None)

        asr = BcutASR(b"FAKE_AUDIO", use_cache=False)
        attempts = []

        def fake_request(method, url, **kwargs):
            attempts.append(asr.session.cookies.get("buvid3", domain=".bilibili.com"))
            if len(attempts) == 1:
                return _DummyResponse(412, None)
            return _DummyResponse(200, {"code": 0, "data": {"state": 4, "result": "{}"}})

        monkeypatch.setattr(asr.session, "request", fake_request)
        data = asr.result(task_id="t2")
        assert data["state"] == 4
        assert attempts == ["OLD-B3", "FRESH-B3"]

    def test_persistent_412_raises_friendly_chinese_error(self, monkeypatch):
        monkeypatch.setattr(bcut_module.net, "fetch_bilibili_buvid", lambda: {"buvid3": "X"})
        monkeypatch.setattr(bcut_module.time, "sleep", lambda _s: None)

        asr = BcutASR(b"FAKE_AUDIO", use_cache=False)
        monkeypatch.setattr(
            asr.session, "request", lambda *a, **kw: _DummyResponse(412, None)
        )
        with pytest.raises(RuntimeError, match="412") as exc_info:
            asr.result(task_id="t3")
        assert "风控" in str(exc_info.value)

    def test_upload_put_omits_bilibili_referer_and_state3_fails_fast(self, monkeypatch):
        monkeypatch.setattr(bcut_module.net, "fetch_bilibili_buvid", lambda: {"buvid3": "X"})
        monkeypatch.setattr(bcut_module.time, "sleep", lambda _s: None)

        asr = BcutASR(b"AUDIO_BYTES", use_cache=False)
        put_headers_seen = []

        def fake_request(method, url, **kwargs):
            if url == bcut_module.API_REQ_UPLOAD:
                return _DummyResponse(
                    200,
                    {
                        "code": 0,
                        "data": {
                            "in_boss_key": "k",
                            "resource_id": "r",
                            "upload_id": "u",
                            "upload_urls": ["https://boss.example/part0"],
                            "per_size": 1024,
                        },
                    },
                )
            if url == bcut_module.API_COMMIT_UPLOAD:
                return _DummyResponse(
                    200, {"code": 0, "data": {"download_url": "https://boss.example/dl"}}
                )
            if url == bcut_module.API_CREATE_TASK:
                return _DummyResponse(200, {"code": 0, "data": {"task_id": "task-9"}})
            if url == bcut_module.API_QUERY_RESULT:
                return _DummyResponse(
                    200, {"code": 0, "data": {"state": 3, "remark": "音频损坏"}}
                )
            raise AssertionError(f"unexpected url: {url}")

        def fake_put(url, **kwargs):
            put_headers_seen.append(kwargs.get("headers", {}))
            return _DummyResponse(200, headers={"Etag": '"etag-0"'})

        monkeypatch.setattr(asr.session, "request", fake_request)
        monkeypatch.setattr(asr.session, "put", fake_put)

        with pytest.raises(RuntimeError, match="音频损坏"):
            asr._run()

        assert len(put_headers_seen) == 1
        assert "Referer" not in put_headers_seen[0]
        assert "Origin" not in put_headers_seen[0]


@pytest.mark.integration
@pytest.mark.slow
@pytest.mark.skipif(
    os.getenv("RUN_LIVE_ASR_TESTS") != "1"
    and os.getenv("RUN_BCUT_ASR_TESTS") != "1",
    reason="BcutASR uses the public Bilibili ASR service; set RUN_BCUT_ASR_TESTS=1 to run.",
)
class TestBcutASR:
    """Test suite for BcutASR using public Bilibili API.

    Note: This service has rate limits and should be used sparingly.
    Tests are marked as 'slow' to avoid running in normal CI.
    """

    @pytest.fixture
    def bcut_asr_sentence(self, test_audio_path: Path) -> BcutASR:
        """Create BcutASR instance with sentence-level timestamps.

        Args:
            test_audio_path: Path to test audio file

        Returns:
            BcutASR instance configured for sentence-level timestamps
        """
        return BcutASR(
            audio_input=str(test_audio_path),
            need_word_time_stamp=False,
        )

    @pytest.fixture
    def bcut_asr_word(self, test_audio_path: Path) -> BcutASR:
        """Create BcutASR instance with word-level timestamps.

        Args:
            test_audio_path: Path to test audio file

        Returns:
            BcutASR instance configured for word-level timestamps
        """
        return BcutASR(
            audio_input=str(test_audio_path),
            need_word_time_stamp=True,
        )

    # def test_transcribe_sentence_level(self, bcut_asr_sentence: BcutASR) -> None:
    #     """Test sentence-level transcription (need_word_time_stamp=False).

    #     Args:
    #         bcut_asr_sentence: BcutASR instance with sentence-level timestamps
    #     """
    #     result: ASRData = bcut_asr_sentence.run()

    #     print("\n" + "=" * 60)
    #     print("BcutASR Sentence-Level Transcription Results:")
    #     print(f"  Total segments: {len(result.segments)}")
    #     print(f"  Is word timestamp: {result.is_word_timestamp()}")
    #     for i, seg in enumerate(result.segments[:3], 1):
    #         print(f"  [{i}] {seg.text} ({seg.start_time}-{seg.end_time}ms)")
    #     print("=" * 60)

    #     assert_asr_result_valid(result, min_segments=0)
    #     assert (
    #         not result.is_word_timestamp()
    #     ), "Result should be sentence-level, not word-level"

    # def test_transcribe_word_level(self, bcut_asr_word: BcutASR) -> None:
    #     """Test word-level transcription (need_word_time_stamp=True).

    #     Args:
    #         bcut_asr_word: BcutASR instance with word-level timestamps
    #     """
    #     result: ASRData = bcut_asr_word.run()

    #     print("\n" + "=" * 60)
    #     print("BcutASR Word-Level Transcription Results:")
    #     print(f"  Total segments: {len(result.segments)}")
    #     print(f"  Is word timestamp: {result.is_word_timestamp()}")
    #     for i, seg in enumerate(result.segments[:5], 1):
    #         print(f"  [{i}] {seg.text} ({seg.start_time}-{seg.end_time}ms)")
    #     print("=" * 60)

    #     assert_asr_result_valid(result, min_segments=0)

    #     if len(result.segments) > 0:
    #         assert (
    #             result.is_word_timestamp()
    #         ), "Result should be word-level when need_word_time_stamp=True"

    @pytest.mark.parametrize(
        "need_word_ts,audio_fixture",
        [
            (False, "test_audio_path_zh"),
            (True, "test_audio_path_zh"),
            (False, "test_audio_path_en"),
            (True, "test_audio_path_en"),
        ],
    )
    def test_transcribe_parametrized(
        self, need_word_ts: bool, audio_fixture: str, request
    ) -> None:
        """Test transcription with different configurations and languages.

        Args:
            need_word_ts: Whether to use word-level timestamps
            audio_fixture: Name of the audio fixture to use
            request: Pytest request object for fixture access
        """
        audio_path: Path = request.getfixturevalue(audio_fixture)
        lang = "Chinese" if "zh" in audio_fixture else "English"
        level = "word" if need_word_ts else "sentence"

        asr = BcutASR(
            audio_input=str(audio_path),
            need_word_time_stamp=need_word_ts,
        )

        result: ASRData = asr.run()

        print("\n" + "=" * 60)
        print(f"BcutASR - {lang.upper()} - {level.title()}-Level Results:")
        print(f"  Total Segments: {len(result.segments)}")
        print(f"  Is Word Timestamp: {result.is_word_timestamp()}")
        for i, seg in enumerate(result.segments[:50], 1):
            print(
                f"    [{i:2d}] {seg.text:<30} ({seg.start_time:6d} - {seg.end_time:6d} ms)"
            )
        print("=" * 60)

        assert_asr_result_valid(result, min_segments=0)

        if not need_word_ts and len(result.segments) > 0:
            assert not result.is_word_timestamp()
