from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..config import SubtitleConfig


@dataclass
class Cue:
    start: float
    end: float
    text: str
    style: str = "Default"  # Default / Narration
    scene_id: str = ""


def format_srt_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    ms_total = int(round(seconds * 1000))
    h, rem = divmod(ms_total, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def format_ass_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    cs_total = int(round(seconds * 100))
    h, rem = divmod(cs_total, 3600 * 100)
    m, rem = divmod(rem, 60 * 100)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def wrap_text(text: str, max_chars: int = 14) -> list[str]:
    """按标点优先断行，每行不超过 max_chars 个字符。"""
    text = (text or "").strip()
    if not text:
        return []
    max_chars = max(1, int(max_chars))
    if len(text) <= max_chars:
        return [text]
    parts = re.findall(r"[^，。！？、；：,.!?;:]+[，。！？、；：,.!?;:]*", text) or [text]
    lines: list[str] = []
    cur = ""
    for p in parts:
        while len(p) > max_chars:
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(p[:max_chars])
            p = p[max_chars:]
        if len(cur) + len(p) <= max_chars:
            cur += p
        else:
            if cur:
                lines.append(cur)
            cur = p
    if cur:
        lines.append(cur)
    return [line.strip() for line in lines if line.strip()]


def _escape_ass_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "｛").replace("}", "｝").replace("\n", "\\N")


def build_episode_cues(scene_entries: list[dict], max_chars_per_line: int = 14) -> list[Cue]:
    """scene_entries: [{"scene_id": str, "duration": float, "lines": [{"start","end","text","type"}]}]"""
    cues: list[Cue] = []
    offset = 0.0
    for entry in scene_entries:
        dur = float(entry.get("duration") or 0.0)
        for lt in entry.get("lines") or []:
            text = str(lt.get("text") or "").strip()
            if not text:
                continue
            start = offset + float(lt.get("start") or 0.0)
            end = offset + float(lt.get("end") or 0.0)
            if end <= start:
                continue
            style = "Narration" if lt.get("type") == "narration" else "Default"
            lines = wrap_text(text, max_chars_per_line)
            if len(lines) <= 1:
                cues.append(Cue(start, end, text, style, str(entry.get("scene_id") or "")))
            else:
                # 长句拆分：按字数比例切分时间（仅在超过一行时）
                total_chars = sum(len(x) for x in lines)
                t = start
                span = end - start
                for ln in lines:
                    seg = span * (len(ln) / total_chars)
                    cues.append(Cue(t, t + seg, ln, style, str(entry.get("scene_id") or "")))
                    t += seg
        offset += dur
    return cues


def to_srt(cues: list[Cue]) -> str:
    blocks: list[str] = []
    for i, c in enumerate(cues, start=1):
        blocks.append(
            f"{i}\n{format_srt_time(c.start)} --> {format_srt_time(c.end)}\n{c.text}\n"
        )
    return "\n".join(blocks)


def _ass_style_color(name: str) -> str:
    # ASS 颜色为 &HAABBGGRR
    mapping = {
        "white": "&H00FFFFFF",
        "black": "&H00000000",
        "yellow": "&H0000FFFF",
        "red": "&H000000FF",
    }
    return mapping.get((name or "black").lower(), "&H00000000")


def render_ass_header(cfg: SubtitleConfig, play_res_x: int, play_res_y: int) -> str:
    font_name = Path(cfg.font_file).stem or "Arial"
    outline = _ass_style_color(cfg.outline_color)
    margin_v = int(play_res_y * 0.08) if cfg.position == "bottom" else int(play_res_y * 0.08)
    alignment_default = 2  # bottom center
    alignment_narration = 8  # top center
    if cfg.position == "top":
        alignment_default = 8
    return (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        f"PlayResX: {play_res_x}\n"
        f"PlayResY: {play_res_y}\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{font_name},{cfg.font_size},&H00FFFFFF,&H00FFFFFF,{outline},&H80000000,"
        f"0,0,0,0,100,100,0,0,1,3,0,{alignment_default},40,40,{margin_v},1\n"
        f"Style: Narration,{font_name},{cfg.font_size},&H00E0E0E0,&H00E0E0E0,{outline},&H80000000,"
        f"0,0,0,0,100,100,0,0,1,3,0,{alignment_narration},40,40,{margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )


def to_ass(cues: list[Cue], cfg: SubtitleConfig, play_res_x: int, play_res_y: int) -> str:
    out = [render_ass_header(cfg, play_res_x, play_res_y)]
    for c in cues:
        style = c.style if c.style in ("Default", "Narration") else "Default"
        text = _escape_ass_text(c.text)
        out.append(
            f"Dialogue: 0,{format_ass_time(c.start)},{format_ass_time(c.end)},{style},,0,0,0,,{text}\n"
        )
    return "".join(out)
