from __future__ import annotations

import pytest

from agent_video.media.timeline import build_scene_timeline, pick_duration_bucket


def test_empty_dialogues_uses_fallback_and_min_shot():
    timings, total = build_scene_timeline([], fallback_duration=3.5, min_shot=2.0)
    assert timings == []
    assert total == pytest.approx(3.5)

    timings, total = build_scene_timeline([], fallback_duration=0.5, min_shot=2.0)
    assert timings == []
    assert total == pytest.approx(2.0)


def test_single_line_total():
    timings, total = build_scene_timeline([1.5], pause=0.3, tail_pad=0.3, min_shot=1.0)
    assert len(timings) == 1
    assert timings[0].start == 0.0
    assert timings[0].end == pytest.approx(1.5)
    assert total == pytest.approx(max(1.0, 1.5 + 0.3))


def test_multi_line_with_pauses_and_texts():
    timings, total = build_scene_timeline(
        [1.0, 2.0, 0.5],
        pause=0.25,
        tail_pad=0.3,
        min_shot=2.0,
        texts=["a", "b", "c"],
        types=["dialogue", "narration", "inner"],
    )
    assert [t.start for t in timings] == pytest.approx([0.0, 1.25, 3.5])
    assert [t.end for t in timings] == pytest.approx([1.0, 3.25, 4.0])
    assert [t.text for t in timings] == ["a", "b", "c"]
    assert [t.type for t in timings] == ["dialogue", "narration", "inner"]
    assert total == pytest.approx(4.0 + 0.3)


def test_pick_duration_bucket():
    opts = [4, 6, 10]
    assert pick_duration_bucket(2.0, opts) == 4
    assert pick_duration_bucket(4.0, opts) == 4
    assert pick_duration_bucket(5.0, opts) == 6
    assert pick_duration_bucket(10.0, opts) == 10
    assert pick_duration_bucket(12.0, opts) == 10  # 超过最大档位取最大
    assert pick_duration_bucket(3.0, []) == 3
