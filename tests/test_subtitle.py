from __future__ import annotations

from agent_video.media.subtitle import (
    build_episode_cues,
    format_ass_time,
    format_srt_time,
    to_ass,
    to_srt,
    wrap_text,
)


def test_time_formats():
    assert format_srt_time(0) == "00:00:00,000"
    assert format_srt_time(3661.5) == "01:01:01,500"
    assert format_ass_time(3661.5) == "1:01:01.50"
    assert format_ass_time(0.25) == "0:00:00.25"


def test_wrap_text_short_and_long():
    assert wrap_text("你好", 14) == ["你好"]
    text = "这是一个很长很长的句子，需要按标点符号进行自动断行处理。"
    lines = wrap_text(text, 14)
    assert len(lines) >= 2
    assert all(len(line) <= 14 for line in lines)
    assert "".join(lines) == text


def test_build_episode_cues_offsets():
    entries = [
        {
            "scene_id": "ep01_sc001",
            "duration": 2.0,
            "lines": [
                {"start": 0.0, "end": 1.0, "text": "第一句", "type": "dialogue"},
                {"start": 1.2, "end": 1.8, "text": "第二句", "type": "inner"},
            ],
        },
        {
            "scene_id": "ep01_sc002",
            "duration": 3.0,
            "lines": [{"start": 0.5, "end": 2.0, "text": "第三句旁白", "type": "narration"}],
        },
    ]
    cues = build_episode_cues(entries, max_chars_per_line=14)
    assert len(cues) == 3
    assert cues[0].start == 0.0 and cues[0].end == 1.0
    assert cues[1].start == 1.2 and cues[1].end == 1.8
    assert cues[2].start == 2.5 and cues[2].end == 4.0
    assert cues[2].style == "Narration"
    assert cues[0].style == "Default"


def test_to_srt_and_ass(settings):
    cues = build_episode_cues(
        [{"scene_id": "s1", "duration": 2.0, "lines": [{"start": 0.1, "end": 1.5, "text": "台词一", "type": "dialogue"}]}]
    )
    srt = to_srt(cues)
    assert "00:00:00,100 --> 00:00:01,500" in srt
    assert "台词一" in srt
    ass = to_ass(cues, settings.subtitle_config, 180, 320)
    assert "[V4+ Styles]" in ass
    assert "Style: Narration" in ass
    assert "Dialogue: 0,0:00:00.10,0:00:01.50,Default,,0,0,0,,台词一" in ass
    assert "PlayResX: 180" in ass
