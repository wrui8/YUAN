from __future__ import annotations

import os
import shutil
import sqlite3
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings, validate_settings
from .pipeline.app_context import AppContext


def run_doctor(ctx: AppContext) -> list[dict[str, Any]]:
    """启动/环境自检：ffmpeg、字体、环境变量、DB 完整性、磁盘水位。"""
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    add("ffmpeg", ctx.runner.available, f"{ctx.runner.ffmpeg_bin} / {ctx.runner.ffprobe_bin}")

    font = Path(ctx.settings.subtitle_config.font_file)
    add("subtitle_font", font.exists(), str(font))

    env_names: set[str] = {ctx.settings.providers.text.api_key_env}
    for cfg in (ctx.settings.providers.image, ctx.settings.providers.video, ctx.settings.providers.tts):
        for item in cfg.items():
            if item.api_key_env and item.provider != "fake":
                env_names.add(item.api_key_env)
    for env_name in sorted(n for n in env_names if n):
        add(f"env:{env_name}", bool(os.environ.get(env_name)), "已配置" if os.environ.get(env_name) else "未配置")

    integrity = ctx.db.integrity_check()
    add("sqlite_integrity", integrity == "ok", integrity)

    try:
        usage = shutil.disk_usage(ctx.root)
        free_gb = usage.free / (1024 ** 3)
        min_gb = ctx.settings.resilience.disk_free_min_gb
        add("disk_free", free_gb >= min_gb, f"{free_gb:.1f} GB free / 最低 {min_gb} GB")
    except Exception as exc:
        add("disk_free", False, str(exc))

    running = ctx.repo.db.scalar("SELECT COUNT(*) FROM scene_stage_state WHERE status = 'RUNNING'")
    add("pending_recovery", not running, f"RUNNING 阶段数: {running or 0}")

    tmp_files = list(ctx.root.rglob("*.tmp"))
    add("tmp_cleanup", not tmp_files, f"残留 .tmp 文件: {len(tmp_files)}")

    return checks


def config_problems(settings: Settings) -> list[str]:
    problems = validate_settings(settings)
    for env_name in (settings.providers.text.api_key_env,):
        if env_name and not os.environ.get(env_name):
            problems.append(f"环境变量 {env_name} 未设置（调用 DeepSeek 时需要）")
    return problems


def backup_project(ctx: AppContext) -> Path:
    """备份：tasks.db（sqlite backup API 热备）+ 文本 JSON（config/角色卡/分镜），打包为 zip。"""
    backups = ctx.paths.backups_dir
    backups.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    zip_path = backups / f"backup-{ts}.zip"
    tmp_db = backups / f".tasks-{ts}.db.tmp"
    src = sqlite3.connect(str(ctx.paths.db_path))
    dst = sqlite3.connect(str(tmp_db))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    files: list[Path] = [tmp_db]
    candidates = [ctx.paths.config_path, ctx.paths.voice_profiles_path]
    candidates.extend(ctx.paths.list_character_cards())
    candidates.extend(ctx.paths.episodes_dir.glob("*/script.json"))
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(tmp_db, arcname="tasks.db")
        for p in candidates:
            if p.exists():
                try:
                    zf.write(p, arcname=p.resolve().relative_to(ctx.root.resolve()).as_posix())
                except ValueError:
                    continue
        for p in files:
            if p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass
    return zip_path


def restore_backup(ctx: AppContext, zip_path: str | Path) -> int:
    """从备份 zip 恢复 tasks.db 与文本 JSON，返回恢复文件数。"""
    zip_path = Path(zip_path)
    count = 0
    ctx.db.close()
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = zf.namelist()
        for name in names:
            target = (ctx.root / name).resolve()
            if not target.is_relative_to(ctx.root.resolve()):
                continue
            if target.name == "tasks.db":
                # 清掉 WAL 伴侣文件避免旧日志回放污染
                for suffix in ("-wal", "-shm"):
                    side = Path(str(ctx.paths.db_path) + suffix)
                    if side.exists():
                        try:
                            side.unlink()
                        except OSError:
                            pass
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(name) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            count += 1
    return count
