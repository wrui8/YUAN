from __future__ import annotations

from pathlib import Path


def kenburns_filter(move: str, duration: float, fps: int = 24, out_w: int = 1080, out_h: int = 1920) -> str:
    """按 camera_move 生成 zoompan 滤镜（使用输出帧号 on 计算，避免周期抖动/漂移）。"""
    frames = max(1, round(duration * fps))
    base = f"scale={out_w * 2}:{out_h * 2}"
    cx, cy = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    if move == "static":
        z = "min(1.0+0.0004*on,1.08)"
        x, y = cx, cy
    elif move == "zoom_in":
        z = f"min(1.0+{0.12 / frames:.6f}*on,1.15)"
        x, y = cx, cy
    elif move == "zoom_out":
        z = f"max(1.15-{0.12 / frames:.6f}*on,1.0)"
        x, y = cx, cy
    elif move == "slow_pan_right":
        z = "1.12"
        x, y = f"(iw-iw/zoom)*(on/{frames})", cy
    elif move == "slow_pan_left":
        z = "1.12"
        x, y = f"(iw-iw/zoom)*(1-on/{frames})", cy
    else:  # parallax / 未知值：放大 + 缓动平移模拟纵深
        z = "min(1.08+0.0006*on,1.2)"
        x, y = f"(iw-iw/zoom)/2+sin(on/{frames}*PI)*40", cy
    return (
        f"{base},zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={out_w}x{out_h}:fps={fps},"
        f"format=yuv420p"
    )


def build_kenburns_cmd(
    ffmpeg_bin: str,
    image_path: Path,
    out_path: Path,
    move: str,
    duration: float,
    fps: int = 24,
    out_w: int = 1080,
    out_h: int = 1920,
) -> list[str]:
    return [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-loop",
        "1",
        "-framerate",
        str(fps),
        "-i",
        str(image_path),
        "-vf",
        kenburns_filter(move, duration, fps, out_w, out_h),
        "-t",
        f"{duration:.3f}",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        str(out_path),
    ]
