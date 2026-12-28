from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from ..errors import ContentValidationError
from ..models.enums import DialogueType
from ..models.scene import CharacterInScene, Scene, normalize_scenes
from .client import LLMClient
from .prompts import (
    CHAPTER_CRITIC_SYSTEM_PROMPT,
    CRITIC_SYSTEM_PROMPT,
    MEMORY_EXTRACT_SYSTEM_PROMPT,
    POLISH_SYSTEM_PROMPT,
    STORYBOARD_SYSTEM_PROMPT,
    WRITER_SYSTEM_PROMPT,
)

logger = logging.getLogger("agent_video.llm.text_engine")

# ------------------------------------------------------------------
# 设定锁（确定性校验）：从上下文解析角色卡/大纲要点，对生成结果做代码侧校验
# ------------------------------------------------------------------

# bible_to_text: "- 林深（主角）：外貌=...；性格=...；说话风格/口癖=...；常服=...；背景=..."
_BIBLE_CHAR_RE = re.compile(r"^- (?P<name>[^（(]+?)\s*[（(](?P<role>[^）)]*)[）)]：?(?P<body>.*)$")
# memory.ContextBuilder 的其他角色卡: "[角色] 林深：定位=主角；外貌=..."
_CARD_CHAR_RE = re.compile(r"^\[角色\]\s*(?P<name>[^：:]+)[：:](?P<body>.*)$")
# 本章大纲要点: "- B1 男主在雨夜重逢..."
_BEAT_RE = re.compile(r"^- (?P<beat>B\d+)\s+\S")

GLOBAL_KEY = "__global__"


@dataclass
class CharacterLock:
    name: str
    role: str = ""
    default_costume: str = ""
    allowed_costumes: list[str] = field(default_factory=list)
    appearance_en: str = ""
    costume_en: str = ""


@dataclass
class Locks:
    characters: dict[str, CharacterLock] = field(default_factory=dict)
    beats: list[str] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return bool(self.characters or self.beats)


@dataclass
class ValidationResult:
    scenes: list[Scene]
    issues: dict[str, list[str]] = field(default_factory=dict)
    fixed: list[str] = field(default_factory=list)


def _parse_fields(body: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for seg in re.split(r"[；;]", body):
        if "=" in seg:
            k, v = seg.split("=", 1)
        elif "：" in seg:
            k, v = seg.split("：", 1)
        else:
            continue
        k = k.strip()
        if k:
            fields[k] = v.strip()
    return fields


def _lock_from_fields(name: str, body: str, role: str = "") -> CharacterLock:
    f = _parse_fields(body)
    default_costume = f.get("常服") or f.get("服饰") or ""
    allowed: list[str] = []
    if default_costume:
        allowed.append(default_costume)
    for extra in re.split(r"[/、,，]", f.get("其他服饰", "")):
        extra = extra.strip()
        if extra and extra not in allowed:
            allowed.append(extra)
    return CharacterLock(
        name=name,
        role=f.get("定位") or role,
        default_costume=default_costume,
        allowed_costumes=allowed,
        appearance_en=f.get("英文外貌", ""),
        costume_en=f.get("英文服饰", ""),
    )


def parse_locks(context: str) -> Locks:
    """从 ContextBuilder 产出的上下文文本中解析角色设定锁与大纲要点编号。

    只认【角色设定】/【本章大纲】段与 [角色] 行，避免把审校问题清单等
    其他 "- xxx（yyy）" 列表行误当角色卡。
    """
    locks = Locks()
    if not context:
        return locks
    section = ""
    for raw in context.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("【"):
            if "角色设定" in line:
                section = "characters"
            elif "本章大纲" in line or "本集大纲" in line:
                section = "beats"
            else:
                section = ""
            continue
        if section == "characters":
            m = _BIBLE_CHAR_RE.match(line)
            if m:
                name = m.group("name").strip()
                if name:
                    locks.characters[name] = _lock_from_fields(name, m.group("body"), m.group("role").strip())
                continue
        elif section == "beats":
            m = _BEAT_RE.match(line)
            if m:
                beat = m.group("beat").upper()
                if beat not in locks.beats:
                    locks.beats.append(beat)
                continue
        m = _CARD_CHAR_RE.match(line)
        if m:
            name = m.group("name").strip()
            if name and name not in locks.characters:
                locks.characters[name] = _lock_from_fields(name, m.group("body"))
    return locks


def validate_and_fix(scenes: list[Scene], locks: Locks) -> ValidationResult:
    """对分镜做确定性校验并自动修复可修项。scenes 会被原地修改。"""
    issues: dict[str, list[str]] = {}
    fixed: list[str] = []
    if not locks.active:
        return ValidationResult(scenes, issues, fixed)

    covered: set[str] = set()
    any_covered_field = False
    known_names = "、".join(locks.characters) if locks.characters else ""

    for sc in scenes:
        errs: list[str] = []
        seen_names = []
        for ch in sc.characters:
            name = ch.name.strip()
            if name and name not in seen_names:
                seen_names.append(name)

        if locks.characters:
            for name in list(seen_names):
                if name not in locks.characters:
                    errs.append(f"角色「{name}」不在角色卡名单（{known_names}）中，禁止新增未设定角色")

            for ch in sc.characters:
                spec = locks.characters.get(ch.name.strip())
                if spec is None:
                    continue
                costume = ch.costume.strip()
                if not costume:
                    if spec.default_costume:
                        ch.costume = spec.default_costume
                        fixed.append(f"{sc.scene_id}:{ch.name} 补全缺失 costume -> {spec.default_costume}")
                    continue
                if spec.allowed_costumes and costume not in spec.allowed_costumes:
                    target = spec.default_costume or spec.allowed_costumes[0]
                    ch.costume = target
                    fixed.append(f"{sc.scene_id}:{ch.name} costume「{costume}」与角色卡不一致 -> {target}")

            for d in sc.dialogues:
                spk = (d.speaker or "").strip()
                if not spk:
                    if d.type == DialogueType.dialogue:
                        errs.append(f"对白台词缺少 speaker：「{d.text[:20]}」")
                    continue
                if spk in seen_names:
                    continue
                spec = locks.characters.get(spk)
                if spec is not None:
                    sc.characters.append(
                        CharacterInScene(name=spk, pose="", expression=d.emotion or "", costume=spec.default_costume)
                    )
                    seen_names.append(spk)
                    fixed.append(f"{sc.scene_id}:台词 speaker「{spk}」自动补入 characters")
                else:
                    errs.append(f"台词 speaker「{spk}」不在角色卡名单（{known_names}）中")

            prompt_low = sc.image_prompt.lower()
            add_anchors: list[str] = []
            for name in seen_names:
                spec = locks.characters.get(name)
                if spec is None:
                    continue
                for anchor in (spec.appearance_en, spec.costume_en):
                    anchor = (anchor or "").strip()
                    if anchor and anchor.lower() not in prompt_low and anchor not in add_anchors:
                        add_anchors.append(anchor)
            if add_anchors:
                base_prompt = sc.image_prompt.strip().rstrip(",，")
                sc.image_prompt = (f"{base_prompt}, " + ", ".join(add_anchors)).strip(", ") if base_prompt else ", ".join(add_anchors)
                fixed.append(f"{sc.scene_id}:image_prompt 自动补全英文锚点 {', '.join(add_anchors)}")

        beats = [str(b).strip().upper() for b in (sc.covered_beats or []) if str(b).strip()]
        if beats:
            any_covered_field = True
            covered.update(beats)
        if errs:
            issues[sc.scene_id] = errs

    if locks.beats and any_covered_field:
        missing = [b for b in locks.beats if b.upper() not in covered]
        if missing:
            issues[GLOBAL_KEY] = [
                "本章大纲要点未覆盖：" + "、".join(missing) + "（请补充/调整镜头，并在 covered_beats 中标注）"
            ]
    return ValidationResult(scenes, issues, fixed)


def _parse_items(raw: str) -> list[Any]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ContentValidationError(f"JSON 解析失败: {exc}") from exc
    if isinstance(data, dict):
        items = data.get("scenes")
        if items is None:
            if "scene_index" in data or "image_prompt" in data:
                items = [data]
            else:
                raise ContentValidationError("缺少 scenes 字段")
    elif isinstance(data, list):
        items = data
    else:
        raise ContentValidationError("JSON 顶层必须是对象或数组")
    if not isinstance(items, list) or not items:
        raise ContentValidationError("scenes 为空")
    return items


def parse_scenes(raw: str, episode_id: str) -> list[Scene]:
    """解析 LLM 输出：支持 {"scenes": [...]}、顶层数组、单镜头对象。校验后强制重写编号。"""
    items = _parse_items(raw)
    try:
        scenes = [Scene.model_validate(x) for x in items]
    except ValidationError as exc:
        raise ContentValidationError(f"分镜 schema 校验失败: {exc}") from exc
    scenes = normalize_scenes(scenes, episode_id)
    for sc in scenes:
        if not sc.image_prompt.strip():
            raise ContentValidationError(f"{sc.scene_id} image_prompt 为空")
    return scenes


def _self_check_storyboard(locks: Locks) -> str:
    """分镜 user 消息末尾的硬约束复述（模型对尾部约束最敏感）。"""
    lines = ["【输出前逐条自检】"]
    if locks.characters:
        names = "、".join(locks.characters)
        lines.append(f"1. 出场角色只能来自：{names}；characters[].costume 必须原样照抄角色卡常服")
        lines.append("2. 不新增设定外角色/地点/道具；dialogue 的 speaker 必须是本镜头 characters 中的角色名")
    else:
        lines.append("1. 不新增设定外角色；dialogue 的 speaker 必须是本镜头 characters 中的角色名")
    if locks.beats:
        lines.append(
            f"2. covered_beats 必须覆盖本章全部要点：{'、'.join(locks.beats)}（每个要点至少出现在一个镜头的 covered_beats 中）"
        )
    return "\n" + "\n".join(lines)


def _self_check_writer(locks: Locks) -> str:
    items: list[str] = []
    if locks.characters:
        items.append("① 角色外貌/服饰/口癖与角色卡一致")
        items.append("② 未新增角色卡之外的具名角色")
    if locks.beats:
        items.append(f"③ 本章大纲要点 {'、'.join(locks.beats)} 全部写到")
    if not items:
        return ""
    return "\n\n【输出前逐条自检】" + "；".join(items) + "。"


def _merge_partial(
    base: list[Scene],
    targets: list[Scene],
    replacements: list[Scene],
    episode_id: str,
) -> list[Scene]:
    """把局部重生成的镜头按 scene_index 写回 base（模型没按 index 返回时按位置对应）。"""
    if not replacements:
        return base
    target_by_index = {t.scene_index: t for t in targets}
    repl_by_index = {r.scene_index: r for r in replacements}
    if target_by_index.keys() & repl_by_index.keys():
        mapping = {idx: repl_by_index[idx] for idx in target_by_index if idx in repl_by_index}
    else:
        mapping = {t.scene_index: r for t, r in zip(targets, replacements)}
    updated = list(base)
    for pos, sc in enumerate(updated):
        rep = mapping.get(sc.scene_index)
        if rep is None:
            continue
        data = rep.model_dump(mode="json")
        data["episode_id"] = episode_id
        data["scene_index"] = sc.scene_index
        data["scene_id"] = sc.scene_id
        updated[pos] = Scene.model_validate(data)
    return normalize_scenes(updated, episode_id)


def _retry_request(
    system: str,
    chapter_user: str,
    scenes: list[Scene],
    issues: dict[str, list[str]],
) -> tuple[list[dict[str, Any]], str]:
    """按 issues 构造下一轮请求：仅有镜头级问题→局部重生成；有全局要点缺失→整集重生成。"""
    global_errs = issues.get(GLOBAL_KEY) or []
    scene_issues = {k: v for k, v in issues.items() if k != GLOBAL_KEY}
    if global_errs or not scene_issues:
        err_lines = [f"- {e}" for e in global_errs] or [
            f"- {sid}: {'; '.join(errs)}" for sid, errs in scene_issues.items()
        ]
        ask = (
            "\n\n【上次生成的问题，请整体修正后重新输出完整分镜】\n"
            + "\n".join(err_lines)
            + "\n\n请重新输出完整的分镜 JSON 对象 {\"scenes\": [...]}（保持镜头顺序与设定锁一致）。"
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": chapter_user + ask},
        ], "full"

    targets = [sc for sc in scenes if sc.scene_id in scene_issues]
    payload = {
        "scenes_to_fix": [
            {
                "scene_index": sc.scene_index,
                "problems": scene_issues[sc.scene_id],
                "scene": sc.model_dump(mode="json"),
            }
            for sc in targets
        ]
    }
    ask = (
        "\n\n【以下镜头未通过设定锁校验，请逐个修正 problems 所列问题】\n"
        + json.dumps(payload, ensure_ascii=False)
        + "\n\n只输出这些修正后的镜头，保持相同的 scene_index 顺序，JSON 对象格式 {\"scenes\": [...]}。"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": chapter_user + ask},
    ], "partial"


CHUNK_THRESHOLD_CHARS = 700  # 超过此长度的章节正文按块生成（每块约 8-10 个镜头）
CHUNK_MAX_CHARS = 650
_THINKING_SKIP_SEC = 600  # 思考模式返回空/失败后，该 client 冷却期内不再优先思考（避免每次空耗一次调用）


def _thinking_unreliable(client: LLMClient) -> bool:
    try:
        return time.monotonic() < float(getattr(client, "_thinking_skip_until", 0.0) or 0.0)
    except Exception:
        return False


def _mark_thinking_unreliable(client: LLMClient) -> None:
    try:
        setattr(client, "_thinking_skip_until", time.monotonic() + _THINKING_SKIP_SEC)
    except Exception:
        pass


async def _chat_json(
    client: LLMClient,
    messages: list[dict[str, Any]],
    *,
    task_id: str | None,
    stage: str = "TEXT",
    json_mode: bool = True,
    temperature: float = 0.2,
    max_tokens: int = 8192,
    prefer_thinking: bool = True,
):
    """质量优先：先走思考模式（high_quality）；返回空/失败则自动回退非思考模式。"""
    if prefer_thinking and not _thinking_unreliable(client):
        try:
            resp = await client.chat(
                messages,
                task_id=task_id,
                stage=stage,
                json_mode=json_mode,
                high_quality=True,
                max_tokens=max_tokens,
            )
            if (resp.content or "").strip():
                return resp
            logger.warning("思考模式返回空内容，回退非思考模式（%d 分钟内不再优先思考）", _THINKING_SKIP_SEC // 60)
            _mark_thinking_unreliable(client)
        except Exception as exc:
            logger.warning("思考模式调用失败，回退非思考模式: %s", exc)
            _mark_thinking_unreliable(client)
    return await client.chat(
        messages,
        task_id=task_id,
        stage=stage,
        json_mode=json_mode,
        temperature=temperature,
        max_tokens=min(max_tokens, 8192),
    )


def _split_chapter_blocks(text: str, max_chars: int = CHUNK_MAX_CHARS) -> list[str]:
    """按句末标点/换行切分长章节为适合单次分镜的原文块（每块约 8-10 个镜头）。"""
    text = (text or "").strip()
    if len(text) <= max_chars:
        return [text] if text else []
    sentences = [s.strip() for s in re.split(r"(?<=[。！？!?…])|\n+", text) if s and s.strip()]
    blocks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for sent in sentences:
        if cur and cur_len + len(sent) > max_chars:
            blocks.append("".join(cur))
            cur, cur_len = [], 0
        cur.append(sent)
        cur_len += len(sent)
    if cur:
        blocks.append("".join(cur))
    return blocks


def _block_prev_summary(scenes: list[Scene]) -> str:
    """上一块最后 2 个镜头的摘要（保证跨块衔接、避免重复生成）。"""
    lines: list[str] = []
    for sc in scenes[-2:]:
        desc = (sc.scene_description or sc.image_prompt or "").strip()[:120]
        dlg = "；".join(f"{d.speaker or '旁白'}：{d.text}" for d in sc.dialogues[:2])
        line = f"- {desc}"
        if dlg:
            line += f"（台词：{dlg[:120]}）"
        lines.append(line)
    return "\n".join(lines)


async def _generate_block_scenes(
    client: LLMClient,
    *,
    task_id: str,
    episode_id: str,
    system: str,
    user_content: str,
    locks: Locks,
    max_attempts: int,
) -> list[Scene]:
    """单块分镜生成：JSON 失败回问 + 设定锁校验 + 问题镜头局部重生成。"""
    chapter_user = user_content
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": chapter_user},
    ]
    last_err: Exception | None = None
    scenes: list[Scene] | None = None
    issues: dict[str, list[str]] = {}
    mode = "full"
    for attempt in range(max_attempts):
        resp = await _chat_json(
            client,
            messages,
            task_id=task_id,
            temperature=0.2 if attempt == 0 else 0.1,
            max_tokens=8192,
        )
        if mode == "partial" and scenes is not None:
            targets = [sc for sc in scenes if sc.scene_id in issues]
            try:
                items = _parse_items(resp.content)
                replacements = [Scene.model_validate(x) for x in items]
            except (ContentValidationError, ValidationError) as exc:
                last_err = exc
                logger.warning("分镜局部重生成解析失败，回退整集重生成: %s", exc)
                messages = [
                    {"role": "system", "content": system},
                    {
                        "role": "user",
                        "content": chapter_user + "\n\n请重新输出完整的分镜 JSON 对象 {\"scenes\": [...]}。",
                    },
                ]
                mode = "full"
                continue
            scenes = _merge_partial(scenes, targets, replacements, episode_id)
        else:
            try:
                scenes = parse_scenes(resp.content, episode_id)
            except ContentValidationError as exc:
                last_err = exc
                messages.append({"role": "assistant", "content": resp.content[:8000]})
                messages.append(
                    {
                        "role": "user",
                        "content": f"上次输出不合法：{str(exc)[:500]}。请修正后重新输出合法 JSON 对象 {{\"scenes\": [...]}}。",
                    }
                )
                continue

        result = validate_and_fix(scenes, locks)
        scenes, issues = result.scenes, result.issues
        if result.fixed:
            logger.info("分镜设定锁自动修复 %d 处: %s", len(result.fixed), "；".join(result.fixed[:5]))
        if not issues:
            return scenes
        if attempt == max_attempts - 1:
            break
        messages, mode = _retry_request(system, chapter_user, scenes, issues)

    if scenes is None:
        raise ContentValidationError(f"分镜 JSON 解析失败（已重试 {max_attempts} 次）: {last_err}")
    # 重试用尽仍有问题：保留自动修复后的结果，记录告警不阻断流水线
    logger.warning("分镜设定锁校验重试 %d 次后仍有问题: %s", max_attempts, issues)
    return scenes


async def storyboard(
    client: LLMClient,
    *,
    task_id: str,
    episode_id: str,
    chapter_text: str,
    context: str = "",
    max_attempts: int = 3,
) -> list[Scene]:
    """分镜转换：长章节按块生成；解析/设定锁失败只退回问题镜头局部重生成。"""
    locks = parse_locks(context)
    system = STORYBOARD_SYSTEM_PROMPT + (f"\n\n角色卡与设定参考：\n{context}" if context else "")

    if len((chapter_text or "").strip()) > CHUNK_THRESHOLD_CHARS:
        blocks = _split_chapter_blocks(chapter_text, CHUNK_MAX_CHARS)
        block_locks = Locks(characters=locks.characters, beats=[])  # 要点覆盖在整集合并后统一校验
        all_scenes: list[Scene] = []
        prev_summary = ""
        for i, block in enumerate(blocks):
            header = f"【本块原文（第{i + 1}/{len(blocks)}块）】\n"
            if prev_summary:
                header = "【上一块最后镜头摘要（衔接用，不要重复生成）】\n" + prev_summary + "\n\n" + header
            block_user = (
                header
                + block
                + _self_check_storyboard(block_locks)
                + "\n请只生成本块原文对应的镜头（8-10 个，最多 12 个；不要重复上一块已出现的镜头），scene_index 按本块顺序编号。"
            )
            block_scenes = await _generate_block_scenes(
                client,
                task_id=task_id,
                episode_id=episode_id,
                system=system,
                user_content=block_user,
                locks=block_locks,
                max_attempts=max_attempts,
            )
            all_scenes.extend(block_scenes)
            prev_summary = _block_prev_summary(block_scenes)
        scenes = normalize_scenes(all_scenes, episode_id)
        covered = {str(b).strip().upper() for sc in scenes for b in (sc.covered_beats or []) if str(b).strip()}
        if locks.beats and covered:
            missing = [b for b in locks.beats if b not in covered]
            if missing:
                logger.warning("分块生成后本章大纲要点未覆盖: %s", missing)
        return scenes

    chapter_user = chapter_text + _self_check_storyboard(locks)
    return await _generate_block_scenes(
        client,
        task_id=task_id,
        episode_id=episode_id,
        system=system,
        user_content=chapter_user,
        locks=locks,
        max_attempts=max_attempts,
    )


async def review_chapter(
    client: LLMClient,
    *,
    task_id: str,
    chapter_text: str,
    summary: str = "",
    context: str = "",
) -> dict[str, Any]:
    """章节正文审校（OOC/口癖/大纲要点/事实一致性），返回 ReviewReport 形状的 dict。"""
    system = CHAPTER_CRITIC_SYSTEM_PROMPT + (f"\n\n设定与大纲：\n{context}" if context else "")
    user = f"本章概要：\n{summary}\n\n正文：\n{chapter_text[:8000]}"
    resp = await _chat_json(
        client,
        [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        task_id=task_id,
        json_mode=True,
        temperature=0.1,
        max_tokens=8192,
        prefer_thinking=True,
    )
    try:
        data = json.loads(resp.content or "")
    except json.JSONDecodeError as exc:
        raise ContentValidationError(f"章节审校 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise ContentValidationError("章节审校顶层必须是 JSON 对象")
    return data


async def generate_chapter(
    client: LLMClient,
    *,
    task_id: str,
    episode_id: str,
    summary: str,
    context: str = "",
    enable_review: bool = True,
    max_revise: int = 1,
) -> str:
    """写正文：生成 → Critic 审校 → verdict=revise 带问题清单返工（最多 max_revise 轮）。"""
    locks = parse_locks(context)
    system = WRITER_SYSTEM_PROMPT + (f"\n\n人设与前情：\n{context}" if context else "")
    user_base = f"请创作 {episode_id} 的正文。本章概要：\n{summary}{_self_check_writer(locks)}"

    async def _write(ask: str) -> str:
        resp = await client.chat(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": ask},
            ],
            task_id=task_id,
            stage="TEXT",
            temperature=0.7,
            max_tokens=8192,
        )
        text = (resp.content or "").strip()
        if not text:
            raise ContentValidationError("章节正文为空")
        return text

    text = await _write(user_base)
    if not enable_review:
        return text
    for rnd in range(max_revise + 1):
        try:
            report = await review_chapter(
                client, task_id=task_id, chapter_text=text, summary=summary, context=context
            )
        except Exception as exc:
            logger.warning("章节审校失败（保留当前正文）: %s", exc)
            return text
        verdict = str(report.get("verdict") or "pass").lower()
        issues = [i for i in (report.get("issues") or []) if isinstance(i, dict)]
        if verdict == "pass" or not issues:
            return text
        if rnd >= max_revise:
            logger.warning("章节审校 %d 轮后仍为 %s，保留当前正文: %s", rnd + 1, verdict, issues[:3])
            return text
        lines = [
            f"- [{i.get('severity', '')}] {i.get('message', '')}（建议：{i.get('suggestion', '')}）"
            for i in issues[:12]
        ]
        text = await _write(
            user_base + "\n\n【审校问题清单，请修正后重新输出完整正文】\n" + "\n".join(lines)
        )
    return text


async def review_scenes(
    client: LLMClient,
    *,
    task_id: str,
    payload: str,
    context: str = "",
) -> dict[str, Any]:
    """CriticAgent 风格的单轮审校调用，返回原始 dict（由调用方按 ReviewReport 校验）。"""
    system = CRITIC_SYSTEM_PROMPT + (f"\n\n角色卡与设定：\n{context}" if context else "")
    resp = await _chat_json(
        client,
        [
            {"role": "system", "content": system},
            {"role": "user", "content": payload},
        ],
        task_id=task_id,
        json_mode=True,
        temperature=0.1,
        max_tokens=8192,
        prefer_thinking=True,
    )
    try:
        return json.loads(resp.content)
    except json.JSONDecodeError as exc:
        raise ContentValidationError(f"审校 JSON 解析失败: {exc}") from exc


async def extract_chapter_memory(
    client: LLMClient,
    *,
    task_id: str,
    chapter_text: str,
    context: str = "",
) -> dict[str, Any]:
    """章节记忆抽取：摘要 + canon 事实 + 已回收伏笔（供下一章生成注入）。"""
    system = MEMORY_EXTRACT_SYSTEM_PROMPT + (f"\n\n角色卡与设定：\n{context}" if context else "")
    user = f"章节正文：\n{chapter_text[:6000]}"
    resp = await _chat_json(
        client,
        [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        task_id=task_id,
        json_mode=True,
        temperature=0.2,
        max_tokens=4096,
        prefer_thinking=False,
    )
    try:
        data = json.loads(resp.content or "")
    except json.JSONDecodeError as exc:
        raise ContentValidationError(f"记忆抽取 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise ContentValidationError("记忆抽取顶层必须是 JSON 对象")
    facts: list[dict[str, str]] = []
    for f in data.get("facts") or []:
        if not isinstance(f, dict):
            continue
        subject = str(f.get("subject") or "").strip()
        predicate = str(f.get("predicate") or "").strip()
        value = str(f.get("value") or "").strip()
        if subject and predicate and value:
            facts.append({"subject": subject, "predicate": predicate, "value": value})
    resolved = [str(x).strip() for x in (data.get("resolved_foreshadow") or []) if str(x).strip()]
    return {
        "summary": str(data.get("summary") or "").strip(),
        "facts": facts,
        "resolved_foreshadow": resolved,
    }


async def polish_text(
    client: LLMClient,
    *,
    task_id: str,
    instruction: str,
    text: str,
    context: str = "",
    summary: str = "",
) -> dict[str, str]:
    """按用户指令对整章或选中片段做微调润色（不落库，由调用方预览后应用）。

    返回 {"text": 润色后的文本, "notes": 修改说明}。
    """
    system = POLISH_SYSTEM_PROMPT + (f"\n\n角色卡与设定：\n{context}" if context else "")
    user = (
        f"【修改要求】\n{instruction.strip()}\n\n"
        + (f"【本章概要】\n{summary.strip()}\n\n" if summary.strip() else "")
        + f"【待润色文本】\n{text}"
    )
    resp = await _chat_json(
        client,
        [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        task_id=task_id,
        json_mode=True,
        temperature=0.5,
        max_tokens=8192,
        prefer_thinking=True,
    )
    try:
        data = json.loads(resp.content or "")
    except json.JSONDecodeError as exc:
        raise ContentValidationError(f"润色 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict) or not str(data.get("text") or "").strip():
        raise ContentValidationError("润色结果为空")
    return {"text": str(data["text"]).strip(), "notes": str(data.get("notes") or "").strip()}
