import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from videocaptioner.config import APPDATA_PATH, FASTER_WHISPER_PATH
from videocaptioner.core.entities import TranscribeModelEnum
from videocaptioner.core.utils.platform_utils import get_subprocess_kwargs

from .asr_data import ASRDataSeg
from .base import BaseASR


class CrispASR(BaseASR):
    """Run the installed Japanese GGUF models through the local CrispASR CLI."""

    _gpu_lock = Lock()
    _models = {
        TranscribeModelEnum.HAAS_JA: ("haas", "haas-ja-v1.0-q8_0.gguf"),
        TranscribeModelEnum.QWEN3_ASR: ("qwen3", "qwen3-asr-1.7b-q8_0.gguf"),
    }

    def __init__(self, audio_input, model, need_word_time_stamp=False, use_cache=False):
        self.backend, self.weight_name = self._models[model]
        self.need_word_time_stamp = need_word_time_stamp
        super().__init__(audio_input, use_cache)

    def _get_key(self):
        return f"{self.crc32_hex}-{self.weight_name}"

    def _run(self, callback=None, **kwargs):
        model_dir = Path(
            os.environ.get("VIDEOCAPTIONER_JAPANESE_ASR_DIR")
            or APPDATA_PATH / "external-asr"
        ).expanduser()
        engine = model_dir / "crispasr" / "crispasr-windows-x86_64-vulkan" / "crispasr.exe"
        weight = model_dir / self.weight_name
        ffmpeg = FASTER_WHISPER_PATH / "ffmpeg.exe"
        if not ffmpeg.is_file():
            ffmpeg_path = shutil.which("ffmpeg")
            if ffmpeg_path is None:
                raise FileNotFoundError("找不到 FFmpeg，请安装后重试")
            ffmpeg = Path(ffmpeg_path)

        required = [engine, weight]
        extra = []
        if self.backend == "qwen3":
            aligner = model_dir / "qwen3-forced-aligner-0.6b-q4_k.gguf"
            required.append(aligner)
            extra = ["--vad", "--vad-model", "webrtc", "--split-on-punct", "-am", str(aligner)]

        for path in required:
            if not path.is_file():
                raise FileNotFoundError(f"本地转录缺少文件：{path}")

        with TemporaryDirectory(prefix="videocaptioner-crispasr-") as temporary:
            directory = Path(temporary)
            wav = directory / "audio.wav"
            output = directory / "result"
            if callback:
                callback(5, "正在准备日语音频")

            is_path = isinstance(self.audio_input, str)
            source = self.audio_input if is_path else "pipe:0"
            self._run_command(
                [
                    str(ffmpeg), "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-i", source, "-map", "0:a:0", "-ac", "1", "-ar", "16000",
                    "-c:a", "pcm_s16le", str(wav),
                ],
                input_data=None if is_path else self.file_binary,
            )
            if callback:
                callback(15, "正在进行本地日语转录")

            with self._gpu_lock:
                self._run_command(
                    [
                        str(engine), "--backend", self.backend, "-m", str(weight),
                        "-f", str(wav), "-l", "ja", "-ojf", "-of", str(output), *extra,
                    ],
                )
            response = json.loads(
                output.with_suffix(".json").read_text(encoding="utf-8-sig")
            )
            if callback:
                callback(100, "转录完成")
            return response

    @staticmethod
    def _run_command(command, input_data=None):
        result = subprocess.run(
            command, input=input_data, capture_output=True, **get_subprocess_kwargs()
        )
        if result.returncode != 0:
            error = result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(
                f"{Path(command[0]).name} 转录失败 ({result.returncode})\n{error[-2000:]}"
            )

    def _make_segments(self, resp_data):
        segments = []
        for segment in resp_data["transcription"]:
            items = (
                (segment.get("words") or [segment])
                if self.need_word_time_stamp
                else [segment]
            )
            for item in items:
                offsets = item["offsets"]
                segments.append(
                    ASRDataSeg(item["text"].strip(), offsets["from"], offsets["to"])
                )
        return segments
