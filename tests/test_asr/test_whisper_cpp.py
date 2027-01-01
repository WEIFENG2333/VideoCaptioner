"""WhisperCppASR 命令构造、环境 PATH 注入与错误格式化单元测试（离线）。"""

from __future__ import annotations

import os as _real_os
import sys as _real_sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from videocaptioner.core.asr import whisper_cpp as wc


class _ModuleProxy:
    """Module-local attribute override without mutating global stdlib modules (e.g. os.name)."""

    def __init__(self, module, **overrides):
        self._module = module
        self._overrides = overrides

    def __getattr__(self, name):
        if name in self._overrides:
            return self._overrides[name]
        return getattr(self._module, name)


def test_whisper_cli_on_windows_is_not_const_me(monkeypatch):
    monkeypatch.setattr(wc, "os", _ModuleProxy(_real_os, name="nt"))
    assert wc._is_const_me_whisper(Path("C:/bin/whisper-cli.exe")) is False
    assert wc._is_const_me_whisper(Path("C:/bin/whisper-cpp.exe")) is True


def test_whisper_cli_windows_command_includes_output_file_and_no_gpu(
    tmp_path, monkeypatch
):
    model = tmp_path / "ggml-tiny.bin"
    model.write_bytes(b"GGML")
    exe = tmp_path / "whisper-cli.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(wc, "MODEL_PATH", tmp_path)
    monkeypatch.setattr(wc, "BIN_PATH", tmp_path)
    monkeypatch.setattr(wc, "os", _ModuleProxy(_real_os, name="nt"))
    monkeypatch.setattr(wc, "sys", _ModuleProxy(_real_sys, platform="win32"))

    asr = wc.WhisperCppASR(
        audio_input=b"RIFF",
        language="en",
        whisper_cpp_path=str(exe),
        whisper_model="tiny",
    )
    wav_path = tmp_path / "whisper_cpp_audio.wav"
    out_path = wav_path.with_suffix(".srt")
    cmd = asr._build_command(
        wav_path, out_path, wc._is_const_me_whisper(asr.whisper_cpp_path)
    )
    assert "--output-file" in cmd
    assert str(out_path.with_suffix("")) in cmd
    assert "--no-gpu" in cmd


def test_build_subprocess_env_prepends_exe_dir_and_meipass(tmp_path, monkeypatch):
    exe = tmp_path / "bin" / "whisper-cli.exe"
    meipass = tmp_path / "_internal"
    monkeypatch.setattr(wc, "os", _ModuleProxy(_real_os, name="nt"))
    monkeypatch.setattr(wc, "sys", _ModuleProxy(_real_sys, _MEIPASS=str(meipass)))

    env = wc._build_subprocess_env(exe)
    parts = env["PATH"].split(wc.os.pathsep)
    assert parts[0] == str(exe.parent)
    assert parts[1] == str(meipass)


def test_format_whisper_cpp_error_explains_missing_dll(monkeypatch):
    monkeypatch.setattr(wc, "os", _ModuleProxy(_real_os, name="nt"))
    msg = wc._format_whisper_cpp_error(-1073741515, [])
    assert "DLL" in msg
    assert "Visual C++" in msg


def test_run_falls_back_to_wav_dot_srt_when_present(tmp_path, monkeypatch):
    model = tmp_path / "ggml-tiny.bin"
    model.write_bytes(b"GGML")
    exe = tmp_path / "whisper-cli.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(wc, "MODEL_PATH", tmp_path)
    monkeypatch.setattr(wc, "BIN_PATH", tmp_path)

    asr = wc.WhisperCppASR(
        audio_input=b"RIFF",
        language="en",
        whisper_cpp_path=str(exe),
        whisper_model="tiny",
    )
    monkeypatch.setattr(asr, "get_audio_duration", lambda _p: 3)

    class _FakeProc:
        pid = 1234
        returncode = 0
        stdout = None
        stderr = None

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
            wav_idx = self._cmd.index("-f") + 1
            wav = Path(self._cmd[wav_idx])
            # 模拟只产出 audio.wav.srt 的旧版行为
            wav.with_name(f"{wav.name}.srt").write_text(
                "1\n00:00:00,000 --> 00:00:01,000\nhello\n", encoding="utf-8"
            )
            return _FakeProc()

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(wc, "managed_popen", lambda cmd, **kw: _FakeCtx(cmd))
    monkeypatch.setattr(wc, "StreamReader", _FakeReader)

    out = asr._run()
    assert "hello" in out


def test_nonzero_exit_includes_stderr_tail(tmp_path, monkeypatch):
    model = tmp_path / "ggml-tiny.bin"
    model.write_bytes(b"GGML")
    exe = tmp_path / "whisper-cli.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setattr(wc, "MODEL_PATH", tmp_path)
    monkeypatch.setattr(wc, "BIN_PATH", tmp_path)

    asr = wc.WhisperCppASR(
        audio_input=b"RIFF",
        language="en",
        whisper_cpp_path=str(exe),
        whisper_model="tiny",
    )
    monkeypatch.setattr(asr, "get_audio_duration", lambda _p: 3)

    proc = SimpleNamespace(pid=1, returncode=2, poll=lambda: 2)

    class _FakeReader:
        def __init__(self, _proc):
            pass

        def start_reading(self):
            pass

        def get_remaining_output(self):
            return [("stderr", "failed to load model\n")]

        def get_output(self, timeout=0.1):
            return None

    class _FakeCtx:
        def __enter__(self):
            return proc

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(wc, "managed_popen", lambda cmd, **kw: _FakeCtx())
    monkeypatch.setattr(wc, "StreamReader", _FakeReader)

    with pytest.raises(RuntimeError, match="failed to load model"):
        asr._run()
