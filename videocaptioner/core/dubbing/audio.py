"""Audio helpers for dubbing timeline assembly, loudness normalization, and muxing."""

from __future__ import annotations

import math
import subprocess
from pathlib import Path

import numpy as np
from pydub import AudioSegment

from videocaptioner.core.utils.audio_io import load_audio
from videocaptioner.core.utils.media_info import probe_media

# 广播/播客口播标准响度：-16 dBFS 活动语音 RMS，-1.5 dBFS 软限幅峰值上限
# （留出 1.5 dB True-Peak 余量，避免后续 AAC/MP3 有损编码出现 0.0 dB 样本间削波）
_TARGET_SPEECH_DBFS = -16.0
_PEAK_CEILING_DBFS = -1.5
_SILENCE_GATE_DBFS = -45.0
_MAX_GAIN_DB = 20.0
_MIN_GAIN_DB = -12.0
_TIMELINE_SAMPLE_RATE = 48000
_TIMELINE_CHANNELS = 2


def get_audio_duration_ms(path: str) -> int:
    return len(load_audio(path))


def change_tempo(input_path: str, output_path: str, factor: float) -> None:
    """Change audio tempo without changing pitch using ffmpeg atempo."""
    factor = max(0.5, min(100.0, factor))
    filters = _atempo_filters(factor)
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-i",
        input_path,
        "-filter:a",
        ",".join(filters),
        output_path,
    ]
    subprocess.run(cmd, check=True)


def _soft_limit(samples: np.ndarray, ceiling_dbfs: float = _PEAK_CEILING_DBFS) -> np.ndarray:
    """透明软限幅：阈值以下 100% 线性无失真，仅平滑压制超出峰值的瞬态防止削波。"""
    if samples.size == 0:
        return samples
    ceiling = 10.0 ** (ceiling_dbfs / 20.0)
    peak = float(np.max(np.abs(samples)))
    if peak <= ceiling:
        return samples
    knee = ceiling * 0.85
    headroom = ceiling - knee
    mag = np.abs(samples)
    over = mag > knee
    if not np.any(over):
        return samples
    out = samples.copy()
    excess = (mag[over] - knee) / headroom
    out[over] = np.sign(samples[over]) * (knee + headroom * np.tanh(excess))
    return out


def normalize_speech_samples(
    samples: np.ndarray,
    sample_rate: int,
    *,
    target_dbfs: float = _TARGET_SPEECH_DBFS,
    peak_ceiling_dbfs: float = _PEAK_CEILING_DBFS,
) -> np.ndarray:
    """按活动语音 RMS 归一化单条配音（忽略首尾静音，避免把静音/底噪放大）。"""
    if samples.size == 0:
        return samples
    frame_len = max(1, sample_rate // 50)  # 20ms 窗
    n_frames = len(samples) // frame_len
    if n_frames > 0:
        trimmed = samples[: n_frames * frame_len].reshape(n_frames, frame_len, -1)
        frame_power = np.mean(trimmed * trimmed, axis=(1, 2))
    else:
        frame_power = np.array([float(np.mean(samples * samples))], dtype=np.float64)

    gate_power = 10.0 ** (_SILENCE_GATE_DBFS / 10.0)
    active = frame_power[frame_power > gate_power]
    if active.size == 0:
        # 纯静音或极低底噪：原样保留，不放大底噪
        return samples

    active_rms = math.sqrt(float(np.mean(active)))
    current_dbfs = 20.0 * math.log10(max(active_rms, 1e-9))
    gain_db = max(_MIN_GAIN_DB, min(_MAX_GAIN_DB, target_dbfs - current_dbfs))
    gain = 10.0 ** (gain_db / 20.0)
    return _soft_limit(samples * gain, ceiling_dbfs=peak_ceiling_dbfs)


def _segment_to_float32(
    clip: AudioSegment,
    *,
    sample_rate: int = _TIMELINE_SAMPLE_RATE,
    channels: int = _TIMELINE_CHANNELS,
) -> np.ndarray:
    """pydub AudioSegment → 标准化 (N, channels) float32 [-1.0, 1.0]。"""
    standardized = (
        clip.set_frame_rate(sample_rate)
        .set_channels(channels)
        .set_sample_width(2)
    )
    pcm = np.frombuffer(standardized.raw_data, dtype=np.int16)
    if pcm.size == 0:
        return np.zeros((0, channels), dtype=np.float32)
    return (pcm.astype(np.float32) / 32768.0).reshape(-1, channels)


def create_timeline_audio(
    segments: list[tuple[str, int]],
    output_path: str,
    duration_ms: int,
    volume: float = 1.0,
    *,
    normalize_loudness: bool = True,
) -> None:
    """把各条配音按时间轴叠加到整条配音轨（NumPy O(Σclip) 累加 + 响度归一化 + 软限幅）。"""
    sr = _TIMELINE_SAMPLE_RATE
    ch = _TIMELINE_CHANNELS
    total_samples = max(1, int(round(max(duration_ms, 1) * sr / 1000.0)))
    timeline = np.zeros((total_samples, ch), dtype=np.float32)
    vol = max(0.0, float(volume))

    for audio_path, start_ms in segments:
        clip = load_audio(audio_path)
        samples = _segment_to_float32(clip, sample_rate=sr, channels=ch)
        if samples.shape[0] == 0:
            continue
        if normalize_loudness:
            samples = normalize_speech_samples(samples, sr)
        if vol != 1.0:
            samples = samples * vol
        start_idx = max(0, int(round(max(0, start_ms) * sr / 1000.0)))
        end_idx = start_idx + samples.shape[0]
        if end_idx > timeline.shape[0]:
            grown = np.zeros((end_idx, ch), dtype=np.float32)
            grown[: timeline.shape[0]] = timeline
            timeline = grown
        timeline[start_idx:end_idx] += samples

    timeline = _soft_limit(timeline, ceiling_dbfs=_PEAK_CEILING_DBFS)
    pcm16 = np.clip(np.round(timeline * 32767.0), -32768, 32767).astype(np.int16)
    out_segment = AudioSegment(
        data=pcm16.tobytes(),
        sample_width=2,
        frame_rate=sr,
        channels=ch,
    )
    suffix = Path(output_path).suffix.lower().lstrip(".") or "wav"
    fmt = "mp3" if suffix == "mp3" else "wav"
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    out_segment.export(output_path, format=fmt)


def mux_dubbed_audio(
    video_path: str,
    audio_path: str,
    output_path: str,
    *,
    mix_original_audio: bool = False,
    duck_original_audio: bool = False,
    original_audio_volume: float = 0.25,
    dubbed_audio_volume: float = 1.0,
) -> None:
    """Replace, mix, or dynamically duck a media file's audio track with dubbed audio.

    源带视频流（mp4/mkv…）→ 复制视频 + 替换/混音/闪避音频，输出视频容器（aac）。
    源为纯音频（mp3/m4a…）→ 没有视频流可 map/copy，强行 ``-map 0:v:0`` 会让 ffmpeg
    以 exit 234 报 "Stream map '0:v:0' matches no streams"；此时只输出配音后的音频，
    编码器交给 ffmpeg 按输出扩展名自动选择。

    注意：FFmpeg ``amix`` 默认 ``normalize=1`` 会把两路各压 -6 dB；必须显式
    ``normalize=0`` 并接 ``alimiter``，既保住人声响度又避免混音削波。
    """
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    info = probe_media(video_path)  # 一次探测同时拿视频/音频流有无
    has_video = info is not None and info.has_video
    mix = mix_original_audio and info is not None and info.has_audio

    cmd = ["ffmpeg", "-y", "-v", "error", "-i", video_path, "-i", audio_path]
    if mix and duck_original_audio:
        # 动态侧链闪避（sidechaincompress）：统一两路采样率与立体声布局（避免单声道/5.1
        # 原视频导致 amix 下混或增益偏移）；alimiter 关掉 level 自动增益保持阈值以下 0 dB。
        cmd += [
            "-filter_complex",
            f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={original_audio_volume}[orig];"
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={dubbed_audio_volume},asplit=2[dub][sc];"
            "[orig][sc]sidechaincompress=threshold=0.02:ratio=8:attack=20:release=300:makeup=1[ducked];"
            "[ducked][dub]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
            "alimiter=limit=0.95:attack=5:release=50:level=false[a]",
        ]
        audio_map = "[a]"
    elif mix:
        cmd += [
            "-filter_complex",
            f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={original_audio_volume}[a0];"
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={dubbed_audio_volume}[a1];"
            "[a0][a1]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
            "alimiter=limit=0.95:attack=5:release=50:level=false[a]",
        ]
        audio_map = "[a]"
    elif abs(dubbed_audio_volume - 1.0) > 1e-4:
        cmd += [
            "-filter_complex",
            f"[1:a]volume={dubbed_audio_volume},alimiter=limit=0.95:attack=5:release=50:level=false[a]",
        ]
        audio_map = "[a]"
    else:
        audio_map = "1:a:0"

    if has_video:
        cmd += [
            "-map", "0:v:0",
            "-map", audio_map,
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "192k",
            "-strict", "-2",
            "-movflags", "+faststart",
        ]
    else:
        # 纯音频源：无视频流，只输出配音音频；不指定 -c:a，让 ffmpeg 按扩展名挑编码器。
        cmd += ["-map", audio_map]
    cmd.append(output_path)
    subprocess.run(cmd, check=True)


def _atempo_filters(factor: float) -> list[str]:
    filters = []
    remaining = factor
    while remaining > 2.0:
        filters.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        filters.append("atempo=0.5")
        remaining /= 0.5
    filters.append(f"atempo={remaining:.6f}")
    return filters


def _linear_to_db(volume: float) -> float:
    if volume <= 0:
        return -120.0
    return 20 * math.log10(volume)


def _video_has_video_stream(video_path: str) -> bool:
    """探测失败时按无处理。"""
    info = probe_media(video_path)
    return info is not None and info.has_video


def _video_has_audio(video_path: str) -> bool:
    """探测失败时按无处理。"""
    info = probe_media(video_path)
    return info is not None and info.has_audio
