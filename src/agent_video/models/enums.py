from __future__ import annotations

from enum import Enum


class ShotType(str, Enum):
    close_up = "close_up"
    medium_shot = "medium_shot"
    wide_shot = "wide_shot"
    over_shoulder = "over_shoulder"


class CameraMove(str, Enum):
    static = "static"
    slow_pan_left = "slow_pan_left"
    slow_pan_right = "slow_pan_right"
    zoom_in = "zoom_in"
    zoom_out = "zoom_out"
    parallax = "parallax"


class DialogueType(str, Enum):
    dialogue = "dialogue"
    narration = "narration"
    inner = "inner"


class Stage(str, Enum):
    TTS = "TTS"
    IMAGE = "IMAGE"
    VIDEO = "VIDEO"
    COMPOSE = "COMPOSE"


STAGES: tuple[str, ...] = ("TTS", "IMAGE", "VIDEO", "COMPOSE")

STAGE_DONE_STATUS = {
    "TTS": "TTS_DONE",
    "IMAGE": "IMAGE_DONE",
    "VIDEO": "VIDEO_DONE",
    "COMPOSE": "DONE",
}
