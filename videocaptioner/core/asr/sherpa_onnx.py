# coding: utf-8
"""sherpa-onnx 本地开源模型识别引擎。

本地扩展：用 sherpa-onnx 在纯 CPU 上跑阿里通义开源的 ASR 模型
（SenseVoice / Paraformer / Qwen3-ASR 的 ONNX 导出），完全离线。
分段计时复用 audio_chunker 的静音检测，不依赖模型自带时间戳。
"""

import array
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Callable, Optional

from videocaptioner.core.utils.logger import setup_logger

from . import audio_chunker as chunker
from .asr_data import ASRDataSeg
from .base import BaseASR

logger = setup_logger("asr")

_CREATE_NO_WINDOW = 0x08000000

# 各模型类型必需的文件组（组内任一命中即通过）
_MODEL_GROUPS = {
    "sensevoice": [("model.int8.onnx", "model.onnx"), ("tokens.txt",)],
    "paraformer": [("model.int8.onnx", "model.onnx"), ("tokens.txt",)],
    "qwen3-asr": [
        ("conv_frontend.onnx",),
        ("encoder.onnx", "encoder-int8.onnx"),
        ("vocab.json",),
    ],
}


def _find(model_dir: Path, *names: str) -> Optional[Path]:
    """在模型目录里递归查找第一个命中的文件名。"""
    for name in names:
        hit = model_dir.rglob(name)
        for path in hit:
            return path
    return None


class SherpaOnnxASR(BaseASR):
    """本地开源模型（SenseVoice/Paraformer/Qwen3-ASR）识别，CPU 推理。"""

    def __init__(
        self,
        audio_input=None,
        use_cache: bool = False,
        need_word_time_stamp: bool = False,
        model_type: str = "sensevoice",
        model_dir: str = "",
        language: str = "",
        device: str = "cpu",
    ):
        self.model_type = model_type
        self.model_dir = Path(model_dir) if model_dir else None
        self.language = language or ""
        self.device = device if device in ("cpu", "cuda") else "cpu"

        if self.model_type not in _MODEL_GROUPS:
            raise RuntimeError(f"未知的本地模型类型: {model_type}")
        if self.model_dir is None or not self.model_dir.is_dir():
            raise RuntimeError(
                "未配置本地开源模型目录。请先在转录页的「本地开源模型」设置里"
                "下载模型（SenseVoice/Paraformer/Qwen3-ASR），或手动指定目录。"
            )
        self._check_model_files()
        super().__init__(
            audio_input=audio_input,
            use_cache=use_cache,
            need_word_time_stamp=need_word_time_stamp,
        )

    def _check_model_files(self) -> None:
        """校验模型目录里必需的文件是否齐全（组内任一命中即通过）。"""
        assert self.model_dir is not None
        missing = [
            "/".join(group)
            for group in _MODEL_GROUPS[self.model_type]
            if _find(self.model_dir, *group) is None
        ]
        # qwen3-asr 的 decoder 可能是 decoder-model.int8.onnx 等变体
        if self.model_type == "qwen3-asr" and not (
            _find(self.model_dir, "decoder.onnx")
            or next(self.model_dir.rglob("decoder*.onnx"), None)
        ):
            missing.append("decoder*.onnx")
        if missing:
            raise RuntimeError(
                f"本地模型目录缺少文件: {', '.join(missing)}。"
                f"请在「本地开源模型」设置里重新下载完整模型包。"
            )

    # ---------------- 引擎构建 ----------------

    def _build_recognizer(self, provider: str = "cpu"):
        """按模型类型构建 sherpa-onnx 离线识别器（provider: cpu/cuda）。"""
        try:
            import sherpa_onnx
        except ImportError as e:  # pragma: no cover
            raise RuntimeError(
                "sherpa-onnx 未安装，无法使用本地开源模型识别。"
            ) from e

        assert self.model_dir is not None
        if self.model_type == "sensevoice":
            model = _find(self.model_dir, "model.int8.onnx", "model.onnx")
            tokens = _find(self.model_dir, "tokens.txt")
            lang = self.language if self.language in ("zh", "en", "ja", "ko", "yue") else ""
            return sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(model),
                tokens=str(tokens),
                num_threads=4,
                language=lang,
                provider=provider,
            )
        if self.model_type == "paraformer":
            model = _find(self.model_dir, "model.int8.onnx", "model.onnx")
            tokens = _find(self.model_dir, "tokens.txt")
            return sherpa_onnx.OfflineRecognizer.from_paraformer(
                paraformer=str(model),
                tokens=str(tokens),
                num_threads=4,
                provider=provider,
            )
        # qwen3-asr：conv_frontend + encoder + decoder(KV cache) + tokenizer
        conv = _find(self.model_dir, "conv_frontend.onnx")
        enc = _find(self.model_dir, "encoder.onnx", "encoder-int8.onnx")
        dec = _find(self.model_dir, "decoder.onnx") or next(
            self.model_dir.rglob("decoder*.onnx"), None
        )
        vocab = _find(self.model_dir, "vocab.json")
        tokenizer_dir = vocab.parent if vocab else self.model_dir
        if not (conv and enc and dec):
            raise RuntimeError("本地 Qwen3-ASR 模型文件不完整，请重新下载模型包。")
        return sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
            conv_frontend=str(conv),
            encoder=str(enc),
            decoder=str(dec),
            tokenizer=str(tokenizer_dir),
            num_threads=4,
            provider=provider,
        )

    # ---------------- 识别流程 ----------------

    def _to_wav_path(self) -> tuple[str, Optional[str]]:
        """保证拿到一个 16k 单声道 wav；返回 (路径, 是否临时文件需清理)。"""
        if isinstance(self.audio_input, str) and self.audio_input.lower().endswith(".wav"):
            with wave.open(self.audio_input, "rb") as handle:
                if handle.getframerate() == 16000 and handle.getnchannels() == 1:
                    return self.audio_input, None
            src = self.audio_input
        else:
            src = None
            if self.file_binary:
                tmp = tempfile.NamedTemporaryFile(suffix=".bin", delete=False)
                tmp.write(self.file_binary)
                tmp.close()
                src = tmp.name
        if src is None:
            raise RuntimeError("没有可用的音频数据")
        out = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        out.close()
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-i",
            src,
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            out.name,
        ]
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"音频转换失败: {(proc.stderr or '').strip()[-300:]}")
        return out.name, out.name

    def _run(
        self, callback: Optional[Callable[[int, str], None]] = None, **kwargs
    ) -> dict:
        """静音分段 + 逐段 sherpa-onnx 识别，返回相对时间轴的 segments。"""
        callback = callback or (lambda x, y: None)
        wav_path, tmp = self._to_wav_path()
        try:
            try:
                recognizer = self._build_recognizer(self.device)
            except Exception as e:
                # 本地扩展：NVIDIA GPU 不可用（如 AMD 机器）时自动回退 CPU
                if self.device != "cpu":
                    logger.warning("GPU 推理不可用，回退 CPU: %s", e)
                    recognizer = self._build_recognizer("cpu")
                else:
                    raise
            with wave.open(wav_path, "rb") as handle:
                frames = handle.readframes(handle.getnframes())

            duration = chunker.audio_duration(wav_path)
            silences = chunker.detect_silences(wav_path)
            chunks = chunker.plan_chunks(duration, silences)
            callback(10, f"本地模型分段完成（{len(chunks)} 段），开始识别...")

            segments: list[dict] = []
            total = max(1, len(chunks))
            for index, (start, end) in enumerate(chunks):
                i0 = int(start * 16000) * 2
                i1 = min(len(frames), int(end * 16000) * 2)
                if i1 <= i0:
                    continue
                samples = array.array("h")
                samples.frombytes(frames[i0:i1])
                stream = recognizer.create_stream()
                stream.accept_waveform(16000, [v / 32768.0 for v in samples])
                recognizer.decode_stream(stream)
                text = stream.result.text.strip()
                if text:
                    segments.append(
                        {
                            "text": text,
                            "start_time": int(start * 1000),
                            "end_time": int(end * 1000),
                        }
                    )
                callback(
                    10 + int(85 * (index + 1) / total),
                    f"本地识别中 {index + 1}/{total}",
                )
            return {"segments": segments}
        finally:
            if tmp:
                try:
                    Path(tmp).unlink(missing_ok=True)
                except OSError:
                    pass

    def _make_segments(self, resp_data: dict) -> list[ASRDataSeg]:
        return [
            ASRDataSeg(
                text=item["text"],
                start_time=item["start_time"],
                end_time=item["end_time"],
            )
            for item in resp_data.get("segments", [])
        ]

    def _get_key(self) -> str:
        return f"{self.crc32_hex}-{self.model_type}-{self.language}"
