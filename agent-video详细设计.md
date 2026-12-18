# AI 漫剧自动化生产流水线详细设计

> 版本：v2.0（配套 `agent-video设计方案.md` v2.0、`agent-video-Agent架构与全量交付设计.md` v1.0）
> 定位：个人 / 小团队自用，单机运行，Windows 11 为主，可迁移 Linux
> 前提约束：**当前只有 DeepSeek `deepseek-flash` 的 API，无 `deepseek-v4-pro`**；文本层全部基于 flash 设计，`model_high` 缺省回退 flash

> **v2.0 变更**：**取消分期发布，全量能力一次交付**；新增多 Agent 架构（Supervisor + 专职 Agent + Tool Gateway + 记忆 + 护栏）、高可用（看门狗 / failover / 熔断 / 备份 / 告警）与 Web 控制台。Agent 运行时、记忆体系、HA、UX 及扩展 DDL / 配置的完整设计见《agent-video-Agent架构与全量交付设计.md》。
>
> **设计目标补充（v2.0）**：单机自用但按高可用标准建设——进程被杀 / 断电可续跑、无重复计费、供应商故障自动 failover / 降级、每日备份与启动自检；体验上提供完整 Web 控制台（实时进度、在线审核编辑、一键重跑、Agent 轨迹、成片预览、费用报表）。

## 目录

1. [文档说明](#1-文档说明)
2. [设计目标与非目标](#2-设计目标与非目标)
3. [技术栈总览](#3-技术栈总览)
4. [中间件与基础设施选型](#4-中间件与基础设施选型)
5. [工程结构与模块划分](#5-工程结构与模块划分)
6. [核心模块实现设计](#6-核心模块实现设计)
7. [数据库详细设计](#7-数据库详细设计)
8. [接口与命令设计](#8-接口与命令设计)
9. [配置模板](#9-配置模板)
10. [并发、限流与性能设计](#10-并发限流与性能设计)
11. [测试方案](#11-测试方案)
12. [部署与运维](#12-部署与运维)
13. [一次性交付实施计划](#13-一次性交付实施计划)
14. [未来容量升级路径](#14-未来容量升级路径)

---

## 1. 文档说明

本文是 `agent-video设计方案.md`（v1.1）的落地级详细设计，回答"用什么技术、怎么实现、需要哪些中间件"三个问题。与总方案的对应关系：

| 总方案章节 | 本文对应章节 |
|-----------|-------------|
| 3.1 文本生产引擎 | 6.2 / 6.3 |
| 3.2 视觉生产引擎 | 6.4 / 6.6 / 6.7 |
| 3.3 音频合成引擎 | 6.4 / 6.5 |
| 3.4 视频合成引擎 | 6.8 / 6.9 |
| 3.5 任务调度与管理层 | 6.10 / 6.11 / 6.12 / 7 |
| 4 标准工作流时序 | 6.13 / 8 |
| 6 数据结构 | 7 / 9 |
| 7 提示词模板 | 6.2 / 6.3 |

---

## 2. 设计目标与非目标

### 2.1 设计目标

- **单机、零外部中间件依赖**：一台 Windows 电脑（Python + SQLite + ffmpeg）即可跑完整条流水线
- **可断点续跑、幂等**：任何环节中断后重启，不重复调用已成功的 API
- **成本可审计**：每次 API 调用都落库，项目级 / 单集级预算守卫
- **可插拔**：生图 / 视频 / TTS 供应商通过适配器替换；视频生成不可用时自动降级 Ken Burns 本地实现
- **flash 单模型可行**：文本层所有任务用 `deepseek-flash` 完成；质量敏感任务用"低温度 + few-shot + 思考模式（可选）"补偿

### 2.2 非目标

- 不做多租户、计费、对外 SaaS
- 不引入 Kubernetes / 消息队列集群 / 分布式对象存储
- 不做实时性要求（单集 20-45 分钟可接受）

---

## 3. 技术栈总览

| 层次 | 选型 | 版本建议 | 选型理由 |
|------|------|----------|----------|
| 语言 | Python | 3.12+ | 生态成熟；asyncio 适合 IO 密集的 API 调用 |
| 包管理 | uv + `pyproject.toml` | 最新 | 安装快、锁文件可靠 |
| 异步运行时 | asyncio（Windows 默认 Proactor） | 标准库 | 单进程内做并发足够，不引入 Celery |
| 文本 LLM | DeepSeek `deepseek-flash`（OpenAI 兼容协议） | — | 已有 key；`model_high` 缺省回退 flash |
| LLM SDK | `openai`（AsyncOpenAI） | ≥ 1.x | DeepSeek 官方兼容 OpenAI 协议 |
| HTTP 客户端 | `httpx`（AsyncClient） | ≥ 0.27 | 各供应商 API 调用、视频任务轮询 |
| 重试 | `tenacity` | ≥ 8.x | 指数退避 + 抖动，统一重试策略 |
| 数据校验 | `pydantic` v2 | ≥ 2.x | 分镜 Schema 校验、配置校验 |
| 数据库 | SQLite 3（WAL 模式） | 内置 | 零部署；任务队列 + 状态存储一体 |
| 数据库访问 | 标准库 `sqlite3` + 薄仓储层（`asyncio.to_thread`） | — | 避免 ORM 复杂度；SQL 可直接审查 |
| 定时/调度 | 自研阶段调度器（asyncio.Semaphore + 任务领取 SQL） | — | 不需要 APScheduler/Celery |
| Agent 运行时 | 自研有界 tool-calling 循环（DeepSeek function calling）+ 检查点 + 滚动摘要 | — | 多 Agent 协作的受控执行核心（见 Agent 架构文档 §3） |
| Agent 编排/护栏 | Supervisor + Tool Gateway（权限 / 预算 / 限流 / 熔断 / 幂等 / 审计） | — | 确定性骨架 + 受控 Agent（见 Agent 架构文档 §2 / §4 / §6） |
| 媒体处理 | ffmpeg / ffprobe（CLI 子进程） | ≥ 6.x | 拼接、Ken Burns、混音、字幕、转码 |
| 图像处理 | Pillow | ≥ 10.x | 尺寸/格式校验、缩略图预览 |
| 字幕 | 生成 ASS（样式）+ 同时导出 SRT（交付） | — | ASS 可设字体文件、描边、位置 |
| 配置 | pydantic-settings + `config.json` + 环境变量 | — | 密钥只走环境变量 |
| CLI | Typer | ≥ 0.12 | 命令分组清晰、自带 help |
| 日志 | 标准库 `logging` + JSON 行格式 | — | 结构化、可检索；不额外引 loguru |
| 实时事件 | 进程内事件总线 + SQLite `agent_events` + SSE | — | 浏览器原生 EventSource，断线按 Last-Event-ID 补发 |
| Web 后端 | FastAPI + Uvicorn（REST + SSE + 媒体 Range 流式） | — | 全量交付内置控制台 |
| Web 前端 | Vue 3 + TypeScript + Vite + Pinia + Vue Router + Element Plus | — | 单集工作台 / 画廊 / 轨迹 / 报表 SPA |
| 检索 | SQLite FTS5（trigram，支持中文子串） | 内置 | Canon 事实库关键词检索；本地向量检索可选 |
| 测试 | pytest + pytest-asyncio + respx | — | 接口 mock + SQLite 临时库 |
| 代码质量 | ruff + mypy | — | 静态检查 |

### 3.1 DeepSeek 文本能力使用策略（无 pro 版）

| 任务 | 模型 | 参数策略 | 兜底 |
|------|------|----------|------|
| 大纲 / 正文续写 | `deepseek-flash` | `temperature=0.7`，`max_tokens=4096` | few-shot 示例 + 人设卡强约束 |
| 分镜转换（JSON） | `deepseek-flash` | `json_mode=True`，`temperature=0.2`，`max_tokens=8192` | 校验修复循环 3 次 |
| 人设校验 / 台词精修（质量敏感） | `deepseek-flash` | **思考模式**（`reasoning_effort="high"`，此时 `temperature` 等参数无效，代码中不传） | 校验失败退回人工 |
| `model_high` 配置 | 留空即回退 `model` | — | 将来有 pro 只改配置 |

---

## 4. 中间件与基础设施选型

**结论：不引入任何外部中间件进程**。全部用"嵌入式组件 + 本地文件系统"替代，如下来源对照：

| 常规中间件 | 本方案替代方案 | 说明 |
|-----------|---------------|------|
| 消息队列（RabbitMQ / Kafka） | SQLite `scene_stage_state` 表 + 调度器轮询/内存队列 | 单机单进程；任务领取用条件 UPDATE 保证幂等 |
| 分布式任务框架（Celery / RQ） | 自研 asyncio 阶段调度器 + 信号量并发控制 | 无 broker 进程；重启即续跑 |
| 关系数据库（MySQL / PG） | SQLite 3（WAL） | 单写多读；`PRAGMA busy_timeout` 防锁等待 |
| 缓存（Redis） | 本地 `cache/` 目录 + `cache_entries` 表（内容哈希键） | 图片 / 音频 / LLM 输出按哈希命中复用 |
| 对象存储（OSS / MinIO） | 本地目录 `project/episodes/...` | 素材归档即目录结构（见总方案 3.5.3） |
| 媒体处理服务 | ffmpeg 子进程（`asyncio.create_subprocess_exec`） | 调用前 `ffprobe` 校验输入 |
| 实时事件推送 | 进程内事件总线 + `agent_events` 表 + SSE | 无需 WebSocket 服务 / Redis pub/sub |
| Agent 运行时 / 工具网关 | 单进程内 asyncio 协程 + 检查点表 | 不依赖 LangChain 等重型框架；核心循环约 200 行、完全可控 |
| 配置中心 | `config.json` + 环境变量 | 密钥不进文件 |
| 日志/监控（ELK） | JSON 行日志 `logs/` + `api_calls` 表做费用报表 | `agent-video budget report` 生成统计 |
| Web 服务 | Uvicorn + FastAPI（控制台 REST + SSE + 媒体流式） | 与调度器共享 SQLite；默认仅监听 127.0.0.1 |

### 4.1 SQLite 作为队列与状态库的正确用法

```sql
-- 连接初始化（每次新建连接执行）
PRAGMA journal_mode = WAL;      -- 读写并发
PRAGMA synchronous = NORMAL;    -- 性能与可靠平衡
PRAGMA busy_timeout = 5000;     -- 锁等待 5s
PRAGMA foreign_keys = ON;

-- 领取任务：条件更新保证同一镜头同一阶段只被一个 worker 领取
UPDATE scene_stage_state
   SET status = 'RUNNING', updated_at = :now
 WHERE scene_id = :scene_id AND stage = :stage
   AND status IN ('PENDING', 'RETRYING');
-- rowcount == 1 即领取成功，否则跳过
```

- **单写者原则**：所有写事务经进程内一把 `asyncio.Lock` 串行化，事务用 `BEGIN IMMEDIATE`
- **崩溃恢复**：进程启动时把所有 `RUNNING` 重置为 `RETRYING`（再走重试逻辑），因为只有本进程是唯一写者
- **读写分离**：只读查询（状态展示、报表）不与写锁互斥（WAL 允许）

### 4.2 何时才升级中间件（触发条件）

| 触发条件 | 升级动作 |
|----------|----------|
| 同时运行多个项目且单集耗时不可接受 | 保持 SQLite，加多进程 worker（需改为文件锁或独立写者进程） |
| 多机并行（未来扩容） | SQLite → PostgreSQL；内存队列 → Redis + Celery/RQ |
| 单集数万张图/素材要做远端分发 | 本地目录 → 对象存储（OSS/MinIO） |
| 管理台访问量上来 | Uvicorn 多 worker + 只读副本 |

在单机自用阶段以上均不需要。

---

## 5. 工程结构与模块划分

```
agent-video/
├── pyproject.toml
├── uv.lock
├── README.md
├── config.example.json
├── src/agent_video/
│   ├── __init__.py
│   ├── cli.py                    # Typer 命令入口
│   ├── config.py                 # Settings（pydantic-settings）
│   ├── logging_setup.py          # JSON 日志初始化
│   ├── errors.py                 # 错误分类（见 6.11）
│   ├── models/
│   │   ├── enums.py              # ShotType / CameraMove / DialogueType / Stage / Status
│   │   ├── scene.py              # Scene / Dialogue / CharacterInScene
│   │   ├── character.py          # CharCard / VoiceProfile
│   │   └── provider_io.py        # ImageRequest / VideoRequest / TTSRequest 及返回
│   ├── db/
│   │   ├── database.py           # 连接、PRAGMA、单写锁、事务
│   │   ├── migrations.py         # 版本化 DDL 执行
│   │   └── repo.py               # tasks/scenes/assets/api_calls/cache 仓储
│   ├── llm/
│   │   ├── client.py             # DeepSeekClient（重试/用量记账/思考模式）
│   │   ├── prompts.py            # 7.1~7.2 提示词模板
│   │   ├── schemas.py            # 分镜 JSON 的 pydantic 模型
│   │   └── text_engine.py        # outline/chapter/storyboard/verify_persona
│   ├── providers/
│   │   ├── base.py               # ImageProvider / VideoProvider / TTSProvider 协议
│   │   ├── registry.py           # 按 config.providers.*.provider 构建实例
│   │   ├── image_wanxiang.py
│   │   ├── image_jimeng.py
│   │   ├── video_minimax.py
│   │   ├── video_vidu.py
│   │   ├── tts_volcengine.py
│   │   └── tts_local.py          # CosyVoice/本地占位
│   ├── pipeline/
│   │   ├── orchestrator.py       # 任务级流程推进
│   │   ├── scheduler.py          # 阶段 worker 池 + 信号量
│   │   ├── stages/
│   │   │   ├── text.py
│   │   │   ├── tts.py
│   │   │   ├── image.py
│   │   │   ├── video.py
│   │   │   └── compose.py
│   │   └── budget.py             # 预算守卫 + 报价表
│   ├── agents/                   # 多 Agent 架构（见 Agent 架构文档）
│   │   ├── runtime.py            # 有界 tool-calling 循环 + 检查点
│   │   ├── supervisor.py         # Supervisor 编排 + 门禁 + 升级人工
│   │   ├── memory.py             # ContextBuilder / Canon / FTS5 检索
│   │   └── specs/                # 各专职 Agent 定义（提示词 / 工具白名单 / 输出 schema）
│   ├── tools/
│   │   ├── gateway.py            # Tool Gateway：权限 / 预算 / 限流 / 熔断 / 幂等 / 审计
│   │   └── registry.py           # 工具清单与 args schema
│   ├── api/
│   │   ├── app.py                # FastAPI 应用 + SSE + 媒体流式
│   │   └── routes/               # episodes / scenes / approvals / runs / costs / settings
│   ├── events/
│   │   └── bus.py                # 事件持久化 + 订阅 + SSE 补发
│   ├── media/
│   │   ├── ffmpeg.py             # 子进程封装、超时、错误提取
│   │   ├── probe.py              # ffprobe 封装（时长/分辨率/流）
│   │   ├── timeline.py           # 镜头时长与累计时间轴计算
│   │   ├── kenburns.py           # Ken Burns filter 生成
│   │   ├── subtitle.py           # ASS/SRT 生成
│   │   └── audio.py              # 台词拼接、气口、混音 filter
│   ├── storage/
│   │   ├── paths.py              # 项目目录约定与路径校验
│   │   └── cache.py              # 内容哈希缓存
│   └── web/                      # Vue 3 + Vite 前端工程（全量交付）
│       ├── src/                  # 8 个页面 + 组件 + stores
│       └── dist/                 # 构建产物，由 FastAPI 托管
└── tests/
    ├── conftest.py               # 临时 SQLite、fake providers
    ├── unit/...
    └── integration/...
```

依赖方向：`cli → pipeline → (llm, providers, media, db, storage)`，`models` 为纯数据层无外部依赖。所有网络调用只出现在 `llm/` 和 `providers/`。

---

## 6. 核心模块实现设计

### 6.1 配置与密钥管理

- `config.py` 用 pydantic-settings 加载 `config.json`，环境变量覆盖（前缀 `AV_`）
- 密钥只从环境变量读取：`api_key_env` 字段存的是**变量名**，不是密钥本身
- 加载时校验：必需字段、枚举合法性、`model_high` 为空自动回退 `model`、`concurrency ≥ 1`、`max_retry ≥ 1`、预算单位明确
- `.env` 文件仅本地开发使用，加入 `.gitignore`；日志中所有密钥做脱敏（`***`）

```python
# 关键校验逻辑示意
class ProviderConfig(BaseModel):
    provider: str
    model: str | None = None
    model_high: str | None = None
    api_key_env: str
    concurrency: int = 2
    model_config = ConfigDict(extra="forbid")

class TextProviderConfig(ProviderConfig):
    base_url: str = "https://api.deepseek.com"
    timeout_sec: int = 120
    max_retry: int = 3

    @property
    def high_model(self) -> str:
        return self.model_high or self.model  # 无 pro 时回退 flash
```

### 6.2 DeepSeek 文本引擎

`llm/client.py` 职责：请求构造、重试、JSON 模式、思考模式、用量入库、key 脱敏。

```python
class DeepSeekClient:
    def __init__(self, cfg: TextProviderConfig, repo: Repo, budget: BudgetGuard):
        self.client = AsyncOpenAI(
            api_key=os.environ[cfg.api_key_env],
            base_url=cfg.base_url,
            timeout=cfg.timeout_sec,
            max_retries=0,  # 重试由 tenacity 统一控制，便于记账
        )
        self.repo = repo
        self.budget = budget
        self.cfg = cfg

    async def chat(
        self,
        sys_prompt: str,
        user_content: str,
        *,
        task_id: str,
        scene_id: str | None = None,
        stage: str = "TEXT",
        high_quality: bool = False,
        json_mode: bool = False,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> str:
        model = self.cfg.high_model if high_quality else self.cfg.model
        kwargs: dict = {}
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
            temperature = min(temperature, 0.2)
        elif high_quality:
            # 思考模式：V4 系列通过 reasoning_effort 开启；此时 temperature 等参数无效，不传
            kwargs["reasoning_effort"] = "high"
        else:
            kwargs["temperature"] = temperature

        async def _call():
            resp = await self.client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_content},
                ],
                max_tokens=max_tokens,
                **kwargs,
            )
            return resp

        async def _do():
            await self.budget.check(task_id, stage, model)
            resp = await self._retry(_call)   # tenacity: 3 次，指数退避 + 抖动
            u = resp.usage
            await self.repo.record_api_call(
                task_id=task_id, scene_id=scene_id, stage=stage,
                provider="deepseek", model=model,
                tokens_in=u.prompt_tokens, tokens_out=u.completion_tokens,
                cache_hit_tokens=getattr(u, "prompt_cache_hit_tokens", 0),
            )
            return resp.choices[0].message.content

        return await _do()
```

要点：

- **前缀缓存**：System Prompt 拼接顺序固定为「分镜/续写角色指令 → 人设卡 → 世界观 → 总大纲摘要 → 最近章节摘要」，前缀稳定不变；用 `prompt_cache_hit_tokens` 字段可在 `api_calls` 中核对命中情况
- **重试范围**：仅重试超时、连接错误、429、5xx；4xx（400/401/402）不重试
- **思考模式**：只在 `verify_persona` / `refine_dialogue` 这类低频质量敏感调用上开，避免拉高耗时和费用
- **`max_tokens` 必须显式传**：分镜 8192，正文 4096

### 6.3 分镜 Schema 校验与修复

`llm/schemas.py` 用 pydantic 严格校验，`text_engine.storyboard` 走「解析 → 校验 → 修复重问」循环：

```python
class Dialogue(BaseModel):
    speaker: str | None = None
    type: Literal["dialogue", "narration", "inner"]
    emotion: str = "平静"
    text: str = Field(min_length=1)

class CharacterInScene(BaseModel):
    name: str
    pose: str
    expression: str
    costume: str

class Scene(BaseModel):
    episode_id: str
    scene_index: int = Field(ge=1)
    scene_id: str
    duration_sec: float = Field(gt=0, le=60)
    shot_type: Literal["close_up", "medium_shot", "wide_shot", "over_shoulder"]
    camera_move: Literal[
        "static", "slow_pan_left", "slow_pan_right", "zoom_in", "zoom_out", "parallax"
    ]
    characters: list[CharacterInScene]
    scene_description: str
    image_prompt: str = Field(min_length=10)
    dialogues: list[Dialogue] = Field(default_factory=list)
```

校验后处理（不信任 LLM 的编号）：

1. 强制 `scene_index` 按数组顺序重排为 1..N，`scene_id = f"{episode_id}_sc{i:03d}"`
2. 逐字段做约束检查；`image_prompt` 若出现画风前缀关键词（简单黑名单如 `anime style`）记录警告并交给生图阶段去重
3. 解析失败 / 校验失败 → 第 2 次重试时把 pydantic 的错误信息追加到 user 消息中（"上次输出不合法：…，请修正后重新输出 JSON"），温度降到 0.1；最多 3 次；都失败抛 `ContentValidationError`，任务标记 `FAILED_MANUAL`
4. 超长章节（> 3000 字）按章节前文分块多次调用时，携带上一块的最后一个镜头作为衔接上下文

### 6.4 Provider 适配层

三个协议（`providers/base.py`），统一"输入 → 落盘文件 + 用量"的契约：

```python
class ImageProvider(Protocol):
    name: str
    async def generate(self, req: ImageRequest) -> ImageResult: ...

class VideoProvider(Protocol):
    name: str
    async def generate(self, req: VideoRequest) -> VideoResult: ...

class TTSProvider(Protocol):
    name: str
    async def synthesize(self, req: TTSRequest) -> AudioResult: ...
```

请求 / 结果模型（`models/provider_io.py`）：

```python
class ImageRequest(BaseModel):
    scene_id: str
    prompt: str                      # = art_style_prefix + ", " + scene.image_prompt
    reference_images: list[Path]     # 角色基准图
    reference_hints: list[str]       # 角色名 → 位置/权重提示（多角色同框）
    aspect_ratio: str                # "9:16"
    resolution: str                  # "1080x1920"
    output_path: Path

class VideoRequest(BaseModel):
    scene_id: str
    image_path: Path
    camera_move: str
    motion_prompt: str | None        # 适配层内部生成
    target_duration_sec: float       # 来自 TTS 实际时长
    duration_bucket_sec: int         # ≥ target 的最小可用档位
    output_path: Path

class TTSRequest(BaseModel):
    scene_id: str
    line_index: int
    text: str
    voice_id: str
    emotion: str | None
    speed: float
    volume: float
    output_path: Path
```

统一实现要求：

- **超时**：连接 10s、请求 120s（TTS/生图）、视频生成用"提交 + 轮询"模式，轮询间隔 5s，总超时 20 分钟
- **错误归一**：把各供应商的错误码映射为 `TransientError / RateLimitError / PermanentError / ContentPolicyError`（见 `errors.py`）
- **限流**：每个 provider 实例持有 `asyncio.Semaphore(cfg.concurrency)`，并发数来自配置
- **记账**：结果里带回 `cost_est`（按配置报价表折算）写入 `api_calls`
- **下载**：响应中的临时 URL 下载到 `output_path` 后校验（图片：Pillow 打开 + 尺寸；音频：ffprobe 时长 > 0；视频：ffprobe 有视频流）

**时长档位选择**（视频）：

```python
def pick_bucket(target_sec: float, options: list[int]) -> int:
    for o in sorted(options):
        if o >= target_sec:
            return o
    return max(options)  # 超出最大档位则用最大档位 + 合成阶段处理
```

各 provider 的 `duration_options` 来自配置（如 MiniMax H3：`[4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]`；Hailuo 2.3：`[6, 10]`）。

`camera_move → motion_prompt` 映射表内置于适配器基类，各 provider 可覆盖为具体运镜参数。

### 6.5 TTS 与时间轴引擎

**执行顺序（audio-first）**：TTS 阶段先于生图 / 视频。

处理流程（对每个镜头）：

1. 遍历 `scene.dialogues`，逐条调 TTS → `episodes/ep01/audio/{scene_id}_d{NN}.wav`
   - `voice_id` 查 `voice_profiles.json[char.voice_type]`（通过角色的 `voice_type`）
   - 缓存键：`sha256(text + voice_id + emotion + speed + volume + provider)`，命中直接复用文件
   - `speaker == null`（旁白）用配置的 `narrator_voice_type`
2. `ffprobe` 取每条音频实际时长 `d_i`
3. 镜头时长：`scene_duration = max(MIN_SHOT_SEC, Σd_i + pause*(len(lines)-1) + TAIL_PAD)`；无台词镜头用 `scene.duration_sec` 兜底（配置 `MIN_SHOT_SEC = 2.0`，`pause = 0.3`，`TAIL_PAD = 0.3`）
4. 拼接镜头音频 → `{scene_id}_vo.wav`（`concat=n=N:v=0:a=1`；单条时直接复制），并写入每条台词的起止时间到 `assets.meta_json`
5. 写回 `scenes.final_duration_sec`，写 `assets(kind=tts, variant=vo, duration_sec, meta_json)`

```python
@dataclass
class LineTiming:
    line_index: int
    start: float
    end: float
    text: str
    type: str

def build_scene_timeline(line_durations: list[float], pause: float, tail_pad: float,
                         min_shot: float) -> tuple[list[LineTiming], float]:
    t = 0.0
    out: list[LineTiming] = []
    for i, d in enumerate(line_durations):
        out.append(LineTiming(i, t, t + d, "", ""))  # text/type 由调用方填充
        t += d + (pause if i < len(line_durations) - 1 else 0.0)
    total = max(min_shot, t + tail_pad)
    return out, total
```

整集时间轴：按 `scene_index` 累加 `final_duration_sec`，得到每个镜头及每条台词在成片中的绝对时间，供字幕生成使用。

### 6.6 生图与角色一致性

- **基准图链路**（项目初始化时执行，人工确认）：
  1. `character base --name hero`：用 `appearance + default_costume` 生成定妆图 `characters/hero/base/hero_design.png`
  2. 以定妆图作 `reference_images` 衍生 `front.png / side.png / half_body.png / full_body.png` 及常用表情
  3. 保存确认状态到 `char_card.json`（`base_images`、`costume_images`）
- **分镜生图**：`prompt = f"{art_style_prefix}, {scene.image_prompt}"`（画风前缀只在此处拼接一次）；`reference_images` 取自 `scene.characters[*].name → char_card.base_images[0..1] + costume_images[costume][0]`，按出场顺序传入
- **多角色同框**：`reference_hints` 形如 `["男主: 画面左侧主体", "女主: 画面右侧主体"]`，适配器按平台能力决定是否追加到 prompt 尾部；平台不支持多参考图时降级为仅主角参考图 + 其余角色纯文本描述
- 输出：`episodes/ep01/images/{scene_id}.png`；Pillow 校验宽高比与最小尺寸，不合法重试

### 6.7 动态化（视频生成 + Ken Burns）

- **接口**：`pipeline/stages/video.py` 先查配置 `video.enabled` 与 Provider 健康状态：
  - `false`，或主 / 备视频 API 均不可用（熔断 / 超时）→ 自动降级本地 `media/kenburns.py`，对静态图生成 Ken Burns 片段（标记 `DEGRADED`）
  - `true` 且健康 → 调 `VideoProvider.generate`（failover 链），按 6.4 选择时长档位，下载后 `ffmpeg -t {scene_duration}` 裁剪并统一转码
- **Ken Burns filter 生成**（按 `camera_move` 输出 zoompan 参数）：

```python
def kenburns_filter(move: str, duration: float, fps: int = 24,
                    out_w: int = 1080, out_h: int = 1920) -> str:
    frames = round(duration * fps)
    base = f"scale={out_w * 2}:{out_h * 2}"
    if move == "static":
        z = "min(1.0+0.0004*on,1.08)"
        x, y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif move == "zoom_in":
        z = f"min(1.0+{0.12/max(frames,1)}*on,1.15)"
        x, y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif move == "zoom_out":
        z = f"max(1.15-{0.12/max(frames,1)}*on,1.0)"
        x, y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif move == "slow_pan_right":
        z = "1.12"
        x, y = f"(iw-iw/zoom)*(on/{max(frames,1)})", "ih/2-(ih/zoom/2)"
    elif move == "slow_pan_left":
        z = "1.12"
        x, y = f"(iw-iw/zoom)*(1-on/{max(frames,1)})", "ih/2-(ih/zoom/2)"
    else:  # parallax：放大 + 缓动平移模拟纵深
        z = f"min(1.08+0.0006*on,1.2)"
        x, y = f"(iw-iw/zoom)/2+sin(on/{max(frames,1)}*PI)*40", "ih/2-(ih/zoom/2)"
    return (
        f"{base},zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={out_w}x{out_h}:fps={fps},"
        f"format=yuv420p"
    )
```

- **周期抖动规避**：zoompan 用 `on`（输出帧号）计算而非累加 `zoom+`，避免逐帧误差漂移
- 输出统一：`episodes/ep01/videos/{scene_id}.mp4`（无音轨，H.264，24fps，1080x1920，yuv420p）

### 6.8 字幕生成

- 输入：整集时间轴 + 每条台词的 `text/type/speaker`
- 同时产出两种：
  - `subs/ep01.ass`：用于烧录（可设置字体文件、字号、描边、位置、边距、旁白样式）
  - `subs/ep01.srt`：用于对外交付/平台上传
- 长句断行：按标点优先、每行不超过 `max_chars_per_line`（默认 14 个汉字），最多 2 行，超出时拆成两个时间片段
- 时间格式：SRT `HH:MM:SS,mmm`；ASS `H:MM:SS.cc`

ASS 头部样式由 `config.subtitle_config` 渲染：

```python
def render_ass_header(cfg: SubtitleConfig, play_res_x: int, play_res_y: int) -> str:
    font_name = Path(cfg.font_file).stem
    return f"""[Script Info]
ScriptType: v4.00+
PlayResX: {play_res_x}
PlayResY: {play_res_y}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BorderStyle, Outline, Alignment, MarginV
Style: Default,{font_name},{cfg.font_size},&H00FFFFFF,&H00000000,1,3,2,{int(play_res_y * 0.08)}
Style: Narration,{font_name},{cfg.font_size},&H00E0E0E0,&H00000000,1,3,8,{int(play_res_y * 0.08)}
"""
```

### 6.9 ffmpeg 合成引擎

`media/ffmpeg.py` 封装：所有命令通过 `asyncio.create_subprocess_exec` 执行，捕获 stderr 末尾 200 行，异常抛 `FFmpegError`；统一带 `-hide_banner -loglevel error -y`。

**步骤 A：片段归一化**（`compose.py` 中逐镜头执行，所有输出参数一致才能用 concat demuxer）：

```
ffmpeg -hide_banner -loglevel error -y -i raw.mp4 \
  -vf "fps=24,scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,format=yuv420p" \
  -t {scene_duration} -an -c:v libx264 -preset medium -crf 18 \
  episodes/ep01/videos/{scene_id}.norm.mp4
```

**步骤 B：镜头拼接**（`cwd = episodes/ep01/videos/`，列表文件用相对文件名避免 Windows 路径问题）：

```
# concat.txt 按 scene_index 顺序列出 *.norm.mp4
ffmpeg -hide_banner -loglevel error -y -f concat -safe 0 -i concat.txt \
  -c copy video_full.mp4
```

**步骤 C：人声轨拼装**：按镜头顺序把各 `{scene_id}_vo.wav` 用 concat demuxer 拼成 `voice_full.wav`（采样率/声道在 TTS 阶段已统一为 48kHz 双声道）。

**步骤 D：音效轨与 BGM 轨**：按场景标签从本地素材库取 `sfx` / `bgm` 片段，用 `adelay` 放在镜头起始时间，`apad`/`atrim` 对齐到总时长。

**步骤 E：整集字幕烧录 + 终混导出**（一条命令完成烧录与混音，避免多次编码）：

```
# cwd = episodes/ep01/subs/  umask: ass 路径用相对文件名，规避 Windows 盘符冒号转义
ffmpeg -hide_banner -loglevel error -y \
  -i ../video_full.mp4 -i ../voice_full.wav -i ../audio/sfx_full.wav -i ../audio/bgm_full.wav \
  -filter_complex "
    [0:v]ass=ep01.ass[v];
    [1:a]aresample=48000,volume=1.0[voice];
    [2:a]aresample=48000,volume=0.7[sfx];
    [3:a]aresample=48000,volume=0.35[bgm];
    [bgm][voice]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=300[bgmduck];
    [voice][sfx][bgmduck]amix=inputs=3:duration=first:dropout_transition=0,alimiter=limit=0.95[aout]
  " \
  -map "[v]" -map "[aout]" -c:v libx264 -preset medium -crf 18 -pix_fmt yuv420p \
  -c:a aac -b:a 192k -ar 48000 -movflags +faststart \
  ../output/ep01_1080p.mp4
```

**步骤 F：720p 压缩版**：`scale=720:1280` 重编码一次（`-crf 23`），生成 `ep01_720p.mp4`。

注意事项：

- **Windows 路径**：所有 ffmpeg 调用都设 `cwd` 为工作目录、参数用相对路径；确实需要绝对路径时用正斜杠并把盘符冒号转义（`C\:/...`）
- **字体**：ASS 的 Fontname 由 `font_file` 的 stem 决定，确保 `simhei.ttf` 位于系统字体目录或通过 `fontsdir` 选项指定目录
- **并发**：合成阶段串行执行（同一集内逐镜头归一化可并发 2~4 个子进程，但终混/导出单进程）
- **失败清理**：每个产物先写临时文件（`.tmp` 后缀）再原子 rename，避免半成品被下游读到

### 6.10 任务调度器与状态机实现

**阶段推进**（`pipeline/orchestrator.py`）：

```
approve 之后：
  TTS 阶段   → 所有镜头 stage_state[TTS] 变 DONE → tasks.status = TTS_DONE
  IMAGE 阶段 → tasks.status = IMAGE_DONE
  VIDEO 阶段 → tasks.status = VIDEO_DONE
  COMPOSE 阶段（集级，非镜头级）→ tasks.status = DONE
```

- 每个阶段启动时查询该阶段 `PENDING/RETRYING` 的镜头，用 `asyncio.TaskGroup` + 阶段信号量并发执行
- 任一镜头失败不中断其他镜头；阶段结束后有失败镜头 → 任务置 `PARTIAL_FAILED`，`agent-video episode run` 再次执行只补跑失败/未完成镜头
- 集级失败（文本 / 合成）→ `FAILED`
- **预算超限**：`BudgetGuard.check` 抛 `BudgetExceeded` → 捕获后任务置 `PAUSED`，释放调度器
- **优雅退出**：收到 Ctrl+C / SIGTERM 时取消运行中的任务，等待已领取镜头的状态回滚（置回 `RETRYING`）再退出

**级联失效**（`episode edit-scene` / 审核修改时）：

```python
def apply_scene_edit(repo, scene_id: str, new_shot: Scene) -> None:
    new_hash = sha256(canonical_json(new_shot)).hexdigest()
    old_hash = repo.get_scene_hash(scene_id)
    if new_hash == old_hash:
        return
    with repo.tx():
        repo.update_scene(scene_id, new_shot, new_hash)
        repo.delete_assets(scene_id)                      # 清掉 tts/image/video/clip 产物
        repo.reset_stage_states(scene_id, to="PENDING")   # 四个阶段全部回 PENDING
        repo.reset_scene_status(scene_id, to="PENDING")
        repo.unapprove_task(task_id)                      # 需要重新审核
```

> 优化预留：后续可只保留语义未变的上游产物（例如仅改 `camera_move` 时复用 TTS 与图片），当前版本统一全量重跑，逻辑简单且不会出现脏复用。

### 6.11 重试、错误分类与预算守卫

**错误分类**（`errors.py`）：

| 类别 | 例子 | 重试 | 后续动作 |
|------|------|------|----------|
| `TransientError` | 超时、连接重置、5xx | 是（退避 1s/4s/16s + 抖动） | 超过 `max_retry` → `FAILED_MANUAL` |
| `RateLimitError` | 429 / QPS 限制 | 是（优先按 Retry-After） | 同上；同时触发该 provider 信号量临时降半 |
| `ContentValidationError` | 分镜 JSON 不合法、图片尺寸异常、音频 0 秒 | 是（带修正提示重问） | 同上 |
| `ContentPolicyError` | 供应商内容审核拒绝 | 一次提示词改写后重试 | 仍拒绝 → `FAILED_MANUAL` 并记录原因 |
| `PermanentError` | 401/402/400 参数错误 | 否 | 直接 `FAILED_MANUAL` |
| `BudgetExceeded` | 预算守卫拦截 | 否 | 任务 `PAUSED` |

**重试计数**：`scene_stage_state.retry_count` 按「镜头 + 阶段」累计；每次进入 `RUNNING` 前检查 `retry_count < max_retry`。

**预算守卫**（`pipeline/budget.py`）：

```python
class BudgetGuard:
    async def check(self, task_id: str, stage: str, model: str) -> None:
        t = await self.repo.get_task(task_id)
        est = self.pricer.worst_case(stage, model)       # 本次调用最坏估算
        if t.budget_limit is not None and t.cost_actual + est > t.budget_limit:
            await self.repo.set_task_status(task_id, "PAUSED")
            raise BudgetExceeded(task_id, t.cost_actual, t.budget_limit)
```

- 报价表在 `config.json` 的 `pricing` 字段维护（见第 9 章），乘以 1.2~1.4 重试冗余系数作为预留
- 每次调用结束 `record_api_call` 在同一事务内更新 `tasks.cost_actual`
- `budget report --daily/--monthly` 从 `api_calls` 聚合

### 6.12 缓存与幂等

| 对象 | 缓存键 | 存储位置 |
|------|--------|----------|
| TTS 音频 | `sha256(text+voice+emotion+speed+volume+provider)` | `cache/tts/<key>.wav` + `cache_entries` 表 |
| 生图 | `sha256(prompt+ref_image_hashes+provider+model+size)` | `cache/image/<key>.png` |
| 视频 | `sha256(image_hash+camera_move+bucket+provider+model)` | `cache/video/<key>.mp4` |
| LLM 非流式输出 | `sha256(model+params+messages)`（仅用于草稿类，分镜默认关缓存） | `cache/llm/<key>.json` |

- 幂等核心在数据库状态：`scene_stage_state.status == DONE` 直接跳过，不重新调 API
- 产物文件名带内容哈希前缀可防覆盖：如 `{scene_id}_{hash8}.png`；DB 的 `assets` 表记录当前有效版本
- 启动时扫描 DB 中 `DONE` 但文件缺失的产物，回滚该阶段为 `PENDING`（修复磁盘被手动清理的情况）

### 6.13 人工审核门与 CLI

审核门实现为任务上的状态开关：`tasks.approved_at IS NULL` 时，`episode run` 停在 `TEXT_DONE` 不继续。

审核操作：

- `episode review ep01`：终端输出分镜表格（镜头号、景别、运镜、台词、时长预估），同时导出 `episodes/ep01/script.json` 供编辑
- 审核人可直接改 `script.json` 后 `episode approve ep01 --from script.json`：导入时逐镜头比对 `content_hash`，变化的镜头走 6.10 的级联失效
- `episode approve ep01`：置 `approved_at`，开始 TTS 及之后阶段

其余命令见第 8 章。

### 6.14 Web 控制台（全量交付内置）

- 前端：Vue 3 + TypeScript + Vite + Pinia + Vue Router + Element Plus（SPA，构建产物由 FastAPI 托管）；后端：FastAPI REST + SSE + 媒体流式接口
- 8 个页面：总览 Dashboard / 角色与世界观 / 单集工作台（分镜在线编辑、拖拽排序、审核、实时进度）/ 成片与导出 / 运行与轨迹（Agent Step 时间线）/ 费用报表 / 审批中心 / 设置（供应商与 failover、备份、doctor）
- 实时进度：原生 EventSource 订阅 `/api/events`（SSE），断线按 `Last-Event-ID` 从 `agent_events` 表补发
- 体验细节：镜头详情抽屉（产物预览 + Agent 决策轨迹 + 一键重跑）、失败原因人话翻译、快捷键（A 通过 / R 重跑 / J·K 切换）、首启引导、URL 深链
- 启动：`agent-video serve --host 127.0.0.1 --port 8000`，仅本机监听；局域网 / 手机访问需 `AV_AUTH_TOKEN`
- 完整页面交互、API 清单与体验验收标准见《agent-video-Agent架构与全量交付设计.md》第 8 章

### 6.15 媒体预览服务（页面"快速打开"的实现）

本地文件即可做到页面秒开，**不需要 OSS / MySQL**；实现要点：

- **静态流式路由**：`GET /media/{episode}/images/{scene_id}.png`、`/videos/...`、`/audio/...` 等，用 `FileResponse` 直吐本地文件；路径经 `Path.resolve()` 校验必须位于项目根目录内，防目录穿越（禁止 `..`）
- **HTTP Range**：视频响应支持 `Range: bytes=...` 返回 `206 Partial Content`，`<video>` 才能拖动进度条和边下边播（新版 Starlette `FileResponse` 已支持，否则自实现 Range 解析）
- **缩略图**：合成阶段用 ffmpeg 抽帧生成 320px 宽的缩略图（WebP/PNG）存 `cache/thumbs/{scene_id}.jpg`；画廊只加载缩略图 + `loading="lazy"`，点击后再加载原图/视频
- **媒体标签**：`<img>` 懒加载；`<video preload="metadata" poster="缩略图">`；`<audio preload="none">`
- **缓存头**：产物文件名/内容带哈希 → `Cache-Control: public, max-age=31536000, immutable`；列表与状态 JSON 用 `Cache-Control: no-cache`
- **视频首帧**：上传/生成后同步生成 poster 图，避免 `<video>` 加载时黑屏
- **安全与暴露面**：默认只监听 `127.0.0.1`；如需局域网 / 手机访问，加简易 Token 校验（`?token=` 或 Cookie）或通过 Tailscale 组网访问，不要直接对公网开放
- **何时才需要 OSS**：公网分享、多设备远程、团队协作、CDN 分发时；届时 `storage_backend=oss`，产物上传为对象、`assets.file_path` 存 object key、页面返回签名 URL / CDN 地址，DB 与接口协议不变

### 6.16 多 Agent 架构（全量交付内置）

> 完整设计（角色清单、运行时、Tool Gateway、记忆、护栏、高可用、UX、扩展 DDL 与配置）见《agent-video-Agent架构与全量交付设计.md》。此处给出与本文其他模块的衔接摘要。

**模式**：确定性编排骨架 + 受控多 Agent。

- **Supervisor（编排器）**：推进状态机、派单、校验提案（Proposal → Validate → Apply）、门禁、预算、异常升级人工；仅异常分派时可选调用一次 LLM 并带兜底规则
- **8 个专职 Agent**：Showrunner / Writer / Storyboard / Critic / ArtDirector / AudioDirector / VideoDirector / Compose；各自有声明式 `AgentSpec`（system prompt 引用、工具白名单、输出 pydantic schema、model=`deepseek-flash`、max_steps / max_tokens / max_cost）
- **有界 tool-calling 循环**：基于 DeepSeek OpenAI 兼容 `tools` / `tool_calls`；每步落检查点（`checkpoints` 表），崩溃后可续跑；消息超阈值自动滚动摘要，静态前缀保持稳定以命中缓存
- **Tool Gateway**：所有副作用与外部调用经网关 —— 参数 schema 校验 → 权限矩阵 → 预算预检 → 限流 → 熔断 → 内容哈希幂等缓存 → 执行 / 重试 → 审计（`tool_calls` 表）；Agent 无 shell / 任意文件读写 / 直接写库权限；CriticAgent 无任何写工具与外部调用工具
- **记忆体系**：工作记忆（checkpoint 消息窗口 + 滚动摘要）+ 项目圣经（固定前缀）+ Canon 事实库（`canon_facts` + FTS5 trigram 检索，带冲突检测）+ 情景摘要（每集 / 每镜头）
- **护栏**：Input / Output / Policy / Budget / Human 五道门 + G1 设定确认 / G2 分镜审核 / G3 成片审核三个人工门（`approvals` 表，挂起 / 唤醒工作流）
- **分工**：批量确定性步骤（30 镜头并发 TTS / 生图 / 视频 / 合成）由阶段 Worker 池执行，不消耗 Agent 循环；Agent 负责前置决策、失败诊断、质检与降级判断

与本文原有设计的衔接：

- 6.2 的 `DeepSeekClient` 作为 Agent 循环的底层 LLM 调用层（含重试、用量记账、思考模式）
- 6.3 的 pydantic 分镜 Schema 校验复用为 StoryboardAgent 的 Output Gate 与 `schema.validate` 工具
- 6.4 的 Provider 适配层与 6.9 的 ffmpeg 管线被包装为工具网关中的工具（`image.generate` / `video.generate` / `tts.synthesize` / `compose.run` 等）
- 6.10 的状态机与任务领取逻辑由 Supervisor 复用；6.11 的重试 / 预算 / 错误分类在网关与 Supervisor 两层共用
- 新增表结构的 DDL 见 Agent 架构文档第 9 章，由 `migrations.py` 一次性纳入同一 `tasks.db`

---

## 7. 数据库详细设计

在总方案 3.5.4 基础上补充 `scene_stage_state`、`cache_entries` 与几个实现必需字段。

```sql
-- === 连接初始化 ===
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 5000;
PRAGMA foreign_keys = ON;

-- === 版本管理 ===
CREATE TABLE IF NOT EXISTS schema_version (
  version    INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
);

-- === 任务（集） ===
CREATE TABLE tasks (
  id             TEXT PRIMARY KEY,          -- ep01
  project        TEXT NOT NULL,
  status         TEXT NOT NULL,             -- CREATED/TEXT_GENERATING/TEXT_DONE/TTS_GENERATING/
                                            -- TTS_DONE/IMAGE_GENERATING/IMAGE_DONE/VIDEO_GENERATING/
                                            -- VIDEO_DONE/COMPOSITING/DONE/PARTIAL_FAILED/FAILED/PAUSED
  stage          TEXT,
  budget_limit   REAL,                      -- 单集预算（元）
  cost_actual    REAL NOT NULL DEFAULT 0,
  approved_at    TEXT,                      -- 分镜审核通过时间；NULL 表示未审核
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);

-- === 镜头 ===
CREATE TABLE scenes (
  id                 TEXT PRIMARY KEY,      -- ep01_sc005
  task_id            TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  scene_index        INTEGER NOT NULL,
  status             TEXT NOT NULL,         -- PENDING/TTS_RUNNING/.../DONE/FAILED_MANUAL
  shot_json          TEXT NOT NULL,         -- 分镜单元 JSON 快照
  content_hash       TEXT NOT NULL,         -- 分镜规范 JSON 的 sha256
  final_duration_sec REAL,                  -- TTS 阶段写入：镜头最终时长
  updated_at         TEXT NOT NULL,
  UNIQUE (task_id, scene_index)
);
CREATE INDEX idx_scenes_task_status ON scenes(task_id, status);

-- === 镜头阶段状态（实现级，镜头 × 阶段） ===
CREATE TABLE scene_stage_state (
  scene_id    TEXT NOT NULL REFERENCES scenes(id) ON DELETE CASCADE,
  stage       TEXT NOT NULL,                -- TTS / IMAGE / VIDEO / COMPOSE
  status      TEXT NOT NULL,                -- PENDING/RUNNING/DONE/RETRYING/FAILED/FAILED_MANUAL
  retry_count INTEGER NOT NULL DEFAULT 0,
  last_error  TEXT,
  updated_at  TEXT NOT NULL,
  PRIMARY KEY (scene_id, stage)
);
CREATE INDEX idx_stage_status ON scene_stage_state(stage, status);

-- === 产物 ===
CREATE TABLE assets (
  scene_id     TEXT NOT NULL REFERENCES scenes(id) ON DELETE CASCADE,
  kind         TEXT NOT NULL,               -- tts_line / tts / image / video / video_norm / clip / sfx / sub
  variant      TEXT NOT NULL DEFAULT 'main',-- tts_line 用 d01/d02…；其余 main
  file_path    TEXT NOT NULL,               -- 相对项目根目录
  duration_sec REAL,
  status       TEXT NOT NULL,               -- DONE / INVALID
  meta_json    TEXT,                        -- 如 tts: {"line_timings":[...]}；image: {"provider":..,"seed":..}
  updated_at   TEXT NOT NULL,
  PRIMARY KEY (scene_id, kind, variant)
);

-- === API 调用与计费 ===
CREATE TABLE api_calls (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id      TEXT,
  scene_id     TEXT,
  stage        TEXT NOT NULL,               -- TEXT/TTS/IMAGE/VIDEO
  provider     TEXT NOT NULL,
  model        TEXT,
  units        REAL,                        -- 张 / 条 / 千字 / 秒
  unit_cost    REAL,
  cost_est     REAL NOT NULL DEFAULT 0,
  tokens_in    INTEGER,
  tokens_out   INTEGER,
  cache_hit_tokens INTEGER,                 -- DeepSeek 前缀缓存命中 token
  ok           INTEGER NOT NULL,            -- 1 成功 / 0 失败
  error        TEXT,
  created_at   TEXT NOT NULL
);
CREATE INDEX idx_api_calls_task_time ON api_calls(task_id, created_at);
CREATE INDEX idx_api_calls_time ON api_calls(created_at);

-- === 内容缓存索引 ===
CREATE TABLE cache_entries (
  cache_key  TEXT PRIMARY KEY,              -- sha256(kind + normalized params)
  kind       TEXT NOT NULL,                 -- tts / image / video / llm
  file_path  TEXT NOT NULL,
  meta_json  TEXT,
  created_at TEXT NOT NULL
);
```

约定：

- 时间一律 ISO-8601 UTC 字符串（`2026-12-18T02:00:00Z`），展示时本地化
- 文件路径一律相对项目根目录存储，迁移目录不失效
- `migrations.py` 用 `schema_version` 顺序执行增量 SQL，启动时自动升级
- 状态流转以 `scene_stage_state` 为准，`scenes.status` 是聚合冗余字段，由调度器在每次阶段推进后重算

> **v2.0 扩展表**：Agent 运行（`agent_runs` / `agent_steps` / `checkpoints`）、工具审计（`tool_calls`）、提案（`proposals`）、审批（`approvals`）、Canon 事实库与 FTS5、情景摘要、提示词版本、Worker 心跳、Provider 健康、事件日志（`agent_events`）等表的 DDL 见《agent-video-Agent架构与全量交付设计.md》第 9 章，由 `migrations.py` 一次性纳入同一 `tasks.db`。

### 7.1 存储布局：元数据进库，媒体文件落本地磁盘

**结论：SQLite 只存状态、索引、路径与元数据；文本 / 图片 / 音频 / 视频文件全部存本机磁盘的项目目录，数据库里只记录相对路径。**

| 数据 | 存储位置 | 说明 |
|------|----------|------|
| 任务 / 镜头状态、重试计数、预算 | `tasks.db`（SQLite） | 状态机与断点续跑的依据 |
| 分镜 JSON（每镜头快照） | `tasks.db` 的 `scenes.shot_json` + `episodes/ep01/script.json` 副本 | 文本量很小（单集 < 100KB），两处都存：DB 为准，`script.json` 供人工审核编辑 |
| 提示词、台词、字幕文本 | 分镜 JSON 内 / `episodes/ep01/subs/*.ass|srt` | 由整集时间轴生成 |
| 角色卡、音色表、全局配置 | `characters/*/char_card.json`、`voice_profiles.json`、`config.json` | 人工可编辑，JSON 文件本身就是真相来源 |
| 生图 / 视频 / 音频 / 成片（二进制） | **本机磁盘**项目目录（见下） | 不进 SQLite BLOB：会导致库体积膨胀、备份和 WAL 变慢，且无查询价值 |
| 路径索引 | `assets.file_path`（相对项目根） | 先查 DB 拿路径，再去磁盘读文件 |

```
<project_root>/
├── tasks.db                        # 元数据 / 状态 / 计费，通常几十 KB ~ 几 MB
├── config.json / voice_profiles.json
├── characters/<name>/
│   ├── char_card.json
│   ├── base/*.png                  # 定妆图 + 基准图（~1-3MB/张）
│   └── costume/*.png               # 多服饰参考图
├── episodes/ep01/
│   ├── script.json                 # 分镜文本（可编辑）
│   ├── images/ep01_sc005.png       # 生图（~1-3MB/张）
│   ├── videos/ep01_sc005.mp4       # 动态片段（Ken Burns ~1-3MB，AI 视频 ~5-15MB）
│   ├── audio/                      # TTS 单句 *_d01.wav（48kHz WAV ~100-300KB/句）、vo.wav、sfx、bgm
│   ├── subs/ep01.ass, ep01.srt
│   └── output/ep01_1080p.mp4, ep01_720p.mp4   # 成片 ~10-40MB
├── cache/{tts,image,video,llm}/    # 内容哈希缓存，可随时清理
└── logs/*.jsonl
```

落地约定：

- **体积预估**：单集 30 镜头约 200-600MB（全部降级为 Ken Burns 时约 50-150MB）；100 集约 20-60GB，普通硬盘足够
- **原子写**：所有文件先写 `*.tmp` 再 rename，避免半成品被下游读到
- **相对路径入库**：整个项目目录可整体移动 / 拷贝到其他盘或其他机器，DB 不失效
- **两类清理策略**：`cache/` 按 LRU 清理，`assets` 指向的归档产物不自动清理；磁盘紧张时按集删除 `output/` 外的大文件并保留 `script.json` + DB，可重新生成
- **备份**：只需备份 `tasks.db`（`sqlite3 tasks.db ".backup backup.db"`）+ `episodes/*/script.json` + `characters/*/char_card.json` + `config.json`；媒体文件可由 DB 状态和文本重生成。如需异地备份，用 rclone 同步整个项目目录到 NAS / 网盘即可
- **未来迁移远端存储**：把 `assets.file_path` 解释为对象键（object key）、增加 `storage_backend: local | oss | minio` 配置即可切 OSS/MinIO，数据库结构不变；本地自用阶段不需要

---

## 8. 接口与命令设计

### 8.1 CLI 命令（Typer）

```
agent-video init <dir>                          # 初始化项目目录 + tasks.db + 空配置
agent-video config validate                     # 校验 config.json 与环境变量

agent-video character base --name hero          # 生成定妆图 + 基准图（人工挑选）
agent-video character list

agent-video episode new ep01 --summary "…"      # 创建任务并生成正文 + 分镜 JSON
agent-video episode review ep01                 # 打印分镜表 + 导出 script.json
agent-video episode approve ep01 [--from script.json]
agent-video episode run ep01                    # TTS → IMAGE → VIDEO → COMPOSE（自动续跑）
agent-video episode status ep01                 # 进度表
agent-video episode budget ep01                 # 本集费用明细

agent-video scene show ep01_sc005               # 单镜头详情（产物路径、状态、错误）
agent-video scene edit ep01_sc005 --file s.json # 修改分镜（触发级联失效）
agent-video scene rerun ep01_sc005             # 重跑单镜头（从失效阶段起）

agent-video budget report --daily               # 费用报表
agent-video serve                               # 启动 Web 控制台 + Supervisor（常驻服务）
agent-video worker                              # Worker 进程（阶段执行 + Agent 循环，可多开）
agent-video doctor                              # 环境 / DB / 产物自检
agent-video backup [--restore <file>]           # 备份 / 恢复
```

### 8.2 Provider 适配器接口（Python 契约）

```python
class TTSProvider(Protocol):
    name: str
    async def synthesize(self, req: TTSRequest) -> AudioResult: ...

class AudioResult(BaseModel):
    file_path: Path
    duration_sec: float
    cost_est: float
    raw_meta: dict = {}

class ImageProvider(Protocol):
    name: str
    async def generate(self, req: ImageRequest) -> ImageResult: ...

class ImageResult(BaseModel):
    file_path: Path
    cost_est: float
    raw_meta: dict = {}

class VideoProvider(Protocol):
    name: str
    duration_options: list[int]          # 秒档位，如 [4,6,...,15]；Ken Burns 为 []
    async def generate(self, req: VideoRequest) -> VideoResult: ...

class VideoResult(BaseModel):
    file_path: Path
    bucket_sec: int
    cost_est: float
    raw_meta: dict = {}
```

### 8.3 Web API（FastAPI，全量交付）

> 完整的 REST + SSE + 媒体流式接口清单见《agent-video-Agent架构与全量交付设计.md》§8.4，此处为核心子集。

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/episodes` | 任务列表 + 状态 + 费用 |
| GET | `/episodes/{id}` | 分镜、镜头进度、产物链接 |
| POST | `/episodes/{id}/approve` | 审核通过 |
| PUT | `/scenes/{scene_id}` | 修改分镜（触发级联失效） |
| POST | `/scenes/{scene_id}/rerun` | 重跑单镜头 |
| GET | `/episodes/{id}/preview` | 返回成片路径 / 流式播放 |
| GET | `/budget/report?period=month` | 费用统计 |

---

## 9. 配置模板

```json
{
  "project_name": "project_name",
  "aspect_ratio": "9:16",
  "resolution": "1080x1920",
  "art_style_prefix": "anime style, cinematic lighting, highly detailed",
  "video_fps": 24,
  "max_retry": 3,
  "budget_per_project": 2000,
  "budget_per_episode": 100,
  "budget_unit": "CNY",
  "min_shot_sec": 2.0,
  "providers": {
    "text": {
      "provider": "deepseek",
      "model": "deepseek-flash",
      "model_high": "",
      "base_url": "https://api.deepseek.com",
      "api_key_env": "DEEPSEEK_API_KEY",
      "timeout_sec": 120,
      "max_retry": 3,
      "concurrency": 2
    },
    "image": {
      "provider": "wanxiang",
      "model": "",
      "api_key_env": "IMAGE_API_KEY",
      "concurrency": 4
    },
    "video": {
      "enabled": true,
      "provider": "minimax",
      "model": "MiniMax-H3",
      "duration_options": [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
      "api_key_env": "VIDEO_API_KEY",
      "concurrency": 2
    },
    "tts": {
      "provider": "volcengine",
      "api_key_env": "TTS_API_KEY",
      "voices_file": "voice_profiles.json",
      "narrator_voice_type": "narrator",
      "sample_rate": 48000,
      "concurrency": 4
    }
  },
  "pricing": {
    "text": {
      "deepseek-flash": {"in_per_mtok": 0.5, "out_per_mtok": 2.0, "cache_hit_per_mtok": 0.05}
    },
    "image": {"wanxiang": {"per_call": 0.2}},
    "video": {"minimax": {"MiniMax-H3": {"per_second": 0.25}}},
    "tts": {"volcengine": {"per_1k_chars": 0.1}}
  },
  "paths": {
    "db": "tasks.db",
    "logs": "logs",
    "cache": "cache"
  },
  "tts_config": {
    "speed": 1.0,
    "volume": 0.9,
    "pause_between_lines_sec": 0.3,
    "tail_pad_sec": 0.3
  },
  "subtitle_config": {
    "font_file": "C:/Windows/Fonts/simhei.ttf",
    "font_size": 36,
    "outline_color": "black",
    "position": "bottom",
    "max_chars_per_line": 14
  }
}
```

说明：

- `video.enabled=true` 走 AI 视频生成（API 不可用 / 熔断自动降级 Ken Burns）；设为 `false` 则全部走本地 Ken Burns 降级
- `video.duration_options` 按接入的模型填（Hailuo 2.3 填 `[6, 10]`）
- `pricing` 单价为量级参考（2026-12），接入时以各平台官网为准，仅用于预算守卫与报表的本地估算
- 密钥通过环境变量注入：`DEEPSEEK_API_KEY` / `IMAGE_API_KEY` / `VIDEO_API_KEY` / `TTS_API_KEY`
- Agent / failover 链 / 高可用 / Web 服务配置见《agent-video-Agent架构与全量交付设计.md》第 10 章，与本模板合并生效

---

## 10. 并发、限流与性能设计

### 10.1 并发模型

```
主进程（asyncio event loop）
 └─ Orchestrator：串行推进任务（一次一集）
     ├─ TTS 阶段：TaskGroup × Semaphore(tts.concurrency=4)
     ├─ IMAGE 阶段：TaskGroup × Semaphore(image.concurrency=4)
     ├─ VIDEO 阶段：TaskGroup × Semaphore(video.concurrency=2)
     ├─ COMPOSE 阶段：归一化子进程并发 2~4，终混/导出串行
     └─ DB 写：全局 asyncio.Lock 串行事务
```

- 所有 IO 密集调用用 async HTTP；ffmpeg / ffprobe 用 `create_subprocess_exec`
- 不应在事件循环里做同步阻塞操作（SQLite 用 `asyncio.to_thread` 包装）

### 10.2 限流

- **信号量**：每 provider 实例一个，并发上限来自配置
- **429 处理**：读取 `Retry-After` 头优先；无该头时按指数退避（1s / 4s / 16s + 0~1s 抖动），并临时把该 provider 的并发上限减半，30 秒后恢复
- **本地视频生成**（本地模型 Provider）同样走适配器协议，由本地并发数配置控制

### 10.3 耗时预算（单集 30 镜头）

| 阶段 | 并发 | 估算耗时 |
|------|------|----------|
| 文本 + 分镜 | 1 | 1 - 3 分钟 |
| TTS | 4 | 1 - 2 分钟 |
| 生图 | 4 | 3 - 8 分钟 |
| 视频（API） | 2 - 3 | 10 - 30 分钟 |
| 合成 | 1 | 1 - 2 分钟 |
| **合计** | | **20 - 45 分钟/集**（全部降级为 Ken Burns 时约 5 - 10 分钟） |

### 10.4 磁盘与清理

- 每集产物量级：图 ~30 张（~2MB/张）+ 视频 30 段（~5-15MB/段）+ 音频少量 → 单集 200-600MB，需预留空间
- `cache/` 按 LRU 清理（保留 `max_cache_gb` 配置），`assets` 中的归档产物不清理
- 临时文件统一 `.tmp` 后缀，成功 rename，启动时清理残留 `.tmp`

---

## 11. 测试方案

### 11.1 测试分层

| 层 | 内容 | 工具 |
|----|------|------|
| 单元测试 | 时间轴计算、SRT/ASS 生成、时长档位选择、Ken Burns filter 字符串、分镜 Schema 校验与修复、状态机流转、级联失效、预算守卫 | pytest + pytest-asyncio |
| 契约测试 | 各 Provider 适配器的请求/响应映射（用固定 JSON 样本） | pytest + respx |
| 集成测试 | SQLite 临时库上的完整流程（Fake providers，ffmpeg 真实执行） | pytest tmp_path |
| 冒烟测试 | ffmpeg 版本检查、字体文件存在、环境变量齐全 | `agent-video config validate` |

### 11.2 Fake Provider（集成测试用）

- `FakeTTSProvider`：用 `ffmpeg -f lavfi -i anullsrc` 生成指定时长静音 wav，时长按文本字数估算（4 字/秒）
- `FakeImageProvider`：Pillow 生成 1080x1920 渐变色 PNG
- `FakeVideoProvider`：ffmpeg `color` 源生成指定 bucket 时长 mp4
- `FakeLLM`：返回预置的合法分镜 JSON（含 1 个非法用例验证修复循环）
- 测试不访问真实网络；真实 API 冒烟用独立 marker `@pytest.mark.live` 手动执行

### 11.3 关键测试用例清单

> Agent 专项、高可用故障注入与体验验收用例见《agent-video-Agent架构与全量交付设计.md》第 12 章。

1. `build_scene_timeline`：0 条台词 / 1 条 / 多条台词、气口与 `min_shot` 兜底
2. 级联失效：改 `image_prompt` 前后 `content_hash` 不同 → 产物清空、状态回 `PENDING`；改回原值不触发
3. 预算：`cost_actual + est > limit` 抛 `BudgetExceeded` 且任务置 `PAUSED`
4. 断点续跑：模拟 `RUNNING` 状态退出后重启 → 重置为 `RETRYING` 并只补跑未完成镜头
5. 分镜修复：第一次非法 JSON → 第二次合法 → 成功且 `api_calls` 记两次
6. 合成冒烟：生成 3 个短镜头（各 1s）→ 完整合成 → ffprobe 校验成片时长≈3s、有视频流与音频流
7. ASS 生成：包含旁白样式与长句断行

---

## 12. 部署与运维

### 12.1 环境准备（Windows 11）

```powershell
# 1. Python 3.12+ 与 uv
winget install --id=astral-sh.uv -e
# 2. ffmpeg（含 ffprobe）
winget install --id=Gyan.FFmpeg -e
# 3. 安装项目依赖
uv sync
# 4. 校验环境
uv run agent-video config validate
```

环境变量（用户级或会话级）：

```powershell
$env:DEEPSEEK_API_KEY = "sk-..."
$env:IMAGE_API_KEY = "..."
$env:TTS_API_KEY = "..."
$env:VIDEO_API_KEY = "..."
```

### 12.2 运行方式

- 常驻服务（全量交付形态）：`uv run agent-video serve`（FastAPI 控制台 + Supervisor，默认 `127.0.0.1:8000`）+ `agent-video worker` × N（Worker 进程池）；由 NSSM（Windows 服务）或 systemd 守护，崩溃自动拉起
- 日常 CLI：`uv run agent-video episode run ep01`（前台运行，Ctrl+C 安全退出，状态可续跑）
- 计划任务：Windows 任务计划程序每日定时跑待处理集
- 日志：`logs/agent-video-YYYYMMDD.jsonl`，单行 JSON，含 `task_id / scene_id / stage / agent / run_id / event / elapsed_ms`

### 12.3 备份与恢复

- 只需备份 `tasks.db`（WAL 模式下用 `sqlite3 tasks.db ".backup backup.db"`）+ `episodes/*/script.json` + `characters/*/char_card.json`；产出物可重新生成
- 恢复：拷贝回 `tasks.db` 后 `episode run` 自动续跑

### 12.4 故障排查提示

| 症状 | 排查点 |
|------|--------|
| `database is locked` | 是否有其他进程打开 tasks.db（如 DB 浏览器持有写锁） |
| JSON 解析反复失败 | 看 `api_calls.error` 与最后一次 raw 输出；降低 temperature 或加 few-shot |
| 字幕乱码/方块 | `subtitle_config.font_file` 路径或字体文件缺失 |
| ffmpeg concat 花屏 | 某片段未走归一化，检查 `.norm.mp4` 参数是否一致 |
| 音画不同步 | 看 `scenes.final_duration_sec` 与视频裁剪时长是否一致 |

---

## 13. 一次性交付实施计划

**不分期发布**：以下工作流并行开发、统一集成，所有能力在同一个发布版本中交付（工作流明细与估时见《agent-video-Agent架构与全量交付设计.md》§11.2，合计约 35-48 人日）：

| 工作流 | 内容 | 估时（单人） |
|--------|------|--------------|
| P1 平台底座 | config / db 迁移（含 Agent 表）/ repo / 日志 / CLI / doctor / 备份 | 3-4 天 |
| P2 Agent 运行时 | AgentRuntime、Supervisor、Tool Gateway、提案 / 审批、记忆与 FTS5 | 5-7 天 |
| P3 文本 Agent 组 | Showrunner / Writer / Storyboard / Critic：spec、提示词、Schema 校验修复、Canon 写入 | 3-4 天 |
| P4 媒体管线 | Provider 适配器 + failover / 熔断、TTS 时间轴、生图、视频、Ken Burns、ffmpeg 合成、字幕 | 6-8 天 |
| P5 媒体 Agent 组 | ArtDirector / AudioDirector / VideoDirector / ComposeAgent：spec 与质检规则 | 3-4 天 |
| P6 Web 后端 | FastAPI REST + SSE + 媒体流式 + 审批 / 设置 / 费用接口 | 3-4 天 |
| P7 Web 前端 | Vue 3 SPA：8 页面 + 工作台编辑器 + 实时进度 + 画廊 | 5-7 天 |
| P8 高可用与守护 | Worker 进程池、看门狗、服务化、告警、故障注入 | 3-4 天 |
| P9 测试与联调 | 单元 / 契约 / 集成 / Fake providers / 冒烟 / 真实 API 实跑 1 集 | 4-6 天 |

**发布验收（DoD）**：单集 30+ 镜头端到端产出 1080p + 720p；强杀进程后可续跑且无重复计费；供应商不可用自动 failover / 降级；预算超限暂停 + 告警；Web 控制台走通全流程；全部测试通过、`doctor` 全绿（明细见 Agent 架构文档 §11.3）。

---

## 14. 未来容量升级路径

> 以下不是分期计划，本次全量交付已包含单机高可用（Worker 进程池、看门狗、failover / 熔断、备份、告警）。仅当未来单机产能不足时再按需升级：

| 场景 | 触发条件 | 升级动作 |
|------|----------|----------|
| 当前（全量交付） | 单机 asyncio + Worker 进程池 + SQLite(WAL) + 本地文件 + 本地缓存 | — | 不引入任何外部中间件 |
| 同机扩容 | 多集并行排队明显 | 增加 Worker 进程数 / `max_active_tasks`；仍用 SQLite |
| 多机并行 | 单机产能瓶颈 | SQLite → PostgreSQL；文件锁队列 → Redis + Celery/RQ；本地目录 → 对象存储；调度器抽成独立服务 |
| 本地模型 | 月产 20 集+ 降本 | ComfyUI HTTP 服务（生图）、CosyVoice 本地服务、Wan 本地服务，均按 Provider 协议接入，配置切换即可 |
