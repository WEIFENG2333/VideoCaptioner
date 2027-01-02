"""Tests for container-aware soft subtitle codec selection and real MKV/MP4 soft muxing."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from videocaptioner.core.utils.video_utils import _soft_subtitle_codec, add_subtitles


@pytest.mark.parametrize(
    "out_ext,sub_ext,expected",
    [
        (".mp4", ".srt", "mov_text"),
        (".mp4", ".ass", "mov_text"),
        (".mov", ".srt", "mov_text"),
        (".m4v", ".vtt", "mov_text"),
        (".mkv", ".srt", "srt"),
        (".mkv", ".vtt", "srt"),
        (".mkv", ".ass", "ass"),
        (".mkv", ".ssa", "ass"),
        (".webm", ".srt", None),
        (".avi", ".srt", None),
        (".flv", ".srt", None),
    ],
)
def test_soft_subtitle_codec_selection(out_ext, sub_ext, expected):
    assert _soft_subtitle_codec(out_ext, sub_ext) == expected


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg required")
@pytest.mark.parametrize("sub_ext,expected_codec", [(".srt", "subrip"), (".ass", "ass")])
def test_add_soft_subtitles_to_mkv_real_ffmpeg(tmp_path: Path, sub_ext: str, expected_codec: str):
    video = tmp_path / "demo.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x180:d=1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(video),
        ],
        check=True,
        capture_output=True,
    )
    sub = tmp_path / f"sub{sub_ext}"
    if sub_ext == ".srt":
        sub.write_text("1\n00:00:00,100 --> 00:00:00,900\n你好 MKV\n", encoding="utf-8")
    else:
        sub.write_text(
            "[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            "Dialogue: 0,0:00:00.10,0:00:00.90,Default,,0,0,0,,你好 MKV ASS\n",
            encoding="utf-8",
        )
    out = tmp_path / f"out_{sub_ext.lstrip('.')}.mkv"
    add_subtitles(str(video), str(sub), str(out), soft_subtitle=True)
    assert out.is_file() and out.stat().st_size > 1000
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name", "-of", "csv=p=0", str(out)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert f"{expected_codec},subtitle" in probe.stdout
