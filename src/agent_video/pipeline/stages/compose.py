from __future__ import annotations

import json
import shutil
from pathlib import Path

from ...config import Settings
from ...db.repo import Repo
from ...errors import ContentValidationError
from ...media.ffmpeg import FFmpegRunner
from ...media.subtitle import build_episode_cues, to_ass, to_srt
from ...storage.paths import ProjectPaths


def _concat_rel(path: Path, base_dir: Path, dst_dir: Path) -> str:
    """确保文件在 base_dir 内并以相对路径形式写入 concat 列表（规避 Windows 路径问题）。"""
    try:
        return path.resolve().relative_to(base_dir.resolve()).as_posix()
    except ValueError:
        dst = dst_dir / path.name
        if path.resolve() != dst.resolve():
            shutil.copyfile(path, dst)
        return dst.name


async def compose_episode(
    task_id: str,
    *,
    repo: Repo,
    settings: Settings,
    paths: ProjectPaths,
    runner: FFmpegRunner,
) -> dict:
    """整集合成：镜头归一化片段拼接 → 人声轨拼接 → 整集 ASS/SRT → 终混烧录导出 1080p + 720p。"""
    rows = repo.list_scenes(task_id)
    if not rows:
        raise ContentValidationError("该集没有分镜，无法合成")
    ep = task_id
    paths.ensure_episode_dirs(ep)
    videos_dir = paths.episode_videos_dir(ep)
    audio_dir = paths.episode_audio_dir(ep)
    subs_dir = paths.episode_subs_dir(ep)
    out_dir = paths.episode_output_dir(ep)

    # 1) 视频拼接（所有片段已在 VIDEO 阶段归一化为相同参数）
    vnames: list[str] = []
    for r in rows:
        asset = repo.get_asset(r["id"], "video", "main")
        if asset is None:
            raise ContentValidationError(f"{r['id']} 缺少动态片段，无法合成")
        vp = paths.abs(asset["file_path"])
        if not vp.exists():
            raise ContentValidationError(f"{r['id']} 动态片段文件缺失: {vp}")
        vnames.append(_concat_rel(vp, videos_dir, videos_dir))
    (videos_dir / "concat.txt").write_text(
        "\n".join(f"file '{n}'" for n in vnames) + "\n", encoding="utf-8"
    )
    await runner.run(
        ["-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
         "-i", "concat.txt", "-c", "copy", "video_full.mp4"],
        cwd=videos_dir,
    )

    # 2) 人声轨拼接
    anames: list[str] = []
    for r in rows:
        asset = repo.get_asset(r["id"], "tts", "main")
        if asset is None:
            raise ContentValidationError(f"{r['id']} 缺少配音轨，无法合成")
        wp = paths.abs(asset["file_path"])
        if not wp.exists():
            raise ContentValidationError(f"{r['id']} 配音文件缺失: {wp}")
        anames.append(_concat_rel(wp, audio_dir, audio_dir))
    (audio_dir / "concat.txt").write_text(
        "\n".join(f"file '{n}'" for n in anames) + "\n", encoding="utf-8"
    )
    await runner.run(
        ["-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
         "-i", "concat.txt", "-c:a", "pcm_s16le", "voice_full.wav"],
        cwd=audio_dir,
    )

    # 3) 整集字幕（按累计时间轴一次生成）
    entries: list[dict] = []
    for r in rows:
        dur = float(r.get("final_duration_sec") or 0.0)
        tts_asset = repo.get_asset(r["id"], "tts", "main")
        meta = {}
        if tts_asset and tts_asset.get("meta_json"):
            try:
                meta = json.loads(tts_asset["meta_json"])
            except Exception:
                meta = {}
        entries.append({"scene_id": r["id"], "duration": dur, "lines": meta.get("line_timings") or []})
    cues = build_episode_cues(entries, settings.subtitle_config.max_chars_per_line)
    ass_path = subs_dir / f"{ep}.ass"
    srt_path = subs_dir / f"{ep}.srt"
    srt_path.write_text(to_srt(cues), encoding="utf-8")
    ass_path.write_text(to_ass(cues, settings.subtitle_config, settings.width, settings.height), encoding="utf-8")

    # 4) 终混 + 字幕烧录 + 1080p 导出（cwd=subs_dir，全部用相对路径）
    out_1080 = out_dir / f"{ep}_1080p.mp4"
    filter_complex = (
        f"[0:v]ass={ass_path.name}[v];"
        "[1:a]aresample=48000,aformat=channel_layouts=stereo,volume=1.0[voice];"
        "[voice]alimiter=limit=0.95[aout]"
    )
    await runner.run(
        [
            "-hide_banner", "-loglevel", "error", "-y",
            "-i", "../videos/video_full.mp4",
            "-i", "../audio/voice_full.wav",
            "-filter_complex", filter_complex,
            "-map", "[v]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-movflags", "+faststart",
            f"../output/{ep}_1080p.mp4",
        ],
        cwd=subs_dir,
    )

    # 5) 720p 压缩版
    out_720 = out_dir / f"{ep}_720p.mp4"
    await runner.run(
        [
            "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(out_1080),
            "-vf", "scale=720:1280",
            "-c:v", "libx264", "-preset", "medium", "-crf", "23", "-pix_fmt", "yuv420p",
            "-c:a", "copy",
            str(out_720),
        ]
    )

    final_dur = await runner.probe_duration(out_1080)
    return {
        "output_1080": paths.rel(out_1080),
        "output_720": paths.rel(out_720),
        "srt": paths.rel(srt_path),
        "ass": paths.rel(ass_path),
        "duration_sec": final_dur,
        "cues": len(cues),
    }
