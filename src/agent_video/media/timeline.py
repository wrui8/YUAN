from __future__ import annotations

from dataclasses import dataclass


@dataclass
class LineTiming:
    line_index: int
    start: float
    end: float
    text: str = ""
    type: str = "dialogue"

    def to_dict(self) -> dict:
        return {
            "line_index": self.line_index,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "text": self.text,
            "type": self.type,
        }


def build_scene_timeline(
    line_durations: list[float],
    pause: float = 0.3,
    tail_pad: float = 0.3,
    min_shot: float = 2.0,
    texts: list[str] | None = None,
    types: list[str] | None = None,
    fallback_duration: float | None = None,
) -> tuple[list[LineTiming], float]:
    """镜头时间轴：start/end 为镜头内相对时间；总时长 = max(min_shot, Σd + pause*(n-1) + tail_pad)。

    无台词镜头：返回空 timings，总时长 = max(min_shot, fallback_duration or 0)。
    """
    n = len(line_durations)
    if n == 0:
        base = fallback_duration if fallback_duration is not None else 0.0
        return [], max(float(min_shot), float(base))
    timings: list[LineTiming] = []
    t = 0.0
    for i, d in enumerate(line_durations):
        d = max(0.0, float(d))
        timings.append(
            LineTiming(
                line_index=i,
                start=t,
                end=t + d,
                text=(texts[i] if texts and i < len(texts) else ""),
                type=(types[i] if types and i < len(types) else "dialogue"),
            )
        )
        t += d + (pause if i < n - 1 else 0.0)
    total = max(float(min_shot), t + float(tail_pad))
    return timings, total


def pick_duration_bucket(target_sec: float, options: list[int]) -> int:
    """取 >= target 的最小可用档位；超过最大档位时取最大档位。"""
    if not options:
        return max(1, int(round(target_sec)))
    ordered = sorted(int(o) for o in options)
    for o in ordered:
        if o >= target_sec:
            return o
    return ordered[-1]
