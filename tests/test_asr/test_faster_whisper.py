"""Unit tests for FasterWhisperASR GPU detection and command building."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from videocaptioner.core.asr import faster_whisper
from videocaptioner.core.asr.faster_whisper import FasterWhisperASR, is_rtx_50_series


@pytest.mark.parametrize(
    "gpu_name,expected",
    [
        ("NVIDIA GeForce RTX 5090", True),
        ("NVIDIA GeForce RTX 5080", True),
        ("NVIDIA GeForce RTX 5070 Ti", True),
        ("NVIDIA RTX PRO 6000 Blackwell Workstation Edition", True),
        ("NVIDIA RTX PRO 6000 Blackwell Max-Q Workstation Edition", True),
        ("NVIDIA RTX PRO 6000", True),
        ("NVIDIA RTX PRO 4000 Blackwell", True),
        ("NVIDIA GeForce RTX 4090", False),
        ("NVIDIA RTX 6000 Ada Generation", False),
        ("NVIDIA RTX A6000", False),
        ("NVIDIA GeForce RTX 3090", False),
    ],
)
def test_is_rtx_50_series_detection(gpu_name: str, expected: bool) -> None:
    fake_gputil = SimpleNamespace(getGPUs=lambda: [SimpleNamespace(name=gpu_name)])
    with patch.object(faster_whisper, "GPUtil", fake_gputil):
        assert is_rtx_50_series() is expected


def test_is_rtx_50_series_without_gputil() -> None:
    with patch.object(faster_whisper, "GPUtil", None):
        assert is_rtx_50_series() is False


def test_build_command_adds_float16_for_rtx_pro_blackwell() -> None:
    fake_gputil = SimpleNamespace(
        getGPUs=lambda: [
            SimpleNamespace(name="NVIDIA RTX PRO 6000 Blackwell Workstation Edition")
        ]
    )
    with (
        patch.object(faster_whisper.shutil, "which", return_value="/usr/bin/faster-whisper-xxl"),
        patch.object(faster_whisper, "GPUtil", fake_gputil),
    ):
        asr = FasterWhisperASR(
            audio_input=b"fake-audio",
            faster_whisper_program="faster-whisper-xxl",
            whisper_model="large-v3",
            model_dir="/tmp/models",
            device="cuda",
        )
        cmd = asr._build_command("/tmp/audio.wav")

    assert "--compute_type" in cmd
    idx = cmd.index("--compute_type")
    assert cmd[idx + 1] == "float16"
