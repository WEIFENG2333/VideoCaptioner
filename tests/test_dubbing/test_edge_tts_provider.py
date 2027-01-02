from pathlib import Path

from videocaptioner.core.speech import (
    EdgeTTSSpeechSynthesizer,
    SpeechProviderConfig,
    SynthesisRequest,
)


class FakeCommunicate:
    calls = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.calls.append(kwargs)

    async def save(self, audio_fname):
        Path(audio_fname).write_bytes(b"fake-mp3")


def test_edge_tts_synthesizer_writes_mp3(tmp_path, monkeypatch):
    monkeypatch.setattr("videocaptioner.core.speech.providers.edge_tts.Communicate", FakeCommunicate)

    config = SpeechProviderConfig(
        provider="edge",
        api_key="",
        model="edge-tts",
        default_voice="zh-CN-XiaoxiaoNeural",
        speed=1.2,
        gain=-10,
    )
    result = EdgeTTSSpeechSynthesizer(config).synthesize(
        SynthesisRequest(text="你好", output_path=str(tmp_path / "line.wav"))
    )

    assert result.output_path.endswith(".mp3")
    assert Path(result.output_path).read_bytes() == b"fake-mp3"
    assert result.voice == "zh-CN-XiaoxiaoNeural"
    assert FakeCommunicate.calls[-1]["rate"] == "+20%"
    assert FakeCommunicate.calls[-1]["volume"] == "-10%"


def test_edge_tts_retries_transient_timeout_and_recovers(tmp_path, monkeypatch):
    attempts = {"count": 0}

    class FlakyCommunicate:
        def __init__(self, **_kwargs):
            pass

        async def save(self, audio_fname):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise TimeoutError()
            Path(audio_fname).write_bytes(b"recovered-mp3")

    monkeypatch.setattr(
        "videocaptioner.core.speech.providers.edge_tts.Communicate", FlakyCommunicate
    )
    monkeypatch.setattr("videocaptioner.core.speech.providers.time.sleep", lambda _s: None)

    config = SpeechProviderConfig(
        provider="edge", api_key="", model="edge-tts", default_voice="zh-CN-XiaoxiaoNeural"
    )
    result = EdgeTTSSpeechSynthesizer(config).synthesize(
        SynthesisRequest(text="重试成功", output_path=str(tmp_path / "line.wav"))
    )
    assert attempts["count"] == 2
    assert Path(result.output_path).read_bytes() == b"recovered-mp3"


def test_edge_tts_exhausted_timeout_raises_readable_chinese_error(tmp_path, monkeypatch):
    import pytest

    from videocaptioner.ui.thread.worker import format_worker_error

    class AlwaysTimeoutCommunicate:
        def __init__(self, **_kwargs):
            pass

        async def save(self, _audio_fname):
            raise TimeoutError()

    monkeypatch.setattr(
        "videocaptioner.core.speech.providers.edge_tts.Communicate",
        AlwaysTimeoutCommunicate,
    )
    monkeypatch.setattr("videocaptioner.core.speech.providers.time.sleep", lambda _s: None)

    config = SpeechProviderConfig(
        provider="edge", api_key="", model="edge-tts", default_voice="zh-CN-XiaoxiaoNeural"
    )
    with pytest.raises(TimeoutError, match="超时"):
        EdgeTTSSpeechSynthesizer(config).synthesize(
            SynthesisRequest(text="持续超时", output_path=str(tmp_path / "line.wav"))
        )

    assert "超时" in format_worker_error(TimeoutError())
    assert format_worker_error(RuntimeError("")) == "RuntimeError"
