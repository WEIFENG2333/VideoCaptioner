"""Pre-flight validation for CLI commands.

Each validator checks that required config/dependencies are available
BEFORE starting the actual task, so users get clear error messages upfront.
"""

import shutil
from pathlib import Path

from videocaptioner.cli import output
from videocaptioner.core.application.app_config import SENSEVOICE_DEVICES
from videocaptioner.core.application.config_store import get
from videocaptioner.core.entities import LANGUAGES, TranscribeModelEnum, transcribe_languages_for
from videocaptioner.core.utils.platform_utils import missing_sensevoice_dependencies

# Shared file format constants
AUDIO_EXTENSIONS = frozenset({"flac", "m4a", "mp3", "wav", "ogg", "opus", "aac", "wma"})
VIDEO_EXTENSIONS = frozenset({"mp4", "mkv", "avi", "mov", "webm", "flv", "wmv", "ts", "m4v", "mpg", "mpeg"})
SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".vtt"})
OUTPUT_EXTENSIONS = frozenset({".srt", ".ass", ".txt", ".json"})


def resolve_layout(cli_name: str):
    """Convert CLI layout name to SubtitleLayoutEnum."""
    from videocaptioner.core.entities import SubtitleLayoutEnum
    mapping = {
        "target-above": SubtitleLayoutEnum.TRANSLATE_ON_TOP,
        "source-above": SubtitleLayoutEnum.ORIGINAL_ON_TOP,
        "target-only": SubtitleLayoutEnum.ONLY_TRANSLATE,
        "source-only": SubtitleLayoutEnum.ONLY_ORIGINAL,
    }
    return mapping.get(cli_name, SubtitleLayoutEnum.TRANSLATE_ON_TOP)


def validate_media_input(path: Path) -> int | None:
    """Validate input is a supported audio/video file. Returns exit code on failure, None on success."""
    from videocaptioner.cli import exit_codes as EXIT
    if not path.is_file():
        output.error(f"Input is not a file: {path}")
        return EXIT.FILE_NOT_FOUND
    ext = path.suffix.lstrip(".").lower()
    if not ext or (ext not in AUDIO_EXTENSIONS and ext not in VIDEO_EXTENSIONS):
        output.error(f"Unsupported file format: {path.suffix or '(no extension)'}")
        output.hint("Supported audio: " + ", ".join(sorted(AUDIO_EXTENSIONS)))
        output.hint("Supported video: " + ", ".join(sorted(VIDEO_EXTENSIONS)))
        return EXIT.FILE_NOT_FOUND
    return None


def validate_subtitle_input(path: Path) -> int | None:
    """Validate input is a supported subtitle file. Returns exit code on failure, None on success."""
    from videocaptioner.cli import exit_codes as EXIT
    if path.suffix.lower() not in SUBTITLE_EXTENSIONS:
        output.error(f"Unsupported subtitle format: {path.suffix}")
        output.hint(f"Supported formats: {', '.join(sorted(SUBTITLE_EXTENSIONS))}")
        return EXIT.FILE_NOT_FOUND
    return None


def validate_video_input(path: Path) -> int | None:
    """Validate input is a video file (not audio or other). Returns exit code on failure."""
    from videocaptioner.cli import exit_codes as EXIT
    ext = path.suffix.lower()
    if ext.lstrip(".") in AUDIO_EXTENSIONS:
        output.error(f"Input is an audio file ({ext}), not a video. Cannot burn subtitles into audio.")
        output.hint("Use a video file (mp4, mkv, etc.) as input.")
        return EXIT.USAGE_ERROR
    if ext and ext.lstrip(".") not in VIDEO_EXTENSIONS:
        output.error(f"Unsupported video format: {ext}")
        output.hint(f"Supported: {', '.join(sorted(VIDEO_EXTENSIONS))}")
        return EXIT.USAGE_ERROR
    return None


def validate_output_format(path: Path) -> int | None:
    """Validate output file extension is supported. Returns exit code on failure."""
    from videocaptioner.cli import exit_codes as EXIT
    ext = Path(path).suffix.lower()
    if ext and ext not in OUTPUT_EXTENSIONS:
        output.error(f"Unsupported output format: {ext}")
        output.hint(f"Supported: {', '.join(sorted(OUTPUT_EXTENSIONS))}")
        return EXIT.USAGE_ERROR
    return None


def validate_llm(config: dict) -> bool:
    """Validate LLM configuration (required for optimize, LLM translate, split)."""
    api_key = get(config, "llm.api_key")
    model = get(config, "llm.model")

    if not api_key:
        output.config_missing_error(
            "LLM API key",
            "llm.api_key",
            "OPENAI_API_KEY",
            "--api-key",
        )
        return False
    if not model:
        output.config_missing_error(
            "LLM model",
            "llm.model",
            "OPENAI_MODEL",
            "--model",
        )
        return False
    return True


def validate_whisper_api(config: dict) -> bool:
    """Validate Whisper API configuration."""
    api_key = get(config, "whisper_api.api_key")
    if not api_key:
        output.config_missing_error(
            "Whisper API key",
            "whisper_api.api_key",
            "VIDEOCAPTIONER_WHISPER_API_KEY",
            "--whisper-api-key",
        )
        return False
    return True


def validate_ffmpeg() -> bool:
    """Check that FFmpeg is available on PATH."""
    if not shutil.which("ffmpeg"):
        output.error("FFmpeg not found on PATH")
        output.hint("Install FFmpeg: https://ffmpeg.org/download.html")
        return False
    return True


def validate_faster_whisper() -> bool:
    """Check that FasterWhisper executable is available."""
    from videocaptioner.core.download import detect_program, program_install_plan

    if not detect_program("faster-whisper").installed:
        output.error("FasterWhisper not found")
        output.hint(program_install_plan("faster-whisper").summary)
        output.hint("See: https://github.com/Purfview/whisper-standalone-win")
        return False
    return True


def validate_whisper_cpp() -> bool:
    """Check that WhisperCpp executable is available."""
    from videocaptioner.core.download import detect_program, program_install_plan

    if not detect_program("whisper-cpp").installed:
        plan = program_install_plan("whisper-cpp")
        output.error("WhisperCpp not found")
        output.hint(plan.command or plan.summary)
        output.hint("Then download a model with 'videocaptioner models download whisper-cpp tiny'.")
        return False
    return True


def sensevoice_problem(config: dict) -> tuple[str, str, str] | None:
    """Return the first local setup problem and its fix for preflight and doctor."""
    missing = missing_sensevoice_dependencies()
    if missing:
        return (
            "sensevoice.dependencies",
            f"SenseVoice dependencies are not installed: {', '.join(missing)}",
            "Install SenseVoice support: pip install 'videocaptioner[sensevoice]'",
        )

    device = get(config, "transcribe.sensevoice.device", "auto")
    if device not in SENSEVOICE_DEVICES:
        return (
            "sensevoice.device",
            f"Unsupported SenseVoice device: {device}",
            f"Choose --sensevoice-device from {', '.join(SENSEVOICE_DEVICES)}",
        )

    languages = [
        LANGUAGES[lang.value] or "auto"
        for lang in transcribe_languages_for(TranscribeModelEnum.SENSEVOICE)
    ]
    language = get(config, "transcribe.language", "auto") or "auto"
    if language not in languages:
        return (
            "sensevoice.language",
            f"Unsupported SenseVoice language: {language}",
            f"Choose --language from {', '.join(languages)}",
        )
    return None


def validate_sensevoice(config: dict | None = None) -> bool:
    problem = sensevoice_problem(config or {})
    if problem:
        _, message, fix = problem
        output.error(message)
        output.hint(fix)
        return False
    return True


def validate_transcribe(config: dict) -> bool:
    """Validate config for transcribe command."""
    asr = get(config, "transcribe.asr", "faster-whisper")

    if asr == "sensevoice":
        return validate_sensevoice(config)
    if asr == "whisper-api":
        return validate_whisper_api(config)
    if asr == "fun-asr":
        api_key = get(config, "fun_asr.api_key", "")
        if not api_key:
            output.error("Bailian Fun-ASR API key is required for --asr fun-asr")
            output.hint("Use --fun-asr-api-key, set DASHSCOPE_API_KEY, or run:")
            output.hint("  videocaptioner config set fun_asr.api_key <key>")
            return False
        return True
    if asr == "faster-whisper":
        return validate_faster_whisper()
    if asr == "whisper-cpp":
        return validate_whisper_cpp()
    # bijian/jianying: no config needed (public endpoints)
    return True


def validate_subtitle(config: dict) -> bool:
    """Validate config for subtitle command."""
    needs_llm = False

    optimize = get(config, "subtitle.optimize", True)
    translate = get(config, "subtitle.translate", False)
    translator = get(config, "translate.service", "bing")

    if optimize:
        needs_llm = True
    if translate and translator == "llm":
        needs_llm = True

    if needs_llm:
        return validate_llm(config)
    return True


def validate_synthesize(config: dict) -> bool:
    """Validate config for synthesize command."""
    return validate_ffmpeg()


def validate_dubbing(config: dict, *, needs_video: bool = False, rewrite: bool = False) -> bool:
    """Validate config for dub command."""
    provider = get(config, "dubbing.provider", "")
    model = get(config, "dubbing.model", "")
    preset_name = get(config, "dubbing.preset", "")
    if preset_name:
        try:
            from videocaptioner.core.dubbing.presets import get_dubbing_preset
            preset = get_dubbing_preset(preset_name)
        except ValueError as exc:
            output.error(str(exc))
            return False
        provider = preset.provider
        model = preset.model
    api_key = get(config, "dubbing.api_key", "")
    workers = get(config, "dubbing.tts_workers", 5)
    timing = get(config, "dubbing.timing", "balanced")
    audio_mode = get(config, "dubbing.audio_mode", "replace")

    if provider not in {"siliconflow", "gemini", "edge"}:
        output.error(f"Unsupported dubbing provider: {provider}")
        output.hint("Supported providers: siliconflow, gemini, edge")
        return False
    if provider != "edge" and not api_key:
        output.config_missing_error(
            "TTS API key",
            "dubbing.api_key",
            "VIDEOCAPTIONER_TTS_API_KEY",
            "--tts-api-key",
        )
        return False
    if provider != "edge" and not model:
        output.config_missing_error(
            "TTS model",
            "dubbing.model",
            "VIDEOCAPTIONER_TTS_MODEL",
            "--tts-model",
        )
        return False
    if int(workers) < 1:
        output.error("dubbing.tts_workers must be at least 1")
        return False
    if timing not in {"balanced", "strict", "natural", "none"}:
        output.error(f"Unsupported dubbing timing: {timing}")
        output.hint("Supported timing values: balanced, strict, natural, none")
        return False
    if audio_mode not in {"replace", "mix", "duck"}:
        output.error(f"Unsupported dubbing audio mode: {audio_mode}")
        output.hint("Supported audio modes: replace, mix, duck")
        return False
    if (needs_video or get(config, "dubbing.fit_mode", "tempo") == "tempo") and not validate_ffmpeg():
        return False
    if rewrite and not validate_llm(config):
        return False
    return True


def validate_process(config: dict, no_synthesize: bool = False) -> bool:
    """Validate config for full process command."""
    if not validate_transcribe(config):
        return False
    if not validate_subtitle(config):
        return False
    if not no_synthesize and not validate_ffmpeg():
        return False
    return True
