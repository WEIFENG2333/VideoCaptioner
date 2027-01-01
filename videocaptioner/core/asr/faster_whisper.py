import errno
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, List, Optional, Union

try:
    import GPUtil
except ImportError:
    GPUtil = None  # type: ignore[assignment]

from videocaptioner.config import BIN_PATH, BUNDLED_BIN_PATH, FASTER_WHISPER_PATH

from ..utils.logger import setup_logger
from ..utils.subprocess_helper import StreamReader, managed_popen
from .asr_data import ASRData, ASRDataSeg
from .base import BaseASR
from .status import ASRStatus

logger = setup_logger("faster_whisper")


def _find_faster_whisper_binary(names: tuple[str, ...]) -> Optional[str]:
    """在应用 bin 目录与 PATH 中查找有效的 Faster-Whisper 可执行文件（跳过 0 字节或被锁定的文件）。"""
    search_dirs = (Path(FASTER_WHISPER_PATH), Path(BIN_PATH), Path(BUNDLED_BIN_PATH))
    for name in names:
        candidates = (f"{name}.exe", name) if os.name == "nt" else (name, f"{name}.exe")
        for directory in search_dirs:
            for filename in candidates:
                cand = directory / filename
                try:
                    if cand.is_file() and cand.stat().st_size > 0:
                        return str(cand)
                except OSError:
                    continue
        found = shutil.which(name)
        if found:
            resolved = Path(found)
            try:
                if not resolved.exists() or (resolved.is_file() and resolved.stat().st_size > 0):
                    return found
            except OSError:
                continue
    return None


class FasterWhisperASR(BaseASR):
    """Faster-Whisper local ASR implementation.

    Runs whisper model locally using faster-whisper/faster-whisper-xxl binary.
    Supports CPU/CUDA acceleration and various VAD methods.
    """

    def __init__(
        self,
        audio_input: Union[str, bytes],
        faster_whisper_program: str,
        whisper_model: str,
        model_dir: str,
        language: str = "zh",
        device: str = "cpu",
        output_dir: Optional[str] = None,
        output_format: str = "srt",
        use_cache: bool = False,
        need_word_time_stamp: bool = False,
        # VAD 相关参数
        vad_filter: bool = True,
        vad_threshold: float = 0.4,
        vad_method: str = "",  # https://github.com/Purfview/whisper-standalone-win/discussions/231
        # 音频处理
        ff_mdx_kim2: bool = False,
        # 文本处理参数
        one_word: int = 0,
        sentence: bool = False,
        max_line_width: int = 100,
        max_line_count: int = 1,
        max_comma: int = 20,
        max_comma_cent: int = 50,
        prompt: Optional[str] = None,
    ):
        super().__init__(audio_input, use_cache)

        # 基本参数
        self.model_path = whisper_model
        self.model_dir = model_dir
        self.faster_whisper_program = faster_whisper_program
        self.need_word_time_stamp = need_word_time_stamp
        self.language = language
        self.device = device
        self.output_dir = output_dir
        self.output_format = output_format

        # VAD 参数
        self.vad_filter = vad_filter
        self.vad_threshold = vad_threshold
        self.vad_method = vad_method

        # 音频处理参数
        self.ff_mdx_kim2 = ff_mdx_kim2

        # 文本处理参数
        self.one_word = one_word
        self.sentence = sentence
        self.max_line_width = max_line_width
        self.max_line_count = max_line_count
        self.max_comma = max_comma
        self.max_comma_cent = max_comma_cent
        self.prompt = prompt

        self.process = None

        # 断句宽度
        if self.language in ["zh", "ja", "ko"]:
            self.max_line_width = 30
        else:
            self.max_line_width = 90

        # 断句选项
        if self.need_word_time_stamp:
            self.one_word = 1
        else:
            self.one_word = 0
            self.sentence = True

        # 根据设备选择程序（同时扫描 BIN_PATH / FASTER_WHISPER_PATH 与 PATH，装完即可用无需重启；
        # 兼容默认 device="auto"，避免漏分支导致未解析绝对路径报 WinError 2）
        normalized_device = (self.device or "auto").strip().lower()
        if normalized_device == "cuda":
            xxl = _find_faster_whisper_binary(("faster-whisper-xxl",))
            if not xxl:
                if not has_cuda_gpu():
                    raise EnvironmentError(
                        "当前设备未检测到可用 NVIDIA 显卡（CUDA），且未找到 faster-whisper-xxl 运行程序。"
                        "请将设备改为 auto 或 cpu；若使用 NVIDIA 显卡，请在「设置 → 转录配置 → 管理模型」中下载 GPU 版运行程序。"
                    )
                raise EnvironmentError(
                    "faster-whisper-xxl 程序未找到，请在「设置 → 转录配置 → 管理模型」中下载 GPU 版运行程序。"
                )
            self.device = "cuda"
            self.faster_whisper_program = xxl
        elif normalized_device == "cpu":
            xxl = _find_faster_whisper_binary(("faster-whisper-xxl",))
            if xxl:
                self.device = "cpu"
                self.faster_whisper_program = xxl
            else:
                cpu_prog = _find_faster_whisper_binary(
                    ("faster-whisper", "whisper-faster", "faster_whisper")
                )
                if not cpu_prog:
                    raise EnvironmentError(
                        "未找到 Faster-Whisper 运行程序，请在「设置 → 转录配置 → 管理模型」中下载。"
                    )
                self.device = "cpu"
                self.faster_whisper_program = cpu_prog
                self.vad_method = ""
        else:
            # auto 或其他未显式指定的设备：优先使用 XXL（支持自动选择 GPU/CPU），否则回退 CPU 版
            xxl = _find_faster_whisper_binary(("faster-whisper-xxl",))
            if xxl:
                self.device = normalized_device or "auto"
                self.faster_whisper_program = xxl
            else:
                cpu_prog = _find_faster_whisper_binary(
                    ("faster-whisper", "whisper-faster", "faster_whisper")
                )
                if not cpu_prog:
                    raise EnvironmentError(
                        "未找到 Faster-Whisper 运行程序，请在「设置 → 转录配置 → 管理模型」中下载。"
                    )
                self.device = "cpu"
                self.faster_whisper_program = cpu_prog
                self.vad_method = ""

    def _build_command(self, audio_input: str) -> List[str]:
        """Build command line arguments for faster-whisper."""

        cmd = [
            str(self.faster_whisper_program),
            "-m",
            str(self.model_path),
            # "--verbose", "true",
            "--print_progress",
        ]

        # 添加模型目录参数
        if self.model_dir:
            cmd.extend(["--model_dir", str(self.model_dir)])

        cmd.extend([str(audio_input), "-d", self.device, "--output_format", self.output_format])

        # 有指定语言才传 -l，空字符串让 faster-whisper 自动检测
        if self.language:
            cmd.extend(["-l", self.language])

        # 输出目录
        if self.output_dir:
            cmd.extend(["-o", str(self.output_dir)])
        else:
            cmd.extend(["-o", "source"])

        # VAD 相关参数
        if self.vad_filter:
            cmd.extend(
                [
                    "--vad_filter",
                    "true",
                    "--vad_threshold",
                    f"{self.vad_threshold:.2f}",
                ]
            )
            if self.vad_method:
                cmd.extend(["--vad_method", self.vad_method])
        else:
            cmd.extend(["--vad_filter", "false"])

        # 人声分离
        if self.ff_mdx_kim2 and Path(self.faster_whisper_program).stem.lower().startswith(
            "faster-whisper-xxl"
        ):
            cmd.append("--ff_mdx_kim2")

        # 文本处理参数
        if self.one_word:
            self.one_word = 1
        else:
            self.one_word = 0
        if self.one_word in [0, 1, 2]:
            cmd.extend(["--one_word", str(self.one_word)])

        if self.sentence:
            cmd.extend(
                [
                    "--sentence",
                    "--max_line_width",
                    str(self.max_line_width),
                    "--max_line_count",
                    str(self.max_line_count),
                    "--max_comma",
                    str(self.max_comma),
                    "--max_comma_cent",
                    str(self.max_comma_cent),
                ]
            )

        # 提示词
        if self.prompt:
            cmd.extend(["--initial_prompt", self.prompt])

        # 完成的提示音
        cmd.extend(["--beep_off"])

        # 检测 50 系显卡，添加 compute_type 参数
        if is_rtx_50_series():
            cmd.extend(["--compute_type", "float16"])

        return cmd

    def _make_segments(self, resp_data: str) -> List[ASRDataSeg]:
        asr_data = ASRData.from_srt(resp_data)

        # 幻觉文本关键词列表
        hallucination_keywords = [
            "请不吝点赞 订阅 转发",
            "打赏支持明镜",
        ]
        # 过滤掉音乐标记和幻觉文本
        filtered_segments = []
        for seg in asr_data.segments:
            text = seg.text.strip()

            # 跳过音乐标记
            if text.startswith(("【", "[", "(", "（")):
                continue

            # 跳过包含幻觉关键词的文本
            if any(keyword in text for keyword in hallucination_keywords):
                continue

            filtered_segments.append(seg)

        return filtered_segments

    def _run(
        self, callback: Optional[Callable[[int, str], None]] = None, **kwargs: Any
    ) -> str:
        def _default_callback(x, y):
            pass

        if callback is None:
            callback = _default_callback

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_path:
            temp_dir = Path(temp_path)
            wav_path = temp_dir / "audio.wav"
            output_path = wav_path.with_suffix(".srt")

            if isinstance(self.audio_input, str):
                shutil.copy2(self.audio_input, wav_path)
            else:
                if self.file_binary:
                    wav_path.write_bytes(self.file_binary)
                else:
                    raise ValueError("No audio data available")

            cmd = self._build_command(str(wav_path))

            logger.debug("Faster Whisper command: %s", " ".join(cmd))
            callback(*ASRStatus.TRANSCRIBING.with_progress(5))

            is_finish = False
            error_msg = ""
            returncode: Optional[int] = None

            try:
                popen_ctx = managed_popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                with popen_ctx as proc:
                    self.process = proc
                    # 使用 StreamReader 处理输出
                    reader = StreamReader(proc)
                    reader.start_reading()

                    last_progress = 0

                    # 实时处理输出
                    while True:
                        if proc.poll() is not None:
                            for _stream_name, line in reader.get_remaining_output():
                                line = line.strip()
                                if line:
                                    if "Subtitles are written to" in line:
                                        is_finish = True
                                    elif "error" in line.lower():
                                        error_msg += line
                                    else:
                                        logger.debug(line)
                            returncode = proc.returncode
                            break

                        output = reader.get_output(timeout=0.1)
                        if output:
                            _stream_name, line = output
                            line = line.strip()
                            if line:
                                if match := re.search(r"(\d+)%", line):
                                    progress = int(match.group(1))
                                    if progress == 100:
                                        is_finish = True
                                    mapped_progress = int(5 + (progress * 0.9))
                                    if mapped_progress > last_progress:
                                        last_progress = mapped_progress
                                        callback(mapped_progress, f"{mapped_progress}%")
                                if "Subtitles are written to" in line:
                                    is_finish = True
                                    callback(*ASRStatus.COMPLETED.callback_tuple())
                                if "error" in line.lower():
                                    error_msg += line
                                    logger.error(line)
                                else:
                                    logger.debug(line)
            except OSError as exc:
                winerror = getattr(exc, "winerror", None)
                if winerror == 193 or exc.errno == errno.ENOEXEC:
                    raise RuntimeError(
                        f"Faster-Whisper 运行程序无效或已损坏（{self.faster_whisper_program}）。"
                        "请在「设置 → 转录配置 → 管理模型」中重新下载运行程序。"
                    ) from exc
                if winerror == 1455:
                    raise RuntimeError(
                        "Windows 虚拟内存（页面文件）不足（WinError 1455），无法加载 CUDA/模型库。"
                        "请关闭占用内存较大的程序，或在系统高级设置中调大页面文件后重试。"
                    ) from exc
                raise
            finally:
                self.process = None

            if not is_finish:
                if "1455" in error_msg:
                    raise RuntimeError(
                        "Windows 虚拟内存（页面文件）不足（WinError 1455），无法加载 CUDA 动态库。"
                        "请关闭占用内存较大的程序、调大系统页面文件，或改用更小的 Whisper 模型。"
                    )
                if self.device == "cuda" and (
                    "cuda" in error_msg.lower() or not has_cuda_gpu()
                ):
                    raise RuntimeError(
                        "CUDA 设备不可用，请将 Faster-Whisper 设备切换为 auto 或 cpu。"
                        + (f"\n原始错误：{error_msg}" if error_msg else "")
                    )
                logger.error("Faster Whisper Error: %s", error_msg)
                raise RuntimeError(error_msg or "Faster Whisper 转录失败")

            # 判断是否识别成功
            if not output_path.exists():
                logger.debug("Faster Whisper 返回值: %s", returncode)
                raise RuntimeError(f"Faster Whisper 输出文件不存在: {output_path}")

            logger.debug("Faster Whisper ASR completed")

            callback(*ASRStatus.COMPLETED.callback_tuple())

            return output_path.read_text(encoding="utf-8")

    def _get_key(self):
        """获取缓存key"""
        cmd = self._build_command("")
        cmd_hash = hashlib.md5(str(cmd).encode()).hexdigest()
        return f"{self.crc32_hex}-{cmd_hash}"


def has_cuda_gpu() -> bool:
    """检测本机是否存在可用的 NVIDIA CUDA 显卡。"""
    if GPUtil is not None:
        try:
            if GPUtil.getGPUs():
                return True
        except Exception as e:
            logger.debug("GPUtil 检测失败: %s", e)

    nvidia_smi = shutil.which("nvidia-smi")
    if not nvidia_smi:
        return False
    try:
        result = subprocess.run(
            [nvidia_smi, "-L"],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        return result.returncode == 0 and "GPU " in result.stdout
    except Exception as e:
        logger.debug("nvidia-smi 检测失败: %s", e)
        return False


def is_rtx_50_series() -> bool:
    """检测是否为 RTX 50 系显卡"""
    if GPUtil is None:
        logger.debug("GPUtil 未安装，无法检测 GPU 型号")
        return False
    try:
        gpus = GPUtil.getGPUs()
        for gpu in gpus:
            gpu_name = gpu.name.lower()
            # 检测是否包含 50 系列标识，如 RTX 5090, RTX 5080 等
            if re.search(r"rtx\s*50\d{2}", gpu_name):
                logger.debug(f"Detected RTX 50 系显卡: {gpu.name}")
                return True
    except Exception as e:
        logger.debug(f"无法检测 GPU 型号: {e}")
    return False
