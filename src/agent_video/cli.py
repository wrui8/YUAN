from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Optional

import typer

from . import __version__
from .config import default_config_dict, load_settings
from .errors import AgentVideoError
from .models.scene import Scene
from .ops import backup_project, config_problems, restore_backup, run_doctor
from .pipeline.app_context import build_context
from .pipeline.orchestrator import Supervisor
from .util import atomic_write_text

app = typer.Typer(add_completion=False, help=f"YUAN作 · AI 漫剧自动化生产流水线 v{__version__}")
episode_app = typer.Typer(help="单集（任务）操作")
scene_app = typer.Typer(help="分镜操作")
budget_app = typer.Typer(help="费用统计")
config_app = typer.Typer(help="配置校验")
character_app = typer.Typer(help="角色管理")
app.add_typer(episode_app, name="episode")
app.add_typer(scene_app, name="scene")
app.add_typer(budget_app, name="budget")
app.add_typer(config_app, name="config")
app.add_typer(character_app, name="character")


def _make_ctx(root: str):
    return build_context(Path(root).resolve())


@app.command("init")
def cmd_init(
    directory: str = typer.Argument(".", help="项目目录"),
    name: Optional[str] = typer.Option(None, "--name", help="项目名"),
) -> None:
    """初始化项目目录：config.json + tasks.db + 标准子目录。"""
    root = Path(directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    cfg_path = root / "config.json"
    if not cfg_path.exists():
        cfg = default_config_dict(name or root.name)
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已写入 {cfg_path}")
    else:
        print(f"配置已存在: {cfg_path}")
    vp_path = root / "voice_profiles.json"
    if not vp_path.exists():
        def _vp(voice_id: str) -> dict:
            return {"provider": "local_tts", "voice_id": voice_id, "emotion_map": {}, "speed": 1.0, "volume": 0.9}

        vp_template = {
            "default": _vp("zf_xiaoxiao"),
            "male_child": _vp("zm_yunxia"),
            "female_child": _vp("zf_xiaoyi"),
            "male_teen": _vp("zm_yunxia"),
            "female_teen": _vp("zf_xiaoyi"),
            "male_young": _vp("zm_yunxi"),
            "female_young": _vp("zf_xiaoxiao"),
            "male_middle": _vp("zm_yunjian"),
            "female_middle": _vp("zf_xiaoni"),
            "male_old": _vp("zm_yunyang"),
            "female_old": _vp("zf_xiaoni"),
            "narrator": _vp("zf_xiaobei"),
        }
        atomic_write_text(vp_path, json.dumps(vp_template, ensure_ascii=False, indent=2))
        print(f"已写入音色映射模板 {vp_path}（按实际音色修改 voice_id）")
    ctx = build_context(root)
    ctx.close()
    print(f"项目已初始化: {root}")


@config_app.command("validate")
def cmd_config_validate(root: str = typer.Option(".", "--root")) -> None:
    settings = load_settings(Path(root).resolve())
    problems = config_problems(settings)
    if problems:
        for p in problems:
            print(f"[问题] {p}")
        raise typer.Exit(1)
    print("配置校验通过")


@character_app.command("base")
def cmd_character_base(
    name: str = typer.Option(..., "--name"),
    appearance: str = typer.Option("", "--appearance"),
    personality: str = typer.Option("", "--personality"),
    costume: str = typer.Option("", "--costume"),
    voice_type: str = typer.Option("default", "--voice-type"),
    root: str = typer.Option(".", "--root"),
) -> None:
    """创建角色卡（char_card.json）；基准图可放到 characters/<name>/base/ 并写入 base_images。"""
    ctx = _make_ctx(root)
    card_path = ctx.paths.char_card_path(name)
    card_path.parent.mkdir(parents=True, exist_ok=True)
    card = {
        "name": name,
        "appearance": appearance,
        "default_costume": costume,
        "voice_type": voice_type,
        "base_images": [],
        "costume_images": {},
        "personality": personality,
    }
    atomic_write_text(card_path, json.dumps(card, ensure_ascii=False, indent=2))
    ctx.close()
    print(f"角色卡已创建: {card_path}")


@character_app.command("list")
def cmd_character_list(root: str = typer.Option(".", "--root")) -> None:
    ctx = _make_ctx(root)
    cards = ctx.paths.list_character_cards()
    if not cards:
        print("暂无角色卡")
    for p in cards:
        data = json.loads(p.read_text(encoding="utf-8"))
        print(f"- {data.get('name')}  voice={data.get('voice_type')}  images={len(data.get('base_images') or [])}")
    ctx.close()


@episode_app.command("new")
def cmd_episode_new(
    task_id: str,
    summary: str = typer.Option(..., "--summary", help="本集概要"),
    chapter_file: Optional[str] = typer.Option(None, "--chapter-file", help="直接用已有章节正文（跳过续写）"),
    budget: Optional[float] = typer.Option(None, "--budget", help="本集预算上限（元），缺省用 config.budget_per_episode"),
    root: str = typer.Option(".", "--root"),
) -> None:
    ctx = _make_ctx(root)
    sup = Supervisor(ctx)
    chapter_text = Path(chapter_file).read_text(encoding="utf-8") if chapter_file else None
    try:
        result = asyncio.run(
            sup.create_episode(task_id, summary, chapter_text=chapter_text, budget_limit=budget)
        )
        print(json.dumps(result, ensure_ascii=False))
    finally:
        ctx.close()


@episode_app.command("review")
def cmd_episode_review(task_id: str, root: str = typer.Option(".", "--root")) -> None:
    ctx = _make_ctx(root)
    try:
        data = Supervisor(ctx).status(task_id)
    finally:
        ctx.close()
    task = data["task"]
    print(f"== {task_id}  status={task['status']}  approved_at={task.get('approved_at')} ==")
    for sc in data["scenes"]:
        s = sc["scene"]
        dlg = " / ".join(f"[{d.get('type')}] {d.get('text')}" for d in s.get("dialogues") or [])
        print(
            f"{s['scene_index']:>3} {sc['scene_id']}  {s.get('shot_type')}/{s.get('camera_move')}  "
            f"~{s.get('duration_sec')}s  {dlg}"
        )
    print(f"分镜脚本: {data.get('output_dir')} 的上级目录 script.json")


@episode_app.command("approve")
def cmd_episode_approve(
    task_id: str,
    from_file: Optional[str] = typer.Option(None, "--from", help="从编辑后的 script.json 导入改动（触发级联失效）"),
    root: str = typer.Option(".", "--root"),
) -> None:
    ctx = _make_ctx(root)
    sup = Supervisor(ctx)
    try:
        changed = 0
        if from_file:
            data = json.loads(Path(from_file).read_text(encoding="utf-8"))
            for item in data.get("scenes") or []:
                scene = Scene.model_validate(item)
                if sup.edit_scene(scene.scene_id, scene):
                    changed += 1
        sup.approve(task_id)
        print(f"已审核通过 {task_id}" + (f"，导入改动 {changed} 个镜头（已级联失效）" if from_file else ""))
    finally:
        ctx.close()


@episode_app.command("run")
def cmd_episode_run(task_id: str, root: str = typer.Option(".", "--root")) -> None:
    ctx = _make_ctx(root)
    sup = Supervisor(ctx)
    try:
        result = asyncio.run(sup.run_episode(task_id))
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    except AgentVideoError as exc:
        print(f"[错误] {exc}")
        raise typer.Exit(1)
    finally:
        ctx.close()


@episode_app.command("status")
def cmd_episode_status(task_id: str, root: str = typer.Option(".", "--root")) -> None:
    ctx = _make_ctx(root)
    try:
        data = Supervisor(ctx).status(task_id)
    finally:
        ctx.close()
    task = data["task"]
    print(f"status={task['status']} stage={task.get('stage')} cost={task.get('cost_actual'):.3f}/{task.get('budget_limit')}")
    for sc in data["scenes"]:
        stages = " ".join(f"{k}:{v['status']}" for k, v in sc["stages"].items())
        print(f"{sc['scene_index']:>3} {sc['scene_id']}  dur={sc.get('final_duration_sec')}  {stages}")


@scene_app.command("show")
def cmd_scene_show(scene_id: str, root: str = typer.Option(".", "--root")) -> None:
    ctx = _make_ctx(root)
    try:
        row = ctx.repo.get_scene(scene_id)
        if not row:
            print("镜头不存在")
            raise typer.Exit(1)
        print(row["shot_json"])
        for a in ctx.repo.list_assets(scene_id):
            print(f"asset {a['kind']}/{a['variant']}: {a['file_path']} ({a['duration_sec']})")
    finally:
        ctx.close()


@scene_app.command("edit")
def cmd_scene_edit(
    scene_id: str,
    file: str = typer.Option(..., "--file", help="新的镜头 JSON 文件"),
    root: str = typer.Option(".", "--root"),
) -> None:
    ctx = _make_ctx(root)
    try:
        scene = Scene.model_validate(json.loads(Path(file).read_text(encoding="utf-8")))
        changed = Supervisor(ctx).edit_scene(scene_id, scene)
        print("已更新（触发级联失效，需重新审核）" if changed else "内容未变化")
    finally:
        ctx.close()


@scene_app.command("rerun")
def cmd_scene_rerun(
    scene_id: str,
    stages: str = typer.Option("TTS,IMAGE,VIDEO,COMPOSE", "--stages"),
    provider: Optional[str] = typer.Option(
        None, "--provider", help="指定引擎立即重跑（支持 TTS/IMAGE，如 comfyui / local_tts / wanxiang / volcengine）"
    ),
    root: str = typer.Option(".", "--root"),
) -> None:
    ctx = _make_ctx(root)
    try:
        stages_list = [s.strip().upper() for s in stages.split(",") if s.strip()]
        sup = Supervisor(ctx)
        if provider:
            target = next((s for s in stages_list if s in ("TTS", "IMAGE")), None)
            if target is None:
                print("--provider 仅支持重跑 TTS / IMAGE 阶段")
                raise typer.Exit(1)
            result = asyncio.run(sup.rerun_scene_with_provider(scene_id, target, provider))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        sup.rerun_scene(scene_id, stages_list)
        print(f"已重置 {scene_id} 的阶段 {stages_list}，再次执行 episode run 即可重跑")
    finally:
        ctx.close()


@budget_app.command("report")
def cmd_budget_report(
    group_by: str = typer.Option("stage", "--group-by"),
    since: Optional[str] = typer.Option(None, "--since", help="ISO 时间，如 2026-12-01T00:00:00Z"),
    root: str = typer.Option(".", "--root"),
) -> None:
    ctx = _make_ctx(root)
    try:
        rows = ctx.repo.cost_summary(group_by=group_by, since=since)
        total = sum(float(r.get("cost") or 0) for r in rows)
        for r in rows:
            print(f"{r['key']}: cost={r['cost']:.4f}  calls={r['calls']}")
        print(f"合计: {total:.4f}")
    finally:
        ctx.close()


@budget_app.command("params")
def cmd_budget_params(root: str = typer.Option(".", "--root")) -> None:
    """查看当前防超支参数。"""
    ctx = _make_ctx(root)
    try:
        s = ctx.settings
        spent = ctx.repo.project_cost(s.project_name)
        print(f"单集预算 budget_per_episode      : {s.budget_per_episode} 元")
        print(f"项目预算 budget_per_project      : {s.budget_per_project} 元（当前项目累计已花 {spent:.4f} 元）")
        print(f"告警比例 budget_warn_ratio       : {s.budget_warn_ratio}")
        print(f"超限暂停 budget_pause_on_exceed  : {s.budget_pause_on_exceed}")
        print(f"预估冗余 budget_reserve_ratio    : {s.budget_reserve_ratio}")
        print(f"计价表 pricing                   : {len(s.pricing)} 组（config.json 中编辑）")
    finally:
        ctx.close()


@budget_app.command("set")
def cmd_budget_set(
    episode: Optional[float] = typer.Option(None, "--episode", help="单集预算上限（元）"),
    project: Optional[float] = typer.Option(None, "--project", help="项目预算上限（元）"),
    warn_ratio: Optional[float] = typer.Option(None, "--warn-ratio", help="告警比例 0~1，如 0.8"),
    reserve_ratio: Optional[float] = typer.Option(None, "--reserve-ratio", help="预估冗余倍数 1.0~3.0，如 1.2"),
    pause_on_exceed: Optional[bool] = typer.Option(
        None, "--pause-on-exceed/--no-pause-on-exceed", help="超限是否自动暂停任务（false=仅告警）"
    ),
    root: str = typer.Option(".", "--root"),
) -> None:
    """修改防超支参数并写回 config.json（立即生效，无需重启）。"""
    root_path = Path(root).resolve()
    cfg_path = root_path / "config.json"
    if not cfg_path.exists():
        print(f"未找到 {cfg_path}，请先执行 init")
        raise typer.Exit(1)
    settings = load_settings(root_path)
    if episode is not None:
        if episode <= 0:
            print("--episode 必须 > 0")
            raise typer.Exit(1)
        settings.budget_per_episode = float(episode)
    if project is not None:
        if project <= 0:
            print("--project 必须 > 0")
            raise typer.Exit(1)
        settings.budget_per_project = float(project)
    if warn_ratio is not None:
        if not (0 <= warn_ratio <= 1):
            print("--warn-ratio 必须在 0~1 之间")
            raise typer.Exit(1)
        settings.budget_warn_ratio = float(warn_ratio)
    if reserve_ratio is not None:
        if not (1 <= reserve_ratio <= 3):
            print("--reserve-ratio 必须在 1~3 之间")
            raise typer.Exit(1)
        settings.budget_reserve_ratio = float(reserve_ratio)
    if pause_on_exceed is not None:
        settings.budget_pause_on_exceed = bool(pause_on_exceed)
    atomic_write_text(cfg_path, settings.model_dump_json(indent=2))
    print("已更新防超支参数：")
    print(f"  单集预算={settings.budget_per_episode} 元  项目预算={settings.budget_per_project} 元")
    print(
        f"  告警比例={settings.budget_warn_ratio}  超限暂停={settings.budget_pause_on_exceed}  "
        f"预估冗余={settings.budget_reserve_ratio}"
    )


@app.command("doctor")
def cmd_doctor(root: str = typer.Option(".", "--root")) -> None:
    ctx = _make_ctx(root)
    try:
        checks = run_doctor(ctx)
    finally:
        ctx.close()
    for c in checks:
        mark = "OK  " if c["ok"] else "WARN"
        print(f"[{mark}] {c['name']}: {c['detail']}")


@app.command("backup")
def cmd_backup(
    restore: Optional[str] = typer.Option(None, "--restore", help="从备份 zip 恢复"),
    root: str = typer.Option(".", "--root"),
) -> None:
    ctx = _make_ctx(root)
    try:
        if restore:
            n = restore_backup(ctx, restore)
            print(f"已从 {restore} 恢复 {n} 个文件（请重启服务）")
        else:
            path = backup_project(ctx)
            print(f"备份完成: {path}")
    finally:
        ctx.close()


@app.command("serve")
def cmd_serve(
    host: Optional[str] = typer.Option(None, "--host"),
    port: Optional[int] = typer.Option(None, "--port"),
    root: str = typer.Option(".", "--root"),
) -> None:
    """启动 Web 控制台 + Supervisor（常驻服务）。"""
    ctx = _make_ctx(root)
    Supervisor(ctx).recover()
    srv = ctx.settings.server
    import uvicorn

    from .api import create_app

    uvicorn.run(create_app(ctx), host=host or srv.host, port=port or srv.port, log_level="info")


@app.command("worker")
def cmd_worker(
    worker_id: str = typer.Option("worker-1", "--worker-id"),
    root: str = typer.Option(".", "--root"),
) -> None:
    """Worker 心跳进程（看门狗可观测；阶段执行目前内置于 serve/run 进程）。"""
    ctx = _make_ctx(root)
    Supervisor(ctx).recover()
    print(f"worker {worker_id} started (pid={os.getpid()})")
    try:
        while True:
            ctx.repo.upsert_heartbeat(worker_id, os.getpid())
            time.sleep(max(1, ctx.settings.resilience.heartbeat_interval_sec))
    except KeyboardInterrupt:
        pass
    finally:
        ctx.repo.delete_heartbeat(worker_id)
        ctx.close()


def main() -> None:
    app()


if __name__ == "__main__":
    main()
