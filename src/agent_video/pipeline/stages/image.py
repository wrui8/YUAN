from __future__ import annotations

import json
import shutil
from pathlib import Path

from ...config import Settings
from ...db.repo import Repo
from ...errors import ContentValidationError, PermanentError, ProviderUnavailable
from ...models.character import CharCard
from ...models.provider_io import ImageRequest
from ...models.scene import Scene
from ...pipeline.budget import BudgetGuard, Pricer
from ...providers.base import classify_engine
from ...providers.chain import ProviderChain
from ...storage.cache import CacheStore
from ...storage.paths import ProjectPaths


def _load_cards(paths: ProjectPaths) -> dict[str, CharCard]:
    cards: dict[str, CharCard] = {}
    for p in paths.list_character_cards():
        try:
            card = CharCard.load(p)
            cards[card.name] = card
        except Exception:
            continue
    return cards


async def process_scene_image(
    scene_id: str,
    *,
    repo: Repo,
    settings: Settings,
    paths: ProjectPaths,
    chain: ProviderChain,
    budget: BudgetGuard,
    pricer: Pricer,
    cache: CacheStore | None = None,
    prefer_provider: str | None = None,
) -> Path:
    """生图阶段：画风前缀由代码统一拼接一次；带入角色基准图 / 服饰图作为参考图。"""
    row = repo.get_scene(scene_id)
    if row is None:
        raise ContentValidationError(f"镜头不存在: {scene_id}")
    task_id = row["task_id"]
    scene = Scene.model_validate_json(row["shot_json"])
    ep = scene.episode_id or task_id
    paths.ensure_episode_dirs(ep)
    if chain.empty:
        raise ProviderUnavailable(
            "IMAGE provider chain 为空（请检查 config.providers.image 配置；本地演示可用 provider: fake）"
        )
    if prefer_provider:
        sub = chain.subset(prefer_provider)
        if sub is None:
            raise PermanentError(f"provider {prefer_provider} 不在 IMAGE chain 中（当前 chain: {chain.fingerprint}）")
        chain = sub

    cards = _load_cards(paths)
    prompt = f"{settings.art_style_prefix}, {scene.image_prompt}".strip(", ")
    # P5：全片统一英文锚点——同一角色的外貌/常服描述原样拼进生图提示词，保证跨镜头一致
    for ch in scene.characters:
        card = cards.get(ch.name)
        if card is None:
            continue
        for anchor in (
            str(getattr(card, "appearance_en", "") or "").strip(),
            str(getattr(card, "costume_en", "") or "").strip(),
        ):
            if anchor and anchor.lower() not in prompt.lower():
                prompt = f"{prompt}, {anchor}".strip(", ")
    refs: list[Path] = []
    hints: list[str] = []
    for idx, ch in enumerate(scene.characters):
        card = cards.get(ch.name)
        if card is None:
            continue
        for rel in list(card.base_images or [])[:1]:
            p = paths.abs(rel)
            if p.exists():
                refs.append(p)
        costume_refs = (card.costume_images or {}).get(ch.costume) or []
        for rel in list(costume_refs)[:1]:
            p = paths.abs(rel)
            if p.exists():
                refs.append(p)
        hints.append(f"{ch.name}: 画面{'左侧' if idx == 0 else '右侧'}主体")

    out = paths.episode_images_dir(ep) / f"{scene_id}.png"
    first_provider = chain.entries[0][0].provider if chain.entries else ""
    ref_keys = []
    for r in refs:
        try:
            ref_keys.append(paths.rel(r))
        except ValueError:
            ref_keys.append(str(r))
    cache_key = CacheStore.make_key(
        "image",
        {
            "prompt": prompt,
            "refs": ref_keys,
            "resolution": settings.resolution,
            "chain": chain.fingerprint,
        },
    )
    asset_provider: str | None = None
    asset_model: str | None = None
    asset_engine: str | None = None
    cached = cache.get(cache_key) if cache else None
    if cached and cached.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(cached, out)
        cm = cache.get_meta(cache_key) if cache else {}
        asset_provider = cm.get("provider")
        asset_model = cm.get("model")
        asset_engine = cm.get("engine") or (classify_engine(asset_provider) if asset_provider else None)
    else:
        est = 0.0 if classify_engine(first_provider) in ("local", "fake") else pricer.worst_case("IMAGE", provider=first_provider)
        await budget.check(task_id, "IMAGE", est=est, provider=first_provider)
        req = ImageRequest(
            scene_id=scene_id,
            prompt=prompt,
            reference_images=refs,
            reference_hints=hints,
            aspect_ratio=settings.aspect_ratio,
            resolution=settings.resolution,
            output_path=out,
        )
        result, provider_name = await chain.run("generate", req)
        out = Path(result.file_path)
        if not out.exists() or out.stat().st_size == 0:
            raise ContentValidationError(f"{scene_id} 生图结果文件无效: {out}")
        asset_provider = provider_name
        asset_model = str(result.raw_meta.get("model") or "") or next(
            (item.model for item, _ in chain.entries if item.provider == provider_name), None
        )
        asset_engine = classify_engine(provider_name)
        cost = float(result.cost_est or 0.0) or pricer.image_cost(provider_name)
        repo.record_api_call(
            task_id=task_id,
            scene_id=scene_id,
            stage="IMAGE",
            provider=provider_name,
            model=asset_model,
            units=1.0,
            cost_est=cost,
            ok=1,
        )
        if cache is not None:
            try:
                cpath = cache.path_for("image", cache_key, out.suffix or ".png")
                cpath.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(out, cpath)
                cache.put(
                    cache_key,
                    "image",
                    cpath,
                    {"provider": asset_provider, "model": asset_model, "engine": asset_engine},
                )
            except Exception:
                pass

    try:
        from PIL import Image

        with Image.open(out) as im:
            im.verify()
    except Exception as exc:
        raise ContentValidationError(f"{scene_id} 生图文件损坏: {exc}") from exc

    repo.upsert_asset(
        scene_id,
        "image",
        paths.rel(out),
        variant="main",
        meta={"prompt": prompt, "reference_hints": hints, "reference_images": ref_keys},
        provider=asset_provider,
        model=asset_model,
        engine=asset_engine,
    )
    return out
