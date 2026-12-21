# YUAN作 · AI 漫剧自动化生产流水线

个人 / 小团队自用的端到端 AI 漫剧生产流水线：小说正文 → 分镜 JSON → 配音（audio-first 时间轴）→ 生图 → 动态镜头（AI 视频 / Ken Burns 降级）→ ffmpeg 合成成片（ASS 字幕烧录 + 混音 + 1080p/720p）。

设计文档：
- `agent-video设计方案.md`（v2.0 总体方案）
- `agent-video详细设计.md`（v2.0 落地级详细设计）
- `agent-video-Agent架构与全量交付设计.md`（多 Agent 架构 / 高可用 / Web 控制台 UX）
- `分支管理规范.md`（main / dev / 文·声·音·视·全 分支约束、PR 审核、.githooks 本地钩子）
- `配置操作指南.md`（DeepSeek / 生图 / 配音 / 视频 provider 配置与排查）

## 快速开始

环境要求：Python 3.11+、ffmpeg + ffprobe（需含 libass / zoompan / sidechaincompress）、Node 18+（仅重新构建前端时需要）。

```bash
pip install -e ".[dev]"          # 或 uv sync
# 密钥配法（二选一）：
a) 直接写进项目 config.json → providers.text.api_key = "sk-..."（换机拷项目目录就能用）
b) 环境变量：export DEEPSEEK_API_KEY="sk-..."（Windows: $env:DEEPSEEK_API_KEY="sk-..."）

agent-video init ./my-project
cd my-project
agent-video config validate       # 环境 / 配置校验
agent-video doctor                # ffmpeg / 字体 / DB / 磁盘自检

agent-video character base --name 男主 --appearance "黑色短发，丹凤眼" --voice-type male_young

agent-video episode new ep01 --summary "雨夜重逢，男主在霓虹街头遇见失踪三年的她"
agent-video episode review ep01   # 查看分镜表；编辑 episodes/ep01/script.json 后可 --from 导入
agent-video episode approve ep01
agent-video episode run ep01      # TTS → IMAGE → VIDEO → COMPOSE（断点续跑）
agent-video episode status ep01

agent-video serve                 # 启动 Web 控制台 http://127.0.0.1:8000
```

其他命令：

```bash
agent-video scene show ep01_sc005
agent-video scene edit ep01_sc005 --file new_scene.json   # 触发级联失效
agent-video scene rerun ep01_sc005 --stages IMAGE,VIDEO
agent-video budget report --group-by stage
agent-video backup                # 备份 tasks.db + 文本 JSON 到 backups/*.zip
agent-video backup --restore backups/backup-xxxx.zip
agent-video worker --worker-id w1 # 心跳进程
```

## Docker 一键启动（单容器）

镜像包含：Web 控制台 + Supervisor + APScheduler 定时任务 + LangGraph checkpointer(SQLite) + ffmpeg + 中文字体。

```powershell
# 1. 启动 Docker Desktop（需先打开并等 daemon 就绪）
# 2. 构建并启动（挂载已有项目目录；默认挂载 ./data，首次自动 init）
$env:YUAN_PROJECT_DIR = "D:\ai-projects\my-drama"
$env:YUAN_PORT = "8010"                     # 可选：本机 8000 被占用时换宿主机端口
docker compose up -d --build
docker compose logs -f          # 看日志
# 3. 浏览器打开 http://127.0.0.1:8000
```

容器内通过环境变量覆盖配置（不改动挂载的 config.json）：
- `AV_SUBTITLE_FONT_FILE=/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc`（中文字幕字体，Linux 路径）
- `AV_SERVER_HOST=0.0.0.0` / `AV_SERVER_PORT=8000`
- `AV_SCHEDULER_ENABLED=1`

产物 / tasks.db / graph_state.db / backups 都落在挂载的 `/project` 里，换机只拷项目目录。

## 中间件说明

| 中间件 | 实现 | 位置 |
|--------|------|------|
| 状态/队列/计费 | SQLite WAL（tasks.db） | `db/` |
| 定时任务 | APScheduler（AsyncIOScheduler，随 FastAPI lifespan 启停） | `pipeline/jobs.py`：每日备份 `daily_backup`、每小时清理 `prune_runtime`（过期事件/残留 .tmp/失联心跳） |
| Agent 图编排 | LangGraph 1.x（TextGraph：生成→Critic→返工→人工 interrupt/resume） | `agents/graph/text_graph.py` |
| 图检查点 | `langgraph-checkpoint-sqlite` AsyncSqliteSaver，独立 `graph_state.db` | `open_graph_checkpointer()` |
| 事件/SSE | 进程内 EventBus + `agent_events` 表 | `events/bus.py` |

## 密钥与 GitHub 发布

- 密钥可直接写在**项目目录**的 `config.json`（`api_key` / `app_id` 字段，优先），也兼容环境变量（`api_key_env` 指向的变量名）
- 源码仓库与项目目录分离（方式 B）：仓库里只保留 `config.example.json` 模板；`.gitignore` 已忽略 `config.json`、`.env`、`.env.*`，**不会**把真实密钥提交到 GitHub
- 如果曾把带密钥的配置复制到仓库目录内，提交前用 `git status` 确认 `config.json` 未被跟踪

## Provider 配置

`config.json` 的 `providers.image` / `providers.video` / `providers.tts` 都支持 `chain`（failover 链）：

- 内置 `fake` provider：零外部依赖（静音 WAV / 渐变 PNG / 占位 mp4），用于本地跑通整条链路与测试
- `video.enabled=false` 或视频 Provider 全部失败 → 自动降级 **Ken Burns**（`media/kenburns.py`）
- 已内置真实供应商适配器（`providers/`）：
  - 生图 `wanxiang`（通义万相 DashScope 异步任务，`DASHSCOPE_API_KEY`，支持 `ref_img` 参考图）
  - 视频 `minimax`（Hailuo v1 接口，`MINIMAX_API_KEY`） / `vidu`（ent/v2 img2video，`VIDU_API_KEY`）
  - 配音 `volcengine`（豆包语音合成大模型 v3，`VOLC_TTS_APP_ID` + `VOLC_TTS_ACCESS_KEY`）
  - 配置里把 `chain` 的 `provider` 改成对应名字并设置环境变量即可，多节点自动 failover
- 熔断器按 provider 维度：连续失败 3 次 / 窗口 10 次失败 5 次打开 60s，半开放行 1 次探测

### 生图 / 配音两套引擎：本地模型 与 外部 API

生图与配音各有本地和云 API 两套适配器，可在 chain 中任意排序（前面的优先，失败/熔断自动 failover 到下一个）：

| 能力 | 本地（免费） | 外部 API（计费） |
|------|--------------|------------------|
| 生图 | `comfyui`（ComfyUI HTTP API，8GB 显存推荐 SDXL + IP-Adapter Plus） | `wanxiang`（通义万相） |
| 配音 | `local_tts`（OpenAI 兼容 `/audio/speech`，如 Kokoro-FastAPI） | `volcengine`（火山/豆包 TTS） |

本地优先示例（生图）：
```json
"image": {"chain": [
  {"provider": "comfyui", "base_url": "http://127.0.0.1:8188",
   "workflow_file": "workflows/sdxl_ipadapter_api.json", "concurrency": 1,
   "steps": 25, "cfg": 6.0},
  {"provider": "wanxiang", "model": "wanx2.1-t2i-turbo", "api_key_env": "DASHSCOPE_API_KEY", "concurrency": 3}
]}
```
本地优先示例（配音）：
```json
"tts": {"chain": [
  {"provider": "local_tts", "base_url": "http://127.0.0.1:8880/v1", "model": "kokoro", "concurrency": 2},
  {"provider": "volcengine", "api_key_env": "VOLC_TTS_ACCESS_KEY", "app_id_env": "VOLC_TTS_APP_ID", "concurrency": 4}
]}
```

- ComfyUI workflow 模板：`workflows/sdxl_api.json`（无参考图）/ `workflows/sdxl_ipadapter_api.json`（带参考图，需 `ComfyUI_IPAdapter_plus` 插件）。也可用 ComfyUI「Save (API Format)」导出自己的 workflow，按文件头注释使用占位符：`{{PROMPT}}` `{{NEGATIVE_PROMPT}}`（引号内）、`{{WIDTH}}` `{{HEIGHT}}` `{{SEED}}` `{{STEPS}}` `{{CFG}}`（不加引号）、`{{REF_IMAGE_1}}` 等（参考图先 `/upload/image` 上传）
- `local_tts` 服务示例：Kokoro-FastAPI `base_url: http://127.0.0.1:8880/v1`，`voice_profiles.json` 的 `voice_id` 填 `zf_xiaoxiao` 等；无需 key 时 `api_key_env` 留空
- 本地 provider `cost_est=0`，不消耗预算；8GB 显卡本地生图/配音 `concurrency` 建议填 1

### 产物来源与换引擎重跑

产物来源分两级展示：**大类 `engine`**（`local` 本地 / `external` 外部 / `fake` 测试）+ **子类 `model`**（具体模型名）；`provider` 仅作适配器标识（运维/缓存/熔断/定价用，不主展示）。

| 场景 | engine 大类 | model 子类（示例） | provider |
|------|-------------|--------------------|----------|
| 本地 SDXL 生图 | local | `sd_xl_base_1.0 + IPAdapter`（从 workflow 提取） | comfyui |
| 云生图 | external | `wanx2.1-t2i-turbo` | wanxiang |
| 本地配音 | local | `kokoro` | local_tts |
| 云配音 | external | `doubao-tts-v3`（可用 `model` 覆盖） | volcengine |
| 云视频 | external | `MiniMax-Hailuo-2.3` / `viduq1` | minimax / vidu |
| KenBurns 降级 | local | `KenBurns` | kenburns |
| 测试占位 | fake | `fake-image` / `fake-video` / `fake-tts` | fake |

- 存于 `assets` 表的 `engine / model / provider` 列，`meta_json` 附带 seed、workflow 文件、参考图等细节；`GET /api/episodes/{id}` 的每镜头 `assets[]` 返回 `engine / engine_label / model / provider`；控制台单集工作台「来源」列以 `image:本地·sd_xl_base_1.0 + IPAdapter`、`video:本地·KenBurns`、`tts:外部·doubao-tts-v3` 形式显示，悬停可见 provider
- 缓存键包含整条 chain 指纹（`provider:model→...`），本地/外部切换不会误命中旧缓存
- 显式换引擎重跑（旧文件归档到同目录 `history/{provider}_{文件名}`，规范路径不变）：
  - CLI：`agent-video scene rerun ep01_sc005 --stages IMAGE --provider comfyui`
  - API：`POST /api/scenes/ep01_sc005/rerun {"stages":["IMAGE"], "provider":"comfyui"}`

## Agent 架构（已落地部分）

- `agents/runtime.py`：有界 tool-calling 循环（`max_steps` / `max_tokens` / `max_cost` 三重上限、每步检查点、超阈值消息压缩、JSON 校验失败带错误回问）
- `agents/specs.py`：Supervisor + 8 个专职 Agent 的声明式 spec（Showrunner / Writer / Storyboard / Critic / ArtDirector / Audio / Video / Compose）
- `tools/gateway.py`：权限矩阵 → 预算预检 → 幂等缓存 → 执行 → 审计（`tool_calls`）
- `agents/memory.py` + `repo.search_canon`：项目圣经 + Canon 事实库（SQLite FTS5 trigram）检索
- `pipeline/orchestrator.py`：Supervisor 编排（状态机推进、审核门、阶段 worker 池、合成、级联失效、崩溃恢复）
- `pipeline/budget.py`：项目/单集预算守卫；`events/bus.py`：事件总线 + `agent_events` 表（SSE 断线补发）

## 代码结构

```
src/agent_video/
├── config.py / errors.py / util.py / ops.py / logging_setup.py
├── models/        # Scene / Dialogue / CharCard / VoiceProfiles / provider IO
├── db/            # SQLite WAL + 迁移（任务/镜头/阶段/产物/计费/Agent 表）+ 仓储
├── llm/           # DeepSeekClient（重试/记账/JSON 模式/思考模式）、提示词、text_engine
├── agents/        # runtime / specs / schemas / memory
├── tools/         # registry（内置工具） + gateway（权限/预算/幂等/审计）
├── providers/     # base / fake / chain（熔断 + failover）/ registry
├── media/         # ffmpeg 封装、时间轴、字幕 ASS/SRT、KenBurns、音频拼接
├── pipeline/      # app_context / budget / scheduler / orchestrator / stages/*
├── api/           # FastAPI REST + SSE + 媒体流式
└── cli.py
web/               # Vue 3 + Element Plus 控制台（esbuild 构建 → dist 由 FastAPI 托管）
tests/             # pytest：单测 + 集成（fake providers + 真实 ffmpeg）
```

## 测试

```bash
pytest -q
```

覆盖：时间轴、字幕、分镜 schema 校验与修复、级联失效、预算守卫、工具网关权限/幂等、Agent 循环（工具调用 / 权限拒绝 / 步数升级 / JSON 修复）、API 生命周期、ffmpeg 端到端合成（含 Ken Burns 降级、级联重跑、崩溃恢复）。

## 前端

`web/dist` 是已构建好的产物，`agent-video serve` 会自动托管（`/`）。修改前端后重新构建：

```bash
cd web
npm install
npm run build        # node build.mjs（esbuild + @vue/compiler-sfc）
```

## 当前状态说明

- 后端核心链路（文本 → 分镜 → TTS 时间轴 → 生图 → 视频/Ken Burns → 合成 → API/CLI）已实现并由 41 个测试覆盖
- 真实供应商适配器（wanxiang / minimax / vidu / volcengine）已内置但**未做联网实测**（需你的 API Key 与开通的模型/接口版本）；接口字段以各平台官方文档为准
- Web 控制台提供 5 个核心页面（总览 / 单集 / 单集工作台 / 运行轨迹 / 费用报表）；角色图集管理、审批中心独立页、多规格导出等交互待补全
- `worker` 命令目前为心跳占位进程，阶段执行内置于 `serve` / `run` 进程
