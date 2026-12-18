from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from ..llm import prompts
from ..models.scene import SceneList
from .schemas import ChapterDraft, PlanOutput, ReviewReport


@dataclass(frozen=True)
class AgentSpec:
    name: str
    system_prompt: str
    tools: tuple[str, ...]
    output_model: type[BaseModel]
    stage: str = "TEXT"
    prompt_name: str = ""

    @property
    def prompt_key(self) -> str:
        return self.prompt_name or self.name


AGENT_SPECS: dict[str, AgentSpec] = {
    "ShowrunnerAgent": AgentSpec(
        name="ShowrunnerAgent",
        system_prompt=prompts.SHOWRUNNER_SYSTEM_PROMPT,
        tools=("character.read", "outline.read", "lore.search", "propose_bible", "ask_human"),
        output_model=PlanOutput,
        stage="TEXT",
    ),
    "WriterAgent": AgentSpec(
        name="WriterAgent",
        system_prompt=prompts.WRITER_SYSTEM_PROMPT,
        tools=("character.read", "lore.search", "scene.read", "propose_fact"),
        output_model=ChapterDraft,
        stage="TEXT",
    ),
    "StoryboardAgent": AgentSpec(
        name="StoryboardAgent",
        system_prompt=prompts.STORYBOARD_SYSTEM_PROMPT,
        tools=("character.read", "lore.search", "schema.validate", "propose_scene_edit"),
        output_model=SceneList,
        stage="TEXT",
    ),
    "CriticAgent": AgentSpec(
        name="CriticAgent",
        system_prompt=prompts.CRITIC_SYSTEM_PROMPT,
        tools=("character.read", "lore.search", "scene.read", "outline.read"),
        output_model=ReviewReport,
        stage="TEXT",
    ),
    "ArtDirectorAgent": AgentSpec(
        name="ArtDirectorAgent",
        system_prompt=prompts.ART_DIRECTOR_SYSTEM_PROMPT,
        tools=("character.read", "image.generate", "image.inspect", "propose_image_plan"),
        output_model=PlanOutput,
        stage="IMAGE",
    ),
    "AudioDirectorAgent": AgentSpec(
        name="AudioDirectorAgent",
        system_prompt=prompts.AUDIO_DIRECTOR_SYSTEM_PROMPT,
        tools=("character.read", "tts.synthesize", "audio.probe", "sfx.search", "propose_audio_plan"),
        output_model=PlanOutput,
        stage="TTS",
    ),
    "VideoDirectorAgent": AgentSpec(
        name="VideoDirectorAgent",
        system_prompt=prompts.VIDEO_DIRECTOR_SYSTEM_PROMPT,
        tools=("scene.read", "video.generate", "video.probe", "kenburns.render", "propose_video_plan"),
        output_model=PlanOutput,
        stage="VIDEO",
    ),
    "ComposeAgent": AgentSpec(
        name="ComposeAgent",
        system_prompt=prompts.COMPOSE_AGENT_SYSTEM_PROMPT,
        tools=("scene.read", "compose.run", "subtitle.render", "media.probe", "propose_compose_plan"),
        output_model=PlanOutput,
        stage="COMPOSE",
    ),
}


def get_spec(name: str) -> AgentSpec:
    if name not in AGENT_SPECS:
        raise KeyError(f"unknown agent: {name}")
    return AGENT_SPECS[name]


def spec_summary() -> list[dict[str, Any]]:
    return [
        {"name": s.name, "stage": s.stage, "tools": list(s.tools), "output": s.output_model.__name__}
        for s in AGENT_SPECS.values()
    ]
