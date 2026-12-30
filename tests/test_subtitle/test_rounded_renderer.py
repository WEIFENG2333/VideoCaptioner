"""单遍圆角背景字幕渲染器（rounded_renderer）与内置字体回退契约测试。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from videocaptioner.core.asr.asr_data import ASRData, ASRDataSeg
from videocaptioner.core.entities import SubtitleLayoutEnum
from videocaptioner.core.subtitle.font_utils import get_font
from videocaptioner.core.subtitle.rounded_renderer import (
    _build_subtitle_timeline,
    _escape_ffconcat_path,
    render_rounded_video,
)


class TestBuildSubtitleTimeline:
    def test_fills_leading_middle_and_trailing_gaps(self):
        tl = _build_subtitle_timeline([(1.0, 2.5, 0), (4.0, 5.0, 1)], video_duration=6.0)
        assert tl == [
            (0.0, 1.0, ()),
            (1.0, 2.5, (0,)),
            (2.5, 4.0, ()),
            (4.0, 5.0, (1,)),
            (5.0, 6.0, ()),
        ]

    def test_handles_overlapping_cues_and_clamping(self):
        tl = _build_subtitle_timeline([(-1.0, 3.0, 0), (2.0, 7.0, 1)], video_duration=5.0)
        assert tl == [
            (0.0, 2.0, (0,)),
            (2.0, 3.0, (0, 1)),
            (3.0, 5.0, (1,)),
        ]

    def test_escape_ffconcat_path_escapes_quotes(self):
        p = Path("/tmp/it's a test/sub.png")
        assert _escape_ffconcat_path(p) == r"/tmp/it'\''s a test/sub.png"


class TestFontFallback:
    def test_empty_font_name_falls_back_to_builtin_truetype_font(self):
        """未传字体名或传不存在字体名时必须命中内置 TTF，而非 PIL 10px 位图默认字体。"""
        font = get_font(36, "")
        assert getattr(font, "path", None), "应命中内置 TTF 路径而非 load_default()"
        font2 = get_font(36, "NoSuchFontNameXYZ_12345")
        assert getattr(font2, "path", None)


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_render_rounded_video_single_pass_timing_and_progress(tmp_path):
    """端到端单遍渲染：验证空档无字幕、字幕时段有可见气泡，且进度在 30→100% 递增。"""
    src = tmp_path / "src.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "color=c=black:s=640x360:d=3:r=25",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(src),
        ],
        check=True,
    )
    asr = ASRData([ASRDataSeg("测试圆角字幕", 1000, 2000)])
    out = tmp_path / "out.mp4"
    percents: list[int] = []

    render_rounded_video(
        str(src),
        asr,
        str(out),
        rounded_style={"bg_color": "#ffffffe0", "text_color": "#000000"},
        layout=SubtitleLayoutEnum.ONLY_ORIGINAL,
        preset="ultrafast",
        progress_callback=lambda pct, _msg: percents.append(int(pct)),
    )
    assert out.exists() and out.stat().st_size > 0
    assert percents and percents[-1] == 100

    def _frame_mean(ts: str) -> float:
        png = tmp_path / f"frame_{ts}.png"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", ts, "-i", str(out), "-frames:v", "1", str(png)],
            check=True,
        )
        return float(np.asarray(Image.open(png)).mean())

    # 0.3s 与 2.6s 处于空档（纯黑背景 mean≈0），1.5s 处有亮色圆角字幕气泡（mean 明显 > 2）
    assert _frame_mean("0.3") < 1.0
    assert _frame_mean("1.5") > 2.0
    assert _frame_mean("2.6") < 1.0
