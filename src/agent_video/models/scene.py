from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, ConfigDict, Field

from .enums import CameraMove, DialogueType, ShotType


class Dialogue(BaseModel):
    model_config = ConfigDict(extra="ignore")

    speaker: str | None = None
    type: DialogueType = DialogueType.dialogue
    emotion: str = "平静"
    text: str = Field(min_length=1)


class CharacterInScene(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    pose: str = ""
    expression: str = ""
    costume: str = ""


class Scene(BaseModel):
    model_config = ConfigDict(extra="ignore")

    episode_id: str = ""
    scene_index: int = Field(ge=1)
    scene_id: str = ""
    duration_sec: float = Field(default=3.0, gt=0, le=60)
    shot_type: ShotType = ShotType.medium_shot
    camera_move: CameraMove = CameraMove.static
    characters: list[CharacterInScene] = Field(default_factory=list)
    scene_description: str = ""
    image_prompt: str = ""
    dialogues: list[Dialogue] = Field(default_factory=list)
    covered_beats: list[str] = Field(default_factory=list)


class SceneList(BaseModel):
    """JSON 输出顶层包装（json_object 模式要求顶层是 object）。"""

    model_config = ConfigDict(extra="ignore")

    scenes: list[Scene] = Field(default_factory=list)


def canonical_json(scene: Scene) -> str:
    return json.dumps(scene.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def scene_hash(scene: Scene) -> str:
    return hashlib.sha256(canonical_json(scene).encode("utf-8")).hexdigest()


def normalize_scenes(scenes: list[Scene], episode_id: str) -> list[Scene]:
    """不信任 LLM 的编号：按数组顺序强制重写 scene_index / scene_id / episode_id。"""
    out: list[Scene] = []
    for i, sc in enumerate(scenes, start=1):
        data = sc.model_dump(mode="json")
        data["episode_id"] = episode_id
        data["scene_index"] = i
        data["scene_id"] = f"{episode_id}_sc{i:03d}"
        out.append(Scene.model_validate(data))
    return out
