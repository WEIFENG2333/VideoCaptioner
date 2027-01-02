import pytest

from videocaptioner.core.dubbing.presets import (
    available_dubbing_presets,
    get_dubbing_preset,
    normalize_dubbing_voice,
    validate_dubbing_voice,
)


def test_available_presets_include_main_providers():
    presets = available_dubbing_presets()

    assert "siliconflow-cn-female" in presets
    assert "gemini-en-friendly" in presets
    assert "edge-cn-female" in presets


def test_get_dubbing_preset():
    preset = get_dubbing_preset("siliconflow-cn-female")

    assert preset.provider == "siliconflow"
    assert preset.model == "FunAudioLLM/CosyVoice2-0.5B"
    assert preset.voice.endswith(":anna")


def test_get_dubbing_preset_unknown():
    with pytest.raises(ValueError, match="Unknown dubbing preset"):
        get_dubbing_preset("missing")


def test_normalize_siliconflow_short_voice_alias():
    voice = normalize_dubbing_voice("siliconflow", "FunAudioLLM/CosyVoice2-0.5B", "anna")

    assert voice == "FunAudioLLM/CosyVoice2-0.5B:anna"


def test_validate_gemini_unknown_voice():
    error = validate_dubbing_voice("gemini", "not-a-voice")

    assert error is not None
    assert "Unknown Gemini voice" in error


def test_normalize_edge_short_voice_alias():
    voice = normalize_dubbing_voice("edge", "edge-tts", "xiaoxiao")

    assert voice == "zh-CN-XiaoxiaoNeural"


def test_validate_edge_voice_alias_and_full_id():
    assert validate_dubbing_voice("edge", "xiaoxiao") is None
    assert validate_dubbing_voice("edge", "zh-CN-XiaoxiaoNeural") is None
    assert "Edge TTS voice" in (validate_dubbing_voice("edge", "badvoice") or "")


def test_siliconflow_preset_overrides_stale_edge_alias():
    from videocaptioner.core.dubbing.config_builder import build_dubbing_config

    cfg = build_dubbing_config(
        provider="edge",
        preset="siliconflow-cn-female",
        api_key="sk-test",
        model="edge-tts",
        voice="xiaoxiao",
    )
    assert cfg.provider == "siliconflow"
    assert cfg.model == "FunAudioLLM/CosyVoice2-0.5B"
    assert cfg.voice == "FunAudioLLM/CosyVoice2-0.5B:anna"


def test_validate_siliconflow_rejects_invalid_cosyvoice_alias():
    err = validate_dubbing_voice("siliconflow", "FunAudioLLM/CosyVoice2-0.5B:xiaoxiao")
    assert err is not None
    assert "Unknown SiliconFlow CosyVoice2 voice" in err
    assert validate_dubbing_voice("siliconflow", "speech:custom:uid:abc") is None


def test_siliconflow_post_speech_fails_fast_on_400(monkeypatch):
    from videocaptioner.core.speech.models import SpeechProviderConfig
    from videocaptioner.core.speech.providers import SiliconFlowSpeechSynthesizer

    calls = 0

    class _Resp:
        status_code = 400
        text = '{"code":20047,"message":"Invalid voice."}'
        headers = {"content-type": "application/json"}
        content = b'{"code":20047,"message":"Invalid voice."}'

    def fake_post(*args, **kwargs):
        nonlocal calls
        calls += 1
        return _Resp()

    monkeypatch.setattr("videocaptioner.core.speech.providers.requests.post", fake_post)
    synth = SiliconFlowSpeechSynthesizer(
        SpeechProviderConfig(
            provider="siliconflow",
            api_key="sk-test",
            base_url="https://api.siliconflow.cn/v1",
            model="FunAudioLLM/CosyVoice2-0.5B",
            default_voice="FunAudioLLM/CosyVoice2-0.5B:anna",
        )
    )
    with pytest.raises(ValueError, match="Invalid voice"):
        synth._post_speech({"model": "m", "input": "hi", "voice": "bad"})
    assert calls == 1


def test_explicit_siliconflow_provider_not_overridden_by_default_edge_preset():
    from videocaptioner.core.dubbing.config_builder import build_dubbing_config

    cfg = build_dubbing_config(
        provider="siliconflow",
        preset="edge-cn-female",
        api_key="sk-test",
        model="FunAudioLLM/CosyVoice2-0.5B",
        voice="alex",
    )
    assert cfg.provider == "siliconflow"
    assert cfg.model == "FunAudioLLM/CosyVoice2-0.5B"
    assert cfg.voice == "FunAudioLLM/CosyVoice2-0.5B:alex"
