from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Sequence

from ..errors import FFmpegError


class FFmpegRunner:
    """ffmpeg / ffprobe 子进程封装：统一超时、错误捕获、probe。"""

    def __init__(self, ffmpeg_bin: str | None = None, ffprobe_bin: str | None = None, timeout_sec: int = 900):
        self.ffmpeg_bin = ffmpeg_bin or os.environ.get("AV_FFMPEG_BIN") or shutil.which("ffmpeg") or "ffmpeg"
        self.ffprobe_bin = ffprobe_bin or os.environ.get("AV_FFPROBE_BIN") or shutil.which("ffprobe") or "ffprobe"
        self.timeout_sec = timeout_sec

    @staticmethod
    def _exists(binary: str) -> bool:
        if Path(binary).exists():
            return True
        return shutil.which(binary) is not None

    @property
    def available(self) -> bool:
        return self._exists(self.ffmpeg_bin) and self._exists(self.ffprobe_bin)

    async def run(self, args: Sequence[str], cwd: Path | None = None, timeout: float | None = None) -> tuple[str, str]:
        cmd = [self.ffmpeg_bin, *args]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(cwd) if cwd else None,
            )
        except FileNotFoundError as exc:
            raise FFmpegError(f"找不到 ffmpeg 可执行文件: {self.ffmpeg_bin}") from exc
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout or self.timeout_sec)
        except asyncio.TimeoutError as exc:
            try:
                proc.kill()
            except Exception:
                pass
            raise FFmpegError(f"ffmpeg 超时: {' '.join(args[:6])}") from exc
        stdout = (out or b"").decode("utf-8", errors="replace")
        stderr = (err or b"").decode("utf-8", errors="replace")
        if proc.returncode != 0:
            tail = "\n".join(stderr.strip().splitlines()[-12:])
            raise FFmpegError(f"ffmpeg 失败(exit={proc.returncode}): {tail[:1500]}")
        return stdout, stderr

    async def probe(self, media_path: Path | str) -> dict:
        cmd = [
            self.ffprobe_bin,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(media_path),
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
        except FileNotFoundError as exc:
            raise FFmpegError(f"找不到 ffprobe 可执行文件: {self.ffprobe_bin}") from exc
        out, err = await asyncio.wait_for(proc.communicate(), self.timeout_sec)
        if proc.returncode != 0:
            raise FFmpegError(f"ffprobe 失败: {err.decode('utf-8', errors='replace')[:500]}")
        try:
            return json.loads(out.decode("utf-8", errors="replace") or "{}")
        except json.JSONDecodeError as exc:
            raise FFmpegError(f"ffprobe 输出不可解析: {exc}") from exc

    async def probe_duration(self, media_path: Path | str) -> float:
        data = await self.probe(media_path)
        dur = (data.get("format") or {}).get("duration")
        if dur is not None:
            return float(dur)
        for stream in data.get("streams") or []:
            if stream.get("duration") is not None:
                return float(stream["duration"])
        raise FFmpegError(f"无法读取时长: {media_path}")


async def normalize_clip(
    runner: FFmpegRunner,
    src: Path,
    dst: Path,
    duration: float,
    fps: int,
    width: int,
    height: int,
    cwd: Path | None = None,
) -> None:
    """统一分辨率/帧率/像素格式并裁剪到目标时长（所有片段参数一致后才能 concat demuxer）。"""
    vf = (
        f"fps={fps},scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},format=yuv420p"
    )
    await runner.run(
        [
            "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(src),
            "-vf", vf,
            "-t", f"{max(0.1, float(duration)):.3f}",
            "-an",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-pix_fmt", "yuv420p",
            str(dst),
        ],
        cwd=cwd,
    )
