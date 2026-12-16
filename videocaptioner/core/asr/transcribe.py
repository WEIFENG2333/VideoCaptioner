from videocaptioner.core.asr import audio_chunker
from videocaptioner.core.asr.aliyun_asr import AliyunASR
from videocaptioner.core.asr.asr_data import ASRData
from videocaptioner.core.asr.bcut import BcutASR
from videocaptioner.core.asr.chunked_asr import ChunkedASR
from videocaptioner.core.asr.faster_whisper import FasterWhisperASR
from videocaptioner.core.asr.jianying import JianYingASR
from videocaptioner.core.asr.sherpa_onnx import SherpaOnnxASR
from videocaptioner.core.asr.tencent_asr import TencentASR
from videocaptioner.core.asr.whisper_api import WhisperAPI
from videocaptioner.core.asr.whisper_cpp import WhisperCppASR
from videocaptioner.core.entities import TranscribeConfig, TranscribeModelEnum
from videocaptioner.core.utils.logger import setup_logger

logger = setup_logger("transcribe")


def transcribe(audio_path: str, config: TranscribeConfig, callback=None) -> ASRData:
    """Transcribe audio file using specified configuration.

    Args:
        audio_path: Path to audio file
        config: Transcription configuration
        callback: Progress callback function(progress: int, message: str)

    Returns:
        ASRData: Transcription result data
    """

    def _default_callback(x, y):
        pass

    if callback is None:
        callback = _default_callback

    if config.transcribe_model is None:
        raise ValueError("Transcription model not set")

    # Create ASR instance based on model type
    asr = _create_asr_instance(audio_path, config)

    # Run transcription
    asr_data = asr.run(callback=callback)

    # Optimize subtitle timing if not using word timestamps
    if not config.need_word_time_stamp:
        asr_data.optimize_timing()

    # 本地扩展：时间轴对轴——把字幕起止吸附到真实语音边界
    # （修复"开头字幕提前出现干等对话"和"讲完字幕拖长尾"）
    if getattr(config, "timeline_align", True):
        try:
            silences = audio_chunker.detect_silences(audio_path)
            snapped = audio_chunker.snap_segments_to_speech(asr_data, silences)
            asr_data = ASRData(snapped)  # snap 返回 list，需包回 ASRData
        except Exception as e:  # noqa: BLE001
            logger.warning("时间轴对轴失败，使用原始时间轴: %s", e)

    return asr_data


def _create_asr_instance(audio_path: str, config: TranscribeConfig) -> ChunkedASR:
    """Create appropriate ASR instance based on configuration.

    Args:
        audio_path: Path to audio file
        config: Transcription configuration

    Returns:
        ChunkedASR: Chunked ASR instance ready to run
    """
    model_type = config.transcribe_model

    if model_type == TranscribeModelEnum.JIANYING:
        return _create_jianying_asr(audio_path, config)

    elif model_type == TranscribeModelEnum.BIJIAN:
        return _create_bijian_asr(audio_path, config)

    elif model_type == TranscribeModelEnum.WHISPER_CPP:
        return _create_whisper_cpp_asr(audio_path, config)

    elif model_type == TranscribeModelEnum.WHISPER_API:
        return _create_whisper_api_asr(audio_path, config)

    elif model_type == TranscribeModelEnum.FASTER_WHISPER:
        return _create_faster_whisper_asr(audio_path, config)

    elif model_type == TranscribeModelEnum.ALIYUN:
        return _create_aliyun_asr(audio_path, config)

    elif model_type == TranscribeModelEnum.TENCENT:
        return _create_tencent_asr(audio_path, config)

    elif model_type == TranscribeModelEnum.SHERPA_ONNX:
        return _create_sherpa_onnx_asr(audio_path, config)

    else:
        raise ValueError(f"Invalid transcription model: {model_type}")


def _create_aliyun_asr(audio_path: str, config: TranscribeConfig) -> ChunkedASR:
    """Create Aliyun DashScope ASR instance (local file temp-upload + async transcription)."""
    asr_kwargs = {
        "use_cache": True,
        "need_word_time_stamp": config.need_word_time_stamp,
        "api_key": config.aliyun_api_key or "",
        "language": config.transcribe_language or "",
    }
    return ChunkedASR(
        asr_class=AliyunASR, audio_path=audio_path, asr_kwargs=asr_kwargs
    )


def _create_tencent_asr(audio_path: str, config: TranscribeConfig) -> ChunkedASR:
    """Create Tencent Cloud ASR instance (flash edition, local direct upload)."""
    asr_kwargs = {
        "use_cache": True,
        "need_word_time_stamp": config.need_word_time_stamp,
        "secret_id": config.tencent_secret_id or "",
        "secret_key": config.tencent_secret_key or "",
        "appid": config.tencent_appid or "",
    }
    return ChunkedASR(
        asr_class=TencentASR, audio_path=audio_path, asr_kwargs=asr_kwargs
    )


def _create_sherpa_onnx_asr(audio_path: str, config: TranscribeConfig) -> ChunkedASR:
    """Create local sherpa-onnx ASR instance (SenseVoice/Paraformer/Qwen3-ASR)."""
    asr_kwargs = {
        "use_cache": True,
        "need_word_time_stamp": config.need_word_time_stamp,
        "model_type": config.sherpa_model_type or "sensevoice",
        "model_dir": config.sherpa_model_dir or "",
        "language": config.transcribe_language or "",
        # 本地扩展：cpu / cuda（NVIDIA），不可用时自动回退 CPU
        "device": getattr(config, "sherpa_device", "cpu"),
    }
    return ChunkedASR(
        asr_class=SherpaOnnxASR,
        audio_path=audio_path,
        asr_kwargs=asr_kwargs,
        chunk_concurrency=1,
        chunk_length=60 * 20,
    )


def _create_jianying_asr(audio_path: str, config: TranscribeConfig) -> ChunkedASR:
    """Create JianYing ASR instance with chunking support."""
    asr_kwargs = {
        "use_cache": True,
        "need_word_time_stamp": config.need_word_time_stamp,
    }
    return ChunkedASR(
        asr_class=JianYingASR, audio_path=audio_path, asr_kwargs=asr_kwargs
    )


def _create_bijian_asr(audio_path: str, config: TranscribeConfig) -> ChunkedASR:
    """Create Bijian ASR instance with chunking support."""
    asr_kwargs = {
        "use_cache": True,
        "need_word_time_stamp": config.need_word_time_stamp,
    }
    return ChunkedASR(asr_class=BcutASR, audio_path=audio_path, asr_kwargs=asr_kwargs)


def _create_whisper_cpp_asr(audio_path: str, config: TranscribeConfig) -> ChunkedASR:
    """Create WhisperCpp ASR instance with chunking support."""
    asr_kwargs = {
        "use_cache": True,
        "need_word_time_stamp": config.need_word_time_stamp,
        "language": config.transcribe_language,
        "whisper_model": config.whisper_model.value if config.whisper_model else None,
        # 本地修改版移植：显卡加速（AMD/NVIDIA/CPU）+ 多语言混合识别
        "device": getattr(config, "whisper_cpp_device", "AMD"),
        "multilingual": getattr(config, "whisper_cpp_multilingual", False),
        "program": getattr(config, "whisper_cpp_program", None),
        "model_dir": getattr(config, "whisper_cpp_model_dir", None),
    }
    return ChunkedASR(
        asr_class=WhisperCppASR,
        audio_path=audio_path,
        asr_kwargs=asr_kwargs,
        chunk_concurrency=1,  # 本地转录使用单线程
        chunk_length=60 * 20,  # 每块20分钟
    )


def _create_whisper_api_asr(audio_path: str, config: TranscribeConfig) -> ChunkedASR:
    """Create Whisper API ASR instance with chunking support."""
    asr_kwargs = {
        "use_cache": True,
        "need_word_time_stamp": config.need_word_time_stamp,
        "language": config.transcribe_language,
        "whisper_model": config.whisper_api_model or "whisper-1",
        "api_key": config.whisper_api_key or "",
        "base_url": config.whisper_api_base or "",
        "prompt": config.whisper_api_prompt or "",
    }
    return ChunkedASR(
        asr_class=WhisperAPI, audio_path=audio_path, asr_kwargs=asr_kwargs
    )


def _create_faster_whisper_asr(audio_path: str, config: TranscribeConfig) -> ChunkedASR:
    """Create FasterWhisper ASR instance with chunking support."""
    asr_kwargs = {
        "use_cache": True,
        "need_word_time_stamp": config.need_word_time_stamp,
        "faster_whisper_program": config.faster_whisper_program or "",
        "language": config.transcribe_language,
        "whisper_model": (
            config.faster_whisper_model.value if config.faster_whisper_model else "base"
        ),
        "model_dir": config.faster_whisper_model_dir or "",
        "device": config.faster_whisper_device,
        "vad_filter": config.faster_whisper_vad_filter,
        "vad_threshold": config.faster_whisper_vad_threshold,
        "vad_method": (
            config.faster_whisper_vad_method.value
            if config.faster_whisper_vad_method
            else ""
        ),
        "ff_mdx_kim2": config.faster_whisper_ff_mdx_kim2,
        "one_word": config.faster_whisper_one_word,
        "prompt": config.faster_whisper_prompt,
    }
    return ChunkedASR(
        asr_class=FasterWhisperASR,
        audio_path=audio_path,
        asr_kwargs=asr_kwargs,
        chunk_concurrency=1,  # 本地转录使用单线程
        chunk_length=60 * 20,  # 每块20分钟
    )


if __name__ == "__main__":
    # 示例用法
    from videocaptioner.core.entities import WhisperModelEnum

    # 创建配置
    config = TranscribeConfig(
        transcribe_model=TranscribeModelEnum.WHISPER_CPP,
        transcribe_language="zh",
        whisper_model=WhisperModelEnum.MEDIUM,
    )

    # 转录音频
    audio_file = "test.wav"

    def progress_callback(progress: int, message: str):
        print(f"Progress: {progress}%, Message: {message}")

    result = transcribe(audio_file, config, callback=progress_callback)
    print(result)
