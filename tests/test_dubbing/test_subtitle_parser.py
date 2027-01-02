from videocaptioner.core.dubbing.subtitle_parser import split_speaker


def test_split_speaker_bracket_format():
    speaker, text = split_speaker("[Alice] Hello there")

    assert speaker == "Alice"
    assert text == "Hello there"


def test_split_speaker_chinese_bracket_format():
    speaker, text = split_speaker("【小明】你好，今天开始测试。")

    assert speaker == "小明"
    assert text == "你好，今天开始测试。"


def test_split_speaker_colon_format():
    speaker, text = split_speaker("Bob: This is a line.")

    assert speaker == "Bob"
    assert text == "This is a line."


def test_split_speaker_default():
    speaker, text = split_speaker("No explicit speaker")

    assert speaker == "default"
    assert text == "No explicit speaker"


def test_load_dubbing_segments_skips_punctuation_only_cues(tmp_path):
    from videocaptioner.core.dubbing.subtitle_parser import load_dubbing_segments

    srt = tmp_path / "noisy.srt"
    srt.write_text(
        "1\n00:00:00,200 --> 00:00:01,500\n你好世界\n\n"
        "2\n00:00:01,600 --> 00:00:02,000\n...\n\n"
        "3\n00:00:02,100 --> 00:00:02,500\n♪ —— !?\n\n"
        "4\n00:00:02,600 --> 00:00:04,000\n[Alice] Welcome back!\n",
        encoding="utf-8",
    )
    segs = load_dubbing_segments(str(srt))
    assert [(s.speaker, s.text) for s in segs] == [
        ("default", "你好世界"),
        ("Alice", "Welcome back!"),
    ]
