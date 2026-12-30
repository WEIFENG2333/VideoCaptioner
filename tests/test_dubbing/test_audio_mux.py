"""mux_dubbed_audio 回归：源为纯音频（mp3/wav 等无视频流）时不能崩。

历史 bug：mux 恒 ``-map 0:v:0``，对纯音频源 ffmpeg 以 exit 234 报
"Stream map '0:v:0' matches no streams"，导致对 mp3 配音整条失败。
"""

import math
import shutil
import subprocess

import numpy as np
import pytest
from pydub import AudioSegment

from videocaptioner.core.dubbing.audio import (
    _video_has_audio,
    _video_has_video_stream,
    create_timeline_audio,
    mux_dubbed_audio,
    normalize_speech_samples,
)

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="needs ffmpeg/ffprobe on PATH",
)


def _stream_types(path: str) -> set[str]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", path],
        capture_output=True,
        text=True,
    ).stdout
    return {line.strip() for line in out.splitlines() if line.strip()}


@pytest.fixture
def audio_only_source(tmp_path):
    src = tmp_path / "source.mp3"
    AudioSegment.silent(duration=1500, frame_rate=24000).export(str(src), format="mp3")
    dub = tmp_path / "dubbed.wav"
    AudioSegment.silent(duration=1500, frame_rate=24000).export(str(dub), format="wav")
    return str(src), str(dub)


def test_probe_distinguishes_audio_only(audio_only_source):
    src, _ = audio_only_source
    assert _video_has_video_stream(src) is False
    assert _video_has_audio(src) is True


def test_mux_audio_only_replace(audio_only_source, tmp_path):
    src, dub = audio_only_source
    out = tmp_path / "out.mp3"
    mux_dubbed_audio(src, dub, str(out))  # must not raise (used to fail exit 234)
    assert out.exists() and out.stat().st_size > 0
    types = _stream_types(str(out))
    assert "audio" in types and "video" not in types


def test_mux_audio_only_mix(audio_only_source, tmp_path):
    src, dub = audio_only_source
    out = tmp_path / "out_mix.mp3"
    mux_dubbed_audio(src, dub, str(out), mix_original_audio=True, original_audio_volume=0.25)
    assert out.exists() and out.stat().st_size > 0
    assert "audio" in _stream_types(str(out))


def _sine_wav(path, freq: float, amplitude: float, duration_ms: int = 1000, sr: int = 48000):
    t = np.arange(int(sr * duration_ms / 1000.0), dtype=np.float32) / sr
    wave = (amplitude * np.sin(2.0 * math.pi * freq * t)).astype(np.float32)
    stereo = np.stack([wave, wave], axis=-1)
    pcm16 = np.clip(np.round(stereo * 32767.0), -32768, 32767).astype(np.int16)
    seg = AudioSegment(data=pcm16.tobytes(), sample_width=2, frame_rate=sr, channels=2)
    seg.export(str(path), format="wav")


def _rms_dbfs(path) -> float:
    seg = AudioSegment.from_file(str(path)).set_sample_width(2)
    pcm = np.frombuffer(seg.raw_data, dtype=np.int16).astype(np.float32) / 32768.0
    rms = float(np.sqrt(np.mean(pcm * pcm)))
    return 20.0 * math.log10(max(rms, 1e-9))


def test_normalize_speech_lifts_quiet_clip_and_leaves_silence():
    sr = 48000
    t = np.arange(sr, dtype=np.float32) / sr
    # 模拟偏小声的 TTS（约 -32 dBFS）
    quiet = (0.035 * np.sin(2.0 * math.pi * 440.0 * t)).reshape(-1, 1)
    normed = normalize_speech_samples(quiet, sr)
    norm_dbfs = 20.0 * math.log10(float(np.sqrt(np.mean(normed * normed))))
    assert -17.5 <= norm_dbfs <= -14.5
    assert float(np.max(np.abs(normed))) <= 0.90  # 绝不削波

    # 纯静音保持原样，不放大底噪
    silence = np.zeros((sr // 2, 2), dtype=np.float32)
    assert float(np.max(np.abs(normalize_speech_samples(silence, sr)))) == 0.0


def test_create_timeline_normalizes_and_prevents_clipping(tmp_path):
    quiet_clip = tmp_path / "quiet.wav"
    _sine_wav(quiet_clip, freq=440.0, amplitude=0.04, duration_ms=1000)
    out = tmp_path / "timeline.wav"
    create_timeline_audio([(str(quiet_clip), 0)], str(out), duration_ms=1000)
    dbfs = _rms_dbfs(out)
    assert -17.5 <= dbfs <= -14.5


def test_mux_mix_preserves_dubbed_loudness_without_amix_halving(tmp_path):
    """amix 必须带 normalize=0，不能把配音白白压掉 6 dB。"""
    orig = tmp_path / "orig.wav"
    dub = tmp_path / "dub.wav"
    AudioSegment.silent(duration=1000, frame_rate=48000).export(str(orig), format="wav")
    _sine_wav(dub, freq=440.0, amplitude=0.22, duration_ms=1000)

    dub_dbfs = _rms_dbfs(dub)
    out_mix = tmp_path / "mixed.wav"
    mux_dubbed_audio(
        str(orig),
        str(dub),
        str(out_mix),
        mix_original_audio=True,
        original_audio_volume=0.25,
        dubbed_audio_volume=1.0,
    )
    mixed_dbfs = _rms_dbfs(out_mix)
    # 以前未加 normalize=0 会掉 6 dB；修复后误差在 1 dB 内
    assert abs(mixed_dbfs - dub_dbfs) < 1.0


def test_mux_duck_attenuates_original_during_speech(tmp_path):
    """duck 模式使用 sidechaincompress：配音发声段比静音段更大幅度压低原声。"""
    sr = 48000
    orig = tmp_path / "orig_bgm.wav"
    _sine_wav(orig, freq=220.0, amplitude=0.4, duration_ms=2000, sr=sr)

    # 构造前 1 秒静音、后 1 秒强人声的配音轨（用不重叠频段或测静音/发声能量差）
    t = np.arange(sr, dtype=np.float32) / sr
    silent_half = np.zeros((sr, 2), dtype=np.float32)
    voice_wave = (0.3 * np.sin(2.0 * math.pi * 880.0 * t)).astype(np.float32)
    voice_half = np.stack([voice_wave, voice_wave], axis=-1)
    dub_arr = np.concatenate([silent_half, voice_half], axis=0)
    pcm16 = np.clip(np.round(dub_arr * 32767.0), -32768, 32767).astype(np.int16)
    dub = tmp_path / "dub_half.wav"
    AudioSegment(data=pcm16.tobytes(), sample_width=2, frame_rate=sr, channels=2).export(
        str(dub), format="wav"
    )

    out_duck = tmp_path / "ducked.wav"
    mux_dubbed_audio(
        str(orig),
        str(dub),
        str(out_duck),
        mix_original_audio=True,
        duck_original_audio=True,
        original_audio_volume=0.35,
        dubbed_audio_volume=1.0,
    )
    assert out_duck.exists() and out_duck.stat().st_size > 0
    # 前半段（无配音）原声保留在 ~0.35×0.4；后半段有人声介入，整体响度清晰高于前半段且无削波
    seg = AudioSegment.from_file(str(out_duck)).set_sample_width(2)
    pcm = np.frombuffer(seg.raw_data, dtype=np.int16).astype(np.float32) / 32768.0
    assert float(np.max(np.abs(pcm))) < 0.99
    first_half = pcm[: len(pcm) // 2]
    second_half = pcm[len(pcm) // 2 :]
    assert float(np.sqrt(np.mean(second_half * second_half))) > float(
        np.sqrt(np.mean(first_half * first_half))
    )
