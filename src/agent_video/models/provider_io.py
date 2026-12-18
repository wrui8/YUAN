from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field


class ImageRequest(BaseModel):
    scene_id: str
    prompt: str  # 已拼接画风前缀的完整 prompt
    reference_images: list[Path] = Field(default_factory=list)
    reference_hints: list[str] = Field(default_factory=list)
    aspect_ratio: str = "9:16"
    resolution: str = "1080x1920"
    output_path: Path


class ImageResult(BaseModel):
    file_path: Path
    cost_est: float = 0.0
    raw_meta: dict = Field(default_factory=dict)


class VideoRequest(BaseModel):
    scene_id: str
    image_path: Path
    camera_move: str = "static"
    motion_prompt: str | None = None
    target_duration_sec: float = 3.0
    duration_bucket_sec: int = 4
    output_path: Path


class VideoResult(BaseModel):
    file_path: Path
    bucket_sec: int = 0
    cost_est: float = 0.0
    raw_meta: dict = Field(default_factory=dict)


class TTSRequest(BaseModel):
    scene_id: str
    line_index: int = 0
    text: str
    voice_id: str = "default"
    emotion: str | None = None
    speed: float = 1.0
    volume: float = 0.9
    output_path: Path


class AudioResult(BaseModel):
    file_path: Path
    duration_sec: float
    cost_est: float = 0.0
    raw_meta: dict = Field(default_factory=dict)
