"""FasterWhisperASR 程序发现与 WinError 193 异常提示单元测试（离线）。"""

from __future__ import annotations

import errno
from pathlib import Path

import pytest

from videocaptioner.core.asr import faster_whisper as fw


def _isolate_dirs(tmp_path: Path, monkeypatch):
    xxl_dir = tmp_path / "bin" / "Faster-Whisper-XXL"
    bin_dir = tmp_path / "bin"
    bundled_dir = tmp_path / "bundled"
    xxl_dir.mkdir(parents=True)
    bundled_dir.mkdir(parents=True)
    monkeypatch.setattr(fw, "FASTER_WHISPER_PATH", xxl_dir)
    monkeypatch.setattr(fw, "BIN_PATH", bin_dir)
    monkeypatch.setattr(fw, "BUNDLED_BIN_PATH", bundled_dir)
    monkeypatch.setattr(fw.shutil, "which", lambda _name: None)
    return xxl_dir, bin_dir, bundled_dir


def test_cuda_discovers_newly_installed_xxl_without_path_restart(tmp_path, monkeypatch):
    xxl_dir, _, _ = _isolate_dirs(tmp_path, monkeypatch)
    exe = xxl_dir / "faster-whisper-xxl.exe"
    exe.write_bytes(b"MZ_VALID")

    asr = fw.FasterWhisperASR(
        audio_input=b"RIFF",
        faster_whisper_program="faster-whisper-xxl",
        whisper_model="large-v3",
        model_dir=str(tmp_path),
        device="cuda",
        ff_mdx_kim2=True,
    )
    assert Path(asr.faster_whisper_program) == exe
    cmd = asr._build_command(str(tmp_path / "a.wav"))
    assert "--ff_mdx_kim2" in cmd


def test_ignores_zero_byte_corrupted_xxl_stub(tmp_path, monkeypatch):
    xxl_dir, _, _ = _isolate_dirs(tmp_path, monkeypatch)
    (xxl_dir / "faster-whisper-xxl.exe").write_bytes(b"")

    with pytest.raises(EnvironmentError, match="faster-whisper-xxl"):
        fw.FasterWhisperASR(
            audio_input=b"RIFF",
            faster_whisper_program="faster-whisper-xxl",
            whisper_model="large-v3",
            model_dir=str(tmp_path),
            device="cuda",
        )


def test_cpu_mode_discovers_whisper_faster_binary(tmp_path, monkeypatch):
    _, bin_dir, _ = _isolate_dirs(tmp_path, monkeypatch)
    cpu_exe = bin_dir / "whisper-faster.exe"
    cpu_exe.write_bytes(b"MZ_CPU")

    asr = fw.FasterWhisperASR(
        audio_input=b"RIFF",
        faster_whisper_program="whisper-faster.exe",
        whisper_model="tiny",
        model_dir=str(tmp_path),
        device="cpu",
        vad_method="silero_v4",
    )
    assert Path(asr.faster_whisper_program) == cpu_exe
    assert asr.vad_method == ""


def test_winerror_193_produces_actionable_chinese_error(tmp_path, monkeypatch):
    xxl_dir, _, _ = _isolate_dirs(tmp_path, monkeypatch)
    (xxl_dir / "faster-whisper-xxl.exe").write_bytes(b"CORRUPT")

    asr = fw.FasterWhisperASR(
        audio_input=b"RIFF",
        faster_whisper_program="faster-whisper-xxl",
        whisper_model="large-v3",
        model_dir=str(tmp_path),
        device="cuda",
    )

    def fake_popen(*args, **kwargs):
        err = OSError(errno.ENOEXEC, "Exec format error")
        err.winerror = 193  # type: ignore[attr-defined]
        raise err

    monkeypatch.setattr(fw.subprocess, "Popen", fake_popen)

    with pytest.raises(RuntimeError, match="运行程序无效或已损坏") as exc_info:
        asr._run()
    assert "管理模型" in str(exc_info.value)


def test_auto_device_prefers_xxl_and_falls_back_to_cpu_binary(tmp_path, monkeypatch):
    xxl_dir, bin_dir, _ = _isolate_dirs(tmp_path, monkeypatch)
    cpu_exe = bin_dir / "whisper-faster.exe"
    cpu_exe.write_bytes(b"MZ_CPU")

    # 无 XXL 时 device="auto" 回退到 CPU 二进制并切 device="cpu"
    asr_cpu = fw.FasterWhisperASR(
        audio_input=b"RIFF",
        faster_whisper_program="faster-whisper-xxl.exe",
        whisper_model="tiny",
        model_dir=str(tmp_path),
        device="auto",
        vad_method="silero_v4",
    )
    assert Path(asr_cpu.faster_whisper_program) == cpu_exe
    assert asr_cpu.device == "cpu"
    assert asr_cpu.vad_method == ""

    # 有 XXL 时 device="auto" 解析出 XXL 完整路径并保持 device="auto"
    xxl_exe = xxl_dir / "faster-whisper-xxl.exe"
    xxl_exe.write_bytes(b"MZ_XXL")
    asr_xxl = fw.FasterWhisperASR(
        audio_input=b"RIFF",
        faster_whisper_program="faster-whisper-xxl.exe",
        whisper_model="tiny",
        model_dir=str(tmp_path),
        device="auto",
    )
    assert Path(asr_xxl.faster_whisper_program) == xxl_exe
    assert asr_xxl.device == "auto"


def test_winerror_1455_produces_friendly_pagefile_error(tmp_path, monkeypatch):
    xxl_dir, _, _ = _isolate_dirs(tmp_path, monkeypatch)
    (xxl_dir / "faster-whisper-xxl.exe").write_bytes(b"MZ_XXL")

    asr = fw.FasterWhisperASR(
        audio_input=b"RIFF",
        faster_whisper_program="faster-whisper-xxl",
        whisper_model="large-v3",
        model_dir=str(tmp_path),
        device="auto",
    )

    def fake_popen(*args, **kwargs):
        err = OSError(12, "Pagefile too small")
        err.winerror = 1455  # type: ignore[attr-defined]
        raise err

    monkeypatch.setattr(fw.subprocess, "Popen", fake_popen)
    with pytest.raises(RuntimeError, match="页面文件"):
        asr._run()


def test_cuda_without_nvidia_gpu_advises_auto_or_cpu(tmp_path, monkeypatch):
    _isolate_dirs(tmp_path, monkeypatch)
    monkeypatch.setattr(fw, "has_cuda_gpu", lambda: False)

    with pytest.raises(EnvironmentError, match="auto 或 cpu"):
        fw.FasterWhisperASR(
            audio_input=b"RIFF",
            faster_whisper_program="faster-whisper-xxl",
            whisper_model="tiny",
            model_dir=str(tmp_path),
            device="cuda",
        )


def test_missing_output_file_does_not_attribute_error_on_cleared_process(
    tmp_path, monkeypatch
):
    _, bin_dir, _ = _isolate_dirs(tmp_path, monkeypatch)
    (bin_dir / "whisper-faster.exe").write_bytes(b"MZ_CPU")

    asr = fw.FasterWhisperASR(
        audio_input=b"RIFF",
        faster_whisper_program="whisper-faster.exe",
        whisper_model="tiny",
        model_dir=str(tmp_path),
        device="cpu",
    )

    class _FakeProc:
        returncode = 0

        def poll(self):
            return 0

    class _FakeReader:
        def __init__(self, _proc):
            pass

        def start_reading(self):
            pass

        def get_remaining_output(self):
            return [("stdout", "Subtitles are written to out.srt\n")]

        def get_output(self, timeout=0.1):
            return None

    class _FakeCtx:
        def __enter__(self):
            return _FakeProc()

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(fw, "managed_popen", lambda cmd, **kw: _FakeCtx())
    monkeypatch.setattr(fw, "StreamReader", _FakeReader)

    with pytest.raises(RuntimeError, match="输出文件不存在"):
        asr._run()


def test_nonzero_exit_fails_even_if_srt_and_completion_line_exist(
    tmp_path, monkeypatch
):
    _, bin_dir, _ = _isolate_dirs(tmp_path, monkeypatch)
    (bin_dir / "whisper-faster.exe").write_bytes(b"MZ_CPU")

    asr = fw.FasterWhisperASR(
        audio_input=b"RIFF",
        faster_whisper_program="whisper-faster.exe",
        whisper_model="tiny",
        model_dir=str(tmp_path),
        device="cpu",
    )

    class _FakeProc:
        returncode = 1

        def poll(self):
            return 1

    class _FakeReader:
        def __init__(self, _proc):
            pass

        def start_reading(self):
            pass

        def get_remaining_output(self):
            return [("stdout", "100%\n"), ("stdout", "Subtitles are written to out.srt\n")]

        def get_output(self, timeout=0.1):
            return None

    class _FakeCtx:
        def __init__(self, cmd):
            self._cmd = cmd

        def __enter__(self):
            # Even if an SRT was partially written before the crash, nonzero exit must fail.
            wav_path = next(Path(arg) for arg in self._cmd if arg.endswith(".wav"))
            wav_path.with_suffix(".srt").write_text(
                "1\n00:00:00,000 --> 00:00:01,000\npartial\n", encoding="utf-8"
            )
            return _FakeProc()

        def __exit__(self, *args):
            return False

    events = []
    monkeypatch.setattr(fw, "managed_popen", lambda cmd, **kw: _FakeCtx(cmd))
    monkeypatch.setattr(fw, "StreamReader", _FakeReader)

    with pytest.raises(RuntimeError, match="退出码 1"):
        asr._run(callback=lambda p, m: events.append((p, m)))
    assert all(p != 100 for p, _ in events)


def test_zero_exit_with_srt_succeeds_without_completion_stdout_line(
    tmp_path, monkeypatch
):
    _, bin_dir, _ = _isolate_dirs(tmp_path, monkeypatch)
    (bin_dir / "whisper-faster.exe").write_bytes(b"MZ_CPU")

    asr = fw.FasterWhisperASR(
        audio_input=b"RIFF",
        faster_whisper_program="whisper-faster.exe",
        whisper_model="tiny",
        model_dir=str(tmp_path),
        device="cpu",
    )

    class _FakeProc:
        returncode = 0

        def poll(self):
            return 0

    class _FakeReader:
        def __init__(self, _proc):
            pass

        def start_reading(self):
            pass

        def get_remaining_output(self):
            return []

        def get_output(self, timeout=0.1):
            return None

    class _FakeCtx:
        def __init__(self, cmd):
            self._cmd = cmd

        def __enter__(self):
            wav_path = next(Path(arg) for arg in self._cmd if arg.endswith(".wav"))
            wav_path.with_suffix(".srt").write_text(
                "1\n00:00:00,000 --> 00:00:01,000\nshort clip\n", encoding="utf-8"
            )
            return _FakeProc()

        def __exit__(self, *args):
            return False

    events = []
    monkeypatch.setattr(fw, "managed_popen", lambda cmd, **kw: _FakeCtx(cmd))
    monkeypatch.setattr(fw, "StreamReader", _FakeReader)

    out = asr._run(callback=lambda p, m: events.append((p, m)))
    assert "short clip" in out
    assert sum(1 for p, _ in events if p == 100) == 1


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
def test_is_rtx_50_series_detects_rtx_pro_blackwell(monkeypatch, gpu_name, expected):
    from types import SimpleNamespace

    fake_gputil = SimpleNamespace(getGPUs=lambda: [SimpleNamespace(name=gpu_name)])
    monkeypatch.setattr(fw, "GPUtil", fake_gputil)
    assert fw.is_rtx_50_series() is expected


def test_is_rtx_50_series_without_gputil(monkeypatch):
    monkeypatch.setattr(fw, "GPUtil", None)
    assert fw.is_rtx_50_series() is False


def test_build_command_adds_float16_for_rtx_pro_blackwell(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _, bin_dir, _ = _isolate_dirs(tmp_path, monkeypatch)
    (bin_dir / "faster-whisper-xxl.exe").write_bytes(b"MZ_GPU")
    fake_gputil = SimpleNamespace(
        getGPUs=lambda: [
            SimpleNamespace(name="NVIDIA RTX PRO 6000 Blackwell Workstation Edition")
        ]
    )
    monkeypatch.setattr(fw, "GPUtil", fake_gputil)
    monkeypatch.setattr(fw, "has_cuda_gpu", lambda: True)

    asr = fw.FasterWhisperASR(
        audio_input=b"RIFF",
        faster_whisper_program="faster-whisper-xxl.exe",
        whisper_model="tiny",
        model_dir=str(tmp_path),
        device="cuda",
    )
    cmd = asr._build_command(str(tmp_path / "audio.wav"))
    assert "--compute_type" in cmd
    assert cmd[cmd.index("--compute_type") + 1] == "float16"
