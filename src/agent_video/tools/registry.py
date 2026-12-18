from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Sequence
from uuid import uuid4

from pydantic import ValidationError

from ..config import Settings
from ..db.repo import Repo
from ..models.scene import Dialogue, Scene, SceneList
from ..storage.paths import ProjectPaths


@dataclass
class ToolContext:
    repo: Repo
    settings: Settings
    paths: ProjectPaths | None
    task_id: str
    agent: str
    scene_id: str | None = None
    run_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    side_effect: str = "read"  # read / draft_write / media_write / external_call / human
    allowed_agents: frozenset[str] = frozenset({"*"})
    idempotency: str = "none"  # none / hash_cache
    cost_est: float = 0.0
    args_schema: dict[str, Any] | None = None
    handler: Callable[[dict[str, Any], ToolContext], Awaitable[dict[str, Any]]] | None = None

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.args_schema or {"type": "object", "properties": {}},
            },
        }


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def all(self) -> list[ToolSpec]:
        return list(self._tools.values())

    @staticmethod
    def allowed(spec: ToolSpec, agent: str) -> bool:
        return "*" in spec.allowed_agents or agent in spec.allowed_agents

    def schemas_for(self, agent: str, names: Sequence[str] | None = None) -> list[dict[str, Any]]:
        if names is not None:
            tools = [self._tools[n] for n in names if n in self._tools and self.allowed(self._tools[n], agent)]
        else:
            tools = [t for t in self._tools.values() if self.allowed(t, agent)]
        return [t.openai_schema() for t in tools]


# --------------------------------------------------------------------- builtin handlers
async def _character_read(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    name = args.get("name")
    cards: list[dict[str, Any]] = []
    if ctx.paths is not None:
        for p in ctx.paths.list_character_cards():
            try:
                card = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not name or card.get("name") == name:
                cards.append(card)
    return {"cards": cards}


async def _lore_search(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    query = str(args.get("query") or "")
    limit = int(args.get("limit") or 5)
    facts = ctx.repo.search_canon(ctx.settings.project_name, query, limit=limit)
    return {"facts": facts}


async def _scene_read(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    scene_id = args.get("scene_id") or ctx.scene_id
    if scene_id:
        row = ctx.repo.get_scene(str(scene_id))
        return {"scene": json.loads(row["shot_json"]) if row else None}
    scenes = [json.loads(r["shot_json"]) for r in ctx.repo.list_scenes(ctx.task_id)]
    return {"scenes": scenes}


async def _outline_read(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    return {"summary": ctx.repo.get_episode_summary(ctx.task_id) or ""}


async def _schema_validate(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    kind = str(args.get("kind") or "scene")
    data = args.get("data")
    model_map = {"scene": Scene, "scene_list": SceneList, "dialogue": Dialogue}
    model = model_map.get(kind)
    if model is None:
        return {"valid": False, "errors": [f"unknown kind: {kind}"]}
    try:
        model.model_validate(data)
        return {"valid": True, "errors": []}
    except ValidationError as exc:
        return {"valid": False, "errors": [str(e)[:300] for e in exc.errors()[:10]]}


def _proposal_handler(kind: str) -> Callable[[dict[str, Any], ToolContext], Awaitable[dict[str, Any]]]:
    async def handler(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        scene_id = args.get("scene_id") or ctx.scene_id
        if scene_id is not None:
            scene_id = str(scene_id)
        pid = ctx.repo.create_proposal(ctx.run_id, ctx.task_id, kind, args, scene_id=scene_id)
        return {"proposal_id": pid, "status": "PENDING", "kind": kind}

    return handler


async def _ask_human(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    approval_id = "ap_" + uuid4().hex[:12]
    ctx.repo.create_approval(
        approval_id,
        ctx.task_id,
        "AGENT_ESCALATION",
        scene_id=ctx.scene_id,
        run_id=ctx.run_id,
        reason=str(args.get("question") or "Agent 请求人工决策"),
        options=list(args.get("options") or []),
    )
    return {"approval_id": approval_id, "status": "PENDING"}


def build_default_registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            "character.read",
            "读取角色卡（可按 name 过滤）",
            args_schema={"type": "object", "properties": {"name": {"type": "string"}}},
            handler=_character_read,
        )
    )
    reg.register(
        ToolSpec(
            "lore.search",
            "在 Canon 事实库中检索剧情事实",
            args_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
                "required": ["query"],
            },
            handler=_lore_search,
        )
    )
    reg.register(
        ToolSpec(
            "scene.read",
            "读取当前镜头或整集分镜 JSON",
            args_schema={"type": "object", "properties": {"scene_id": {"type": "string"}}},
            handler=_scene_read,
        )
    )
    reg.register(
        ToolSpec(
            "outline.read",
            "读取本集大纲/摘要",
            args_schema={"type": "object", "properties": {}},
            handler=_outline_read,
        )
    )
    reg.register(
        ToolSpec(
            "schema.validate",
            "校验 JSON 是否符合分镜 schema（kind: scene / scene_list / dialogue）",
            args_schema={
                "type": "object",
                "properties": {"kind": {"type": "string"}, "data": {"type": "object"}},
                "required": ["kind", "data"],
            },
            handler=_schema_validate,
        )
    )
    reg.register(
        ToolSpec(
            "ask_human",
            "向人工提问/请求决策（创建审批项）",
            side_effect="human",
            args_schema={
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["question"],
            },
            handler=_ask_human,
        )
    )
    for tool_name, kind, allowed, desc in (
        ("propose_bible", "bible", {"ShowrunnerAgent"}, "提交设定/大纲草案提案"),
        ("propose_fact", "fact", {"WriterAgent", "CriticAgent"}, "提交新增剧情事实提案"),
        ("propose_scene_edit", "scene_edit", {"StoryboardAgent"}, "提交分镜修改提案"),
        ("propose_image_plan", "image_plan", {"ArtDirectorAgent"}, "提交生图方案提案"),
        ("propose_audio_plan", "audio_plan", {"AudioDirectorAgent"}, "提交配音方案提案"),
        ("propose_video_plan", "video_plan", {"VideoDirectorAgent"}, "提交动态镜头方案提案"),
        ("propose_compose_plan", "compose_plan", {"ComposeAgent"}, "提交合成方案提案"),
    ):
        reg.register(
            ToolSpec(
                tool_name,
                desc,
                side_effect="draft_write",
                allowed_agents=frozenset(allowed),
                args_schema={"type": "object", "properties": {"scene_id": {"type": "string"}}},
                handler=_proposal_handler(kind),
            )
        )
    return reg
