from __future__ import annotations

import shutil
from pathlib import Path

from .ffmpeg import FFmpegRunner


def _quote_concat(name: str) -> str:
    return name.replace("'", "'\\''")


async def normalize_audio_line(
    runner: FFmpegRunner, path: Path, sample_rate: int = 48000
) -> Path:
    """把单条 TTS 音频统一为 pcm_s16le / 指定采样率 / 双声道（保证与气口静音片段可拼接）。"""
    path = Path(path)
    tmp = path.with_name(path.stem + ".norm.wav")
    await runner.run(
        [
            "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(path),
            "-ar", str(sample_rate),
            "-ac", "2",
            "-c:a", "pcm_s16le",
            str(tmp),
        ]
    )
    tmp.replace(path)
    return path


async def make_silence(runner: FFmpegRunner, duration: float, out_path: Path, sample_rate: int = 48000) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    await runner.run(
        [
            "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"anullsrc=r={sample_rate}:cl=stereo",
            "-t", f"{max(0.05, float(duration)):.3f}",
            "-c:a", "pcm_s16le",
            str(out_path),
        ]
    )
    return out_path


async def concat_audio_files(
    runner: FFmpegRunner,
    files: list[Path],
    out_path: Path,
    work_dir: Path | None = None,
    sample_rate: int = 48000,
) -> None:
    """把多个同格式音频按顺序拼接为单个 WAV（concat demuxer，相对文件名避免 Windows 路径问题）。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    files = [Path(f) for f in files]
    if not files:
        await make_silence(runner, 1.0, out_path, sample_rate)
        return
    if len(files) == 1:
        if files[0].resolve() != out_path.resolve():
            shutil.copyfile(files[0], out_path)
        return
    wd = Path(work_dir) if work_dir else out_path.parent
    list_file = out_path.with_name(out_path.stem + ".concat.txt")
    lines = []
    for f in files:
        try:
            rel = f.resolve().relative_to(wd.resolve()).as_posix()
        except ValueError:
            rel = f.resolve().as_posix()
        lines.append(f"file '{_quote_concat(rel)}'")
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        rel_out = out_path.resolve().relative_to(wd.resolve()).as_posix()
    except ValueError:
        rel_out = out_path.resolve().as_posix()
    await runner.run(
        ["-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", list_file.name,
         "-c:a", "pcm_s16le", rel_out],
        cwd=wd,
    )


async def build_scene_vo(
    runner: FFmpegRunner,
    line_files: list[Path],
    pause: float,
    tail: float,
    out_path: Path,
    work_dir: Path,
    sample_rate: int = 48000,
) -> float:
    """按「台词 + 气口 + 尾垫」拼接镜头人声轨，返回实际时长。"""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    seq: list[Path] = []
    n = len(line_files)
    if n == 0:
        silence = await make_silence(runner, max(0.05, tail), work_dir / f"{out_path.stem}_sil.wav", sample_rate)
        await concat_audio_files(runner, [silence], out_path, work_dir, sample_rate)
        return await runner.probe_duration(out_path)
    for i, f in enumerate(line_files):
        seq.append(Path(f))
        if i < n - 1 and pause > 0:
            seq.append(
                await make_silence(runner, pause, work_dir / f"_pause_{int(round(pause * 1000))}.wav", sample_rate)
            )
    if tail > 0.02:
        seq.append(
            await make_silence(runner, tail, work_dir / f"{out_path.stem}_tail.wav", sample_rate)
        )
    await concat_audio_files(runner, seq, out_path, work_dir, sample_rate)
    return await runner.probe_duration(out_path)
