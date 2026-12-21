from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from agent_video.config import Settings, default_config_dict
from agent_video.llm.client import LLMResponse, ToolCall, Usage

# 本机工具路径（测试环境无系统级 ffmpeg/uv，用临时目录里的二进制）
_FFMPEG_DIR = Path(r"C:\temp\agent-video-tools\node_modules\@ffmpeg-installer\win32-x64")
_FFPROBE_DIR = Path(r"C:\temp\agent-video-tools\node_modules\@ffprobe-installer\win32-x64")
if _FFMPEG_DIR.exists():
    os.environ.setdefault("AV_FFMPEG_BIN", str(_FFMPEG_DIR / "ffmpeg.exe"))
if _FFPROBE_DIR.exists():
    os.environ.setdefault("AV_FFPROBE_BIN", str(_FFPROBE_DIR / "ffprobe.exe"))


def _font_file() -> str:
    for candidate in (
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/arial.ttf",
    ):
        if Path(candidate).exists():
            return candidate
    return "C:/Windows/Fonts/arial.ttf"


def make_settings(**overrides: Any) -> Settings:
    data = default_config_dict("testproj")
    data["resolution"] = "180x320"
    data["aspect_ratio"] = "9:16"
    data["min_shot_sec"] = 1.0
    data["subtitle_config"]["font_file"] = _font_file()
    data["subtitle_config"]["font_size"] = 16
    data["max_retry"] = 3
    data["scheduler"] = {"enabled": False}
    data["tts_config"]["pause_between_lines_sec"] = 0.2
    data["tts_config"]["tail_pad_sec"] = 0.2
    for k, v in overrides.items():
        if isinstance(v, dict) and isinstance(data.get(k), dict):
            data[k].update(v)
        else:
            data[k] = v
    return Settings.model_validate(data)


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def tmp_project(tmp_path: Path, settings: Settings) -> Path:
    (tmp_path / "config.json").write_text(settings.model_dump_json(indent=2), encoding="utf-8")
    return tmp_path


class ScriptedLLM:
    """脚本化假 LLM：按顺序返回预设 LLMResponse / 可调用对象。"""

    def __init__(self, responses: list[Any] | None = None):
        self.responses = list(responses or [])
        self.calls: list[dict[str, Any]] = []

    async def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> LLMResponse:
        self.calls.append({"messages": messages, "kwargs": kwargs})
        if not self.responses:
            return LLMResponse(
                content=json.dumps({"verdict": "pass", "issues": []}),
                usage=Usage(prompt_tokens=10, completion_tokens=5),
                cost_est=0.001,
            )
        item = self.responses.pop(0)
        if callable(item):
            item = item(messages, kwargs)
        if isinstance(item, str):
            return LLMResponse(content=item, usage=Usage(prompt_tokens=10, completion_tokens=5), cost_est=0.001)
        if isinstance(item, dict):
            return LLMResponse(content=json.dumps(item, ensure_ascii=False), usage=Usage(prompt_tokens=10, completion_tokens=5), cost_est=0.001)
        return item


def tool_call_response(name: str, arguments: dict[str, Any] | str, call_id: str = "call_1") -> LLMResponse:
    args = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    return LLMResponse(
        content="",
        tool_calls=[ToolCall(id=call_id, name=name, arguments=args)],
        usage=Usage(prompt_tokens=10, completion_tokens=5),
        cost_est=0.001,
    )


def scene_json(
    index: int = 1,
    ep: str = "ep01",
    dialogues: list[dict[str, Any]] | None = None,
    camera_move: str = "slow_pan_right",
) -> dict[str, Any]:
    return {
        "episode_id": ep,
        "scene_index": index,
        "scene_id": f"{ep}_sc{index:03d}",
        "duration_sec": 3,
        "shot_type": "medium_shot",
        "camera_move": camera_move,
        "characters": [{"name": "男主", "pose": "站立", "expression": "平静", "costume": "黑色风衣"}],
        "scene_description": "雨夜街道",
        "image_prompt": "young man in black trench coat on a rainy street at night, neon reflections",
        "dialogues": dialogues
        if dialogues is not None
        else [{"speaker": "男主", "type": "dialogue", "emotion": "平静", "text": "怎么会在这里遇到她？"}],
    }


def storyboard_response(ep: str = "ep01", n: int = 2) -> dict[str, Any]:
    scenes = []
    for i in range(1, n + 1):
        dlg = [{"speaker": "男主", "type": "dialogue", "emotion": "平静", "text": f"第{i}句台词，测试一下。"}]
        if i == 2:
            dlg.append({"speaker": None, "type": "narration", "emotion": "平静", "text": "旁白：雨还在下。"})
        scenes.append(scene_json(i, ep, dlg, camera_move="zoom_in" if i == 2 else "slow_pan_right"))
    return {"scenes": scenes}
