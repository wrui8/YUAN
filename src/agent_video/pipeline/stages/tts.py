from __future__ import annotations

import json
import shutil
from pathlib import Path

from ...config import Settings
from ...db.repo import Repo
from ...errors import ContentValidationError, PermanentError, ProviderUnavailable
from ...media.audio import build_scene_vo, normalize_audio_line
from ...media.ffmpeg import FFmpegRunner
from ...media.timeline import build_scene_timeline
from ...models.character import VoiceProfiles
from ...models.provider_io import TTSRequest
from ...models.scene import Scene
from ...pipeline.budget import BudgetGuard, Pricer
from ...providers.base import classify_engine
from ...providers.chain import ProviderChain
from ...storage.cache import CacheStore
from ...storage.paths import ProjectPaths


def _voice_type_by_character(paths: ProjectPaths) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for p in paths.list_character_cards():
        try:
            card = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        name = card.get("name")
        if name:
            mapping[str(name)] = str(card.get("voice_type") or "default")
    return mapping


async def process_scene_tts(
    scene_id: str,
    *,
    repo: Repo,
    settings: Settings,
    paths: ProjectPaths,
    chain: ProviderChain,
    voice_profiles: VoiceProfiles,
    runner: FFmpegRunner,
    budget: BudgetGuard,
    pricer: Pricer,
    cache: CacheStore | None = None,
    prefer_provider: str | None = None,
) -> float:
    """TTS 阶段（audio-first）：逐条合成台词 → 拼接人声轨 → 写回 final_duration_sec 与时间轴。"""
    row = repo.get_scene(scene_id)
    if row is None:
        raise ContentValidationError(f"镜头不存在: {scene_id}")
    task_id = row["task_id"]
    scene = Scene.model_validate_json(row["shot_json"])
    ep = scene.episode_id or task_id
    paths.ensure_episode_dirs(ep)
    audio_dir = paths.episode_audio_dir(ep)
    tts_cfg = settings.tts_config
    voice_map = _voice_type_by_character(paths)
    if prefer_provider:
        sub = chain.subset(prefer_provider)
        if sub is None:
            raise PermanentError(f"provider {prefer_provider} 不在 TTS chain 中（当前 chain: {chain.fingerprint}）")
        chain = sub

    line_paths: list[Path] = []
    durations: list[float] = []
    texts: list[str] = []
    types: list[str] = []
    scene_provider: str | None = None
    scene_model: str | None = None

    for idx, d in enumerate(scene.dialogues):
        if d.type.value == "narration" or not d.speaker:
            voice_type = settings.providers.tts.narrator_voice_type
        else:
            voice_type = voice_map.get(d.speaker, "default")
        vp = voice_profiles.get(voice_type)
        voice_id = vp.voice_id or voice_type or "default"
        emotion = vp.emotion_map.get(d.emotion, d.emotion)
        speed = tts_cfg.speed
        volume = tts_cfg.volume
        line_path = audio_dir / f"{scene_id}_d{idx + 1:02d}.wav"
        cache_key = CacheStore.make_key(
            "tts",
            {
                "text": d.text,
                "voice_id": voice_id,
                "emotion": emotion,
                "speed": speed,
                "volume": volume,
                "voice_type": voice_type,
                "chain": chain.fingerprint,
            },
        )
        cached = cache.get(cache_key) if cache else None
        line_provider: str | None = None
        line_model: str | None = None
        if cached and cached.exists():
            line_path = cached
            cm = cache.get_meta(cache_key) if cache else {}
            line_provider = cm.get("provider")
            line_model = cm.get("model")
            duration = await runner.probe_duration(cached)
        else:
            if chain.empty:
                raise ProviderUnavailable(
                    "TTS provider chain 为空（请检查 config.providers.tts 配置；本地演示可用 provider: fake）"
                )
            first_provider = chain.entries[0][0].provider
            est = 0.0 if classify_engine(first_provider) in ("local", "fake") else 0.05
            await budget.check(task_id, "TTS", est=est)
            req = TTSRequest(
                scene_id=scene_id,
                line_index=idx,
                text=d.text,
                voice_id=voice_id,
                emotion=emotion,
                speed=speed,
                volume=volume,
                output_path=line_path,
            )
            result, provider_name = await chain.run("synthesize", req)
            line_provider = provider_name
            line_model = str(result.raw_meta.get("model") or "") or None
            out = Path(result.file_path)
            if not out.exists() or out.stat().st_size == 0:
                raise ContentValidationError(f"{scene_id} TTS 输出文件无效: {out}")
            if out.resolve() != line_path.resolve():
                line_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(out, line_path)
                out = line_path
            # 统一采样率/声道/位深，保证与静音气口片段可 concat
            await normalize_audio_line(runner, line_path, settings.providers.tts.sample_rate)
            line_path = out
            duration = float(result.duration_sec or 0.0) or await runner.probe_duration(out)
            cost = float(result.cost_est or 0.0) or pricer.tts_cost(provider_name, len(d.text))
            repo.record_api_call(
                task_id=task_id,
                scene_id=scene_id,
                stage="TTS",
                provider=provider_name,
                model=line_model,
                units=float(len(d.text)),
                cost_est=cost,
                ok=1,
            )
            if cache is not None:
                cache.put(
                    cache_key,
                    "tts",
                    line_path,
                    meta={"provider": line_provider, "model": line_model, "engine": classify_engine(line_provider)},
                )
        if line_provider:
            scene_provider = line_provider
            scene_model = line_model or scene_model
        line_engine = classify_engine(line_provider) if line_provider else None
        durations.append(duration)
        texts.append(d.text)
        types.append(d.type.value)
        repo.upsert_asset(
            scene_id,
            "tts_line",
            paths.rel(line_path),
            variant=f"d{idx + 1:02d}",
            duration_sec=duration,
            meta={"text": d.text, "type": d.type.value, "speaker": d.speaker},
            provider=line_provider,
            model=line_model,
            engine=line_engine,
        )
        line_paths.append(line_path)

    timings, scene_dur = build_scene_timeline(
        durations,
        pause=tts_cfg.pause_between_lines_sec,
        tail_pad=tts_cfg.tail_pad_sec,
        min_shot=settings.min_shot_sec,
        texts=texts,
        types=types,
        fallback_duration=scene.duration_sec,
    )
    vo_path = audio_dir / f"{scene_id}_vo.wav"
    if line_paths:
        total_lines = sum(durations) + tts_cfg.pause_between_lines_sec * max(0, len(line_paths) - 1)
        tail = max(0.0, scene_dur - total_lines)
        await build_scene_vo(
            runner,
            line_paths,
            pause=tts_cfg.pause_between_lines_sec,
            tail=tail,
            out_path=vo_path,
            work_dir=audio_dir,
            sample_rate=settings.providers.tts.sample_rate,
        )
    else:
        await build_scene_vo(
            runner,
            [],
            pause=0.0,
            tail=scene_dur,
            out_path=vo_path,
            work_dir=audio_dir,
            sample_rate=settings.providers.tts.sample_rate,
        )
    final_dur = await runner.probe_duration(vo_path)
    repo.set_scene_duration(scene_id, final_dur)
    repo.upsert_asset(
        scene_id,
        "tts",
        paths.rel(vo_path),
        variant="main",
        duration_sec=final_dur,
        meta={"line_timings": [t.to_dict() for t in timings]},
        provider=scene_provider or ("cache" if line_paths else None),
        model=scene_model,
        engine=classify_engine(scene_provider) if scene_provider else None,
    )
    return final_dur
