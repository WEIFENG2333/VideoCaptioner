"""断句核心回归测试：英文标点粘连校验、跳段/尾段不丢失、无 LLM 规则降级。"""

from __future__ import annotations

from videocaptioner.core.asr.asr_data import ASRData, ASRDataSeg
from videocaptioner.core.split.split import SubtitleSplitter
from videocaptioner.core.split.split_by_llm import _validate_split_result


def test_validate_split_result_ignores_punctuation_spacing_differences():
    """VC-0042 回归：原文 'man.You too.' 粘连标点拆分后补空格不应误报内容被改。"""
    original = "It's good to see you, man.You too.I heard a we.You following me?"
    split_result = [
        "It's good to see you, man.",
        "You too.",
        "I heard a we.",
        "You following me?",
    ]
    is_valid, err = _validate_split_result(
        original_text=original,
        split_result=split_result,
        max_word_count_cjk=25,
        max_word_count_english=25,
    )
    assert is_valid, f"expected valid split, got: {err}"


def test_merge_segments_preserves_skipped_and_trailing_segments():
    """回归：LLM 返回句子略过中间或尾部词片段时，不应静默丢失字幕内容。"""
    splitter = SubtitleSplitter(thread_num=1, model="", max_word_count_cjk=28, max_word_count_english=20)
    try:
        segs = [
            ASRDataSeg("intro ", 0, 500),
            ASRDataSeg("hello ", 600, 1000),
            ASRDataSeg("world ", 1000, 1500),
            ASRDataSeg("outro ", 2000, 2500),
            ASRDataSeg("ending", 2500, 3000),
        ]
        # LLM 只匹配了中间的 "hello world"，跳过了开头 "intro" 和结尾 "outro ending"
        merged = splitter._merge_segments_based_on_sentences(segs, ["hello world"])
        combined = " ".join(s.text for s in merged).lower()
        assert "intro" in combined
        assert "hello world" in combined
        assert "outro" in combined
        assert "ending" in combined
    finally:
        splitter.stop()


def test_splitter_without_model_uses_rule_based_split():
    """未配置 LLM 时 model='' 直接走规则断句，不调用 LLM。"""
    splitter = SubtitleSplitter(thread_num=1, model="", max_word_count_cjk=20, max_word_count_english=15)
    try:
        data = ASRData(
            [
                ASRDataSeg("你好", 0, 400),
                ASRDataSeg("世界", 400, 800),
                ASRDataSeg("今天", 2500, 2900),
                ASRDataSeg("天气不错", 2900, 3500),
            ]
        )
        out = splitter.split_subtitle(data)
        assert len(out.segments) >= 2
        assert "你好" in out.segments[0].text
        assert "天气不错" in out.segments[-1].text
    finally:
        splitter.stop()
