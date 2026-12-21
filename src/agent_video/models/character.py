from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class CharCard(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str
    age: int | None = None
    gender: str | None = None
    appearance: str = ""
    default_costume: str = ""
    voice_type: str = "default"
    base_images: list[str] = Field(default_factory=list)
    costume_images: dict[str, list[str]] = Field(default_factory=dict)
    personality: str = ""

    @classmethod
    def load(cls, path: Path) -> "CharCard":
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))

    def save(self, path: Path) -> None:
        Path(path).write_text(self.model_dump_json(indent=2), encoding="utf-8")


class VoiceProfile(BaseModel):
    model_config = ConfigDict(extra="allow")

    provider: str = ""
    voice_id: str = ""
    emotion_map: dict[str, str] = Field(default_factory=dict)
    speed: float = 1.0
    volume: float = 0.9


class VoiceProfiles:
    """voice_profiles.json 的读写包装：voice_type -> VoiceProfile。"""

    # 新音色类型在项目 voice_profiles.json 未配置时的同性别近邻回退（避免男声退成 default 女声）
    FALLBACKS: dict[str, tuple[str, ...]] = {
        "male_child": ("male_teen", "male_young"),
        "male_teen": ("male_young",),
        "male_middle": ("male_young",),
        "male_old": ("male_middle", "male_young"),
        "female_child": ("female_teen", "female_young"),
        "female_teen": ("female_young",),
        "female_middle": ("female_young",),
        "female_old": ("female_middle", "female_young"),
    }

    def __init__(self, profiles: dict[str, VoiceProfile] | None = None):
        self.profiles: dict[str, VoiceProfile] = profiles or {}

    @classmethod
    def load(cls, path: Path) -> "VoiceProfiles":
        p = Path(path)
        if not p.exists():
            return cls()
        raw = json.loads(p.read_text(encoding="utf-8") or "{}")
        return cls({k: VoiceProfile.model_validate(v) for k, v in raw.items()})

    def get(self, voice_type: str) -> VoiceProfile:
        if voice_type in self.profiles:
            return self.profiles[voice_type]
        for alt in self.FALLBACKS.get(voice_type, ()):
            if alt in self.profiles:
                return self.profiles[alt]
        if "default" in self.profiles:
            return self.profiles["default"]
        return VoiceProfile(voice_id=voice_type or "default")
