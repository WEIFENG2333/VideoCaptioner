import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, List, Optional, Union

from ...config import BIN_PATH, MODEL_PATH, find_binary
from ..utils.logger import setup_logger
from ..utils.subprocess_helper import StreamReader, managed_popen
from .asr_data import ASRData, ASRDataSeg
from .base import BaseASR
from .status import ASRStatus

logger = setup_logger("whisper_asr")


def _is_const_me_whisper(exe_path: Path) -> bool:
    """Only the legacy Windows Const-me ``whisper-cpp.exe`` lacks ``--output-file``/``--no-gpu``."""
    return os.name == "nt" and exe_path.stem.lower() == "whisper-cpp"


def _build_subprocess_env(exe_path: Path) -> dict[str, str]:
    """Ensure DLL search path covers both the executable dir and PyInstaller ``_MEIPASS``."""
    env = os.environ.copy()
    if os.name != "nt":
        return env
    extra_dirs: list[str] = []
    exe_dir = str(exe_path.parent)
    if exe_dir and exe_dir != ".":
        extra_dirs.append(exe_dir)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        extra_dirs.append(str(meipass))
    if extra_dirs:
        current = env.get("PATH", "")
        env["PATH"] = os.pathsep.join(extra_dirs + ([current] if current else []))
    return env


def _format_whisper_cpp_error(returncode: int, stderr_lines: list[str]) -> str:
    if os.name == "nt" and returncode in (-1073741515, 3221225781):
        return (
            f"Whisper.cpp 启动失败（缺少运行库 DLL，退出码 {returncode}）。"
            "请安装 Microsoft Visual C++ Redistributable (x64) 或重新安装应用。"
        )
    tail = "\n".join(line for line in stderr_lines[-6:] if line).strip()
    if tail:
        return f"Whisper.cpp failed with code {returncode}: {tail}"
    return f"Whisper.cpp failed with code: {returncode}"


class WhisperCppASR(BaseASR):
    """Whisper.cpp local ASR implementation.

    Runs whisper.cpp binary for local ASR processing.
    """

    def __init__(
        self,
        audio_input: Union[str, bytes],
        language="en",
        whisper_cpp_path=None,
        whisper_model=None,
        use_cache: bool = False,
        need_word_time_stamp: bool = False,
    ):
        super().__init__(audio_input, use_cache)

        if isinstance(audio_input, str):
            assert os.path.exists(audio_input), f"Audio file not found: {audio_input}"
            assert audio_input.endswith(
                ".wav"
            ), f"Audio must be WAV format: {audio_input}"

        # Auto-detect whisper executable if not provided
        if whisper_cpp_path is None:
            whisper_cpp_path = detect_whisper_executable()

        # Find model file in models directory
        if whisper_model:
            models_dir = Path(MODEL_PATH)
            model_files = list(models_dir.glob(f"*ggml*{whisper_model}*.bin"))
            if not model_files:
                raise ValueError(
                    f"Model file not found in {models_dir} for: {whisper_model}"
                )
            model_path = str(model_files[0])
            logger.debug(f"Model found: {model_path}")
        else:
            raise ValueError("whisper_model cannot be empty")

        self.model_path = model_path
        self.whisper_cpp_path = Path(whisper_cpp_path)
        self.need_word_time_stamp = need_word_time_stamp
        self.language = language

        self.process = None

    def _make_segments(self, resp_data: str) -> List[ASRDataSeg]:
        asr_data = ASRData.from_srt(resp_data)
        # 过滤掉纯音乐标记
        filtered_segments = []
        for seg in asr_data.segments:
            text = seg.text.strip()
            # 保留不以【、[、(、（开头的文本
            if not (
                text.startswith("【")
                or text.startswith("[")
                or text.startswith("(")
                or text.startswith("（")
            ):
                filtered_segments.append(seg)
        return filtered_segments

    def _build_command(
        self, wav_path, output_path, is_const_me_version: bool
    ) -> list[str]:
        """Build whisper-cpp command line arguments."""
        whisper_params = [
            str(self.whisper_cpp_path),
            "-m",
            str(self.model_path),
            "-f",
            str(wav_path),
            "-l",
            self.language or "auto",
            "--output-srt",
        ]

        if not is_const_me_version:
            if sys.platform != "darwin":
                try:
                    has_gpu_marker = (Path(BIN_PATH) / ".whisper-cpp-gpu.installed").is_file()
                except OSError:
                    has_gpu_marker = False
                if not has_gpu_marker:
                    whisper_params.append("--no-gpu")

            whisper_params.extend(
                ["--output-file", str(output_path.with_suffix(""))]
            )

        if self.language == "zh":
            whisper_params.extend(
                ["--prompt", "你好，我们需要使用简体中文，以下是普通话的句子。"]
            )

        return whisper_params

    def _run(
        self, callback: Optional[Callable[[int, str], None]] = None, **kwargs: Any
    ) -> str:
        def _default_callback(_progress: int, _message: str) -> None:
            pass

        if callback is None:
            callback = _default_callback

        is_const_me_version = _is_const_me_whisper(self.whisper_cpp_path)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_path:
            temp_dir = Path(temp_path)
            wav_path = temp_dir / "whisper_cpp_audio.wav"
            output_path = wav_path.with_suffix(".srt")

            try:
                # 复制音频文件
                if isinstance(self.audio_input, str):
                    shutil.copy2(self.audio_input, wav_path)
                else:
                    if self.file_binary:
                        wav_path.write_bytes(self.file_binary)
                    else:
                        raise ValueError("No audio data available")

                # Build command
                whisper_params = self._build_command(
                    wav_path, output_path, is_const_me_version
                )
                logger.debug("Whisper.cpp command: %s", " ".join(whisper_params))

                # Get audio duration
                total_duration = max(self.audio_duration, 1)
                logger.debug("Audio duration: %d seconds", total_duration)

                stderr_lines: list[str] = []

                # Start process (tracked for clean cancellation)
                with managed_popen(
                    whisper_params,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=_build_subprocess_env(self.whisper_cpp_path),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                ) as proc:
                    self.process = proc
                    logger.debug(f"Whisper.cpp process started, PID: {proc.pid}")

                    reader = StreamReader(proc)
                    reader.start_reading()

                    last_progress = 0

                    while True:
                        if proc.poll() is not None:
                            time.sleep(0.2)
                            for stream_name, line in reader.get_remaining_output():
                                if stream_name == "stderr":
                                    stripped = line.strip()
                                    if stripped:
                                        stderr_lines.append(stripped)
                                    logger.debug(f"[stderr] {stripped}")
                            break

                        output = reader.get_output(timeout=0.1)
                        if output:
                            stream_name, line = output

                            if stream_name == "stdout":
                                logger.debug(f"[stdout] {line.strip()}")

                                if " --> " in line and "[" in line:
                                    try:
                                        time_str = (
                                            line.split("[")[1].split(" -->")[0].strip()
                                        )
                                        parts = time_str.split(":")
                                        current_time = sum(
                                            float(x) * y
                                            for x, y in zip(reversed(parts), [1, 60, 3600])
                                        )
                                        progress = int(
                                            min(current_time / total_duration * 100, 98)
                                        )

                                        if progress > last_progress:
                                            last_progress = progress
                                            callback(progress, f"{progress}%")
                                    except (ValueError, IndexError) as e:
                                        logger.debug(f"Progress parse failed: {e}")
                            else:
                                stripped = line.strip()
                                if stripped:
                                    stderr_lines.append(stripped)
                                logger.debug(f"[stderr] {stripped}")

                    if proc.returncode != 0:
                        raise RuntimeError(
                            _format_whisper_cpp_error(proc.returncode, stderr_lines)
                        )

                callback(*ASRStatus.COMPLETED.callback_tuple())
                logger.debug("Whisper.cpp ASR completed")

                fallback_srt = wav_path.with_name(f"{wav_path.name}.srt")
                srt_path = output_path if output_path.exists() else fallback_srt
                if not srt_path.exists():
                    time.sleep(1)
                    srt_path = output_path if output_path.exists() else fallback_srt
                    if not srt_path.exists():
                        raise RuntimeError(f"Output file not generated: {output_path}")

                return srt_path.read_text(encoding="utf-8")

            except Exception as e:
                logger.exception("ASR processing failed")
                raise RuntimeError(f"SRT generation failed: {str(e)}") from e
            finally:
                self.process = None

    def _get_key(self):
        return f"{self.crc32_hex}-{self.need_word_time_stamp}-{self.model_path}-{self.language}"

    def get_audio_duration(self, filepath: str) -> int:
        """Get audio file duration in seconds using ffmpeg."""
        try:
            cmd = ["ffmpeg", "-i", filepath]
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            info = result.stderr
            if duration_match := re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", info):
                hours, minutes, seconds = map(float, duration_match.groups())
                duration_seconds = hours * 3600 + minutes * 60 + seconds
                return int(duration_seconds)
            return 600
        except Exception as e:
            logger.exception("Failed to get audio duration: %s", str(e))
            return 600


def detect_whisper_executable() -> str:
    """Detect available whisper-cpp executable name."""
    for name in ("whisper-cli", "whisper-cpp"):
        found = find_binary(name)
        if found:
            return found
    raise RuntimeError("Neither 'whisper-cli' nor 'whisper-cpp' found in PATH.")


if __name__ == "__main__":
    # 简短示例
    asr = WhisperCppASR(
        audio_input="audio.mp3",
        whisper_model="tiny",
        whisper_cpp_path="bin/whisper-cpp.exe",
        language="en",
        need_word_time_stamp=True,
    )
    asr_data = asr._run(callback=print)
