from __future__ import annotations

from pathlib import Path

from ...config import Settings
from ...db.repo import Repo
from ...errors import (
    ContentValidationError,
    ProviderUnavailable,
    RateLimitError,
    TransientError,
)
from ...media.ffmpeg import FFmpegRunner, normalize_clip
from ...media.kenburns import build_kenburns_cmd
from ...media.timeline import pick_duration_bucket
from ...models.provider_io import VideoRequest
from ...models.scene import Scene
from ...pipeline.budget import BudgetGuard, Pricer
from ...providers.base import classify_engine
from ...providers.chain import ProviderChain
from ...storage.paths import ProjectPaths


async def process_scene_video(
    scene_id: str,
    *,
    repo: Repo,
    settings: Settings,
    paths: ProjectPaths,
    chain: ProviderChain,
    runner: FFmpegRunner,
    budget: BudgetGuard,
    pricer: Pricer,
) -> dict:
    """动态阶段：AI 视频生成（按 TTS 时长档位裁剪），不可用/熔断时自动降级 Ken Burns。"""
    row = repo.get_scene(scene_id)
    if row is None:
        raise ContentValidationError(f"镜头不存在: {scene_id}")
    task_id = row["task_id"]
    scene = Scene.model_validate_json(row["shot_json"])
    ep = scene.episode_id or task_id
    paths.ensure_episode_dirs(ep)
    dur = float(row["final_duration_sec"] or max(settings.min_shot_sec, scene.duration_sec))
    img_asset = repo.get_asset(scene_id, "image", "main")
    if img_asset is None:
        raise ContentValidationError(f"{scene_id} 缺少静态图，请先完成 IMAGE 阶段")
    img = paths.abs(img_asset["file_path"])
    if not img.exists():
        raise ContentValidationError(f"{scene_id} 静态图文件缺失: {img}")

    video_cfg = settings.providers.video
    out_dir = paths.episode_videos_dir(ep)
    out = out_dir / f"{scene_id}.mp4"
    fps, width, height = settings.video_fps, settings.width, settings.height

    degraded = False
    reason = ""
    used_provider = "kenburns"
    used_model: str | None = None

    use_provider = video_cfg.enabled and not chain.empty and chain.is_available()
    if not video_cfg.enabled:
        degraded = True
        reason = "video.enabled=false"
    elif not use_provider:
        degraded = True
        reason = "无可用视频 Provider（空链或熔断）"

    if not degraded:
        options = chain.first_duration_options() or [4, 6, 10]
        bucket = pick_duration_bucket(dur, options)
        raw = out_dir / f"{scene_id}.raw.mp4"
        first_provider = chain.entries[0][0].provider if chain.entries else ""
        try:
            est = 0.0 if classify_engine(first_provider) in ("local", "fake") else pricer.worst_case(
                "VIDEO", provider=first_provider, units=bucket
            )
            await budget.check(task_id, "VIDEO", est=est, provider=first_provider)
            req = VideoRequest(
                scene_id=scene_id,
                image_path=img,
                camera_move=scene.camera_move.value,
                target_duration_sec=dur,
                duration_bucket_sec=bucket,
                output_path=raw,
            )
            result, provider_name = await chain.run("generate", req)
            raw_path = Path(result.file_path)
            if not raw_path.exists() or raw_path.stat().st_size == 0:
                raise ContentValidationError(f"{scene_id} 视频生成结果文件无效: {raw_path}")
            used_model = str(result.raw_meta.get("model") or "") or next(
                (item.model for item, _ in chain.entries if item.provider == provider_name), None
            )
            cost = float(result.cost_est or 0.0) or pricer.video_cost(provider_name, used_model or "", bucket)
            repo.record_api_call(
                task_id=task_id,
                scene_id=scene_id,
                stage="VIDEO",
                provider=provider_name,
                model=used_model,
                units=float(bucket),
                cost_est=cost,
                ok=1,
            )
            await normalize_clip(runner, raw_path, out, dur, fps, width, height)
            used_provider = provider_name
            try:
                if raw_path.resolve() != out.resolve():
                    raw_path.unlink()
            except OSError:
                pass
        except (TransientError, RateLimitError, ProviderUnavailable) as exc:
            if video_cfg.fallback == "kenburns":
                degraded = True
                reason = f"视频 Provider 失败，降级 Ken Burns: {exc}"
            else:
                raise

    if degraded:
        cmd = build_kenburns_cmd(runner.ffmpeg_bin, img, out, scene.camera_move.value, dur, fps, width, height)
        await runner.run(cmd[1:])

    if not out.exists() or out.stat().st_size == 0:
        raise ContentValidationError(f"{scene_id} 动态片段生成失败")
    actual = await runner.probe_duration(out)
    asset_provider = used_provider if not degraded else "kenburns"
    asset_model = used_model if not degraded else "KenBurns"
    repo.upsert_asset(
        scene_id,
        "video",
        paths.rel(out),
        variant="main",
        duration_sec=actual,
        meta={
            "degraded": degraded,
            "reason": reason,
            "provider": asset_provider,
            "camera_move": scene.camera_move.value,
            "target_duration_sec": dur,
        },
        provider=asset_provider,
        model=asset_model,
        engine=classify_engine(asset_provider),
    )
    return {"degraded": degraded, "reason": reason, "duration": actual, "provider": asset_provider}
