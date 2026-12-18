# AI 漫剧流水线 Agent 架构与全量交付设计

> 版本：v1.0（配套 `agent-video设计方案.md` v2.0、`agent-video详细设计.md` v2.0）
> 变更定位：**取消分期发布，所有能力一次做到位**；核心新增 = 成熟的多 Agent 架构 + 高可用 + Web 控制台使用体验
> 约束保持：DeepSeek 仅 `deepseek-flash`（`model_high` 留空回退）；单机自用；不引入外部中间件进程

## 目录

1. [设计决策总览](#1-设计决策总览)
2. [Agent 总体架构](#2-agent-总体架构)
3. [Agent 运行时实现](#3-agent-运行时实现)
4. [工具网关（Tool Gateway）](#4-工具网关tool-gateway)
5. [记忆体系](#5-记忆体系)
6. [护栏与人工在环](#6-护栏与人工在环)
7. [高可用设计](#7-高可用设计)
8. [使用体验设计（Web 控制台）](#8-使用体验设计web-控制台)
9. [数据模型扩展](#9-数据模型扩展)
10. [配置扩展](#10-配置扩展)
11. [一次性交付范围与实施计划](#11-一次性交付范围与实施计划)
12. [测试与验收标准](#12-测试与验收标准)

---

## 1. 设计决策总览

### 1.1 核心思路：确定性骨架 + 受控多 Agent

"成熟 Agent 架构"不等于让模型自由发挥。本方案采用**混合式**：

- **编排骨架是确定性的**：任务状态机、阶段顺序、检查点、预算、重试、人工审核门由代码驱动，保证**可恢复、可审计、可重试**
- **决策与质检交给专职 Agent**：每个 Agent 有明确职责边界、最小权限工具集、结构化输出 Schema、有界循环（步数/Token/费用上限）
- **所有副作用走工具网关**：权限校验 → 预算预检 → 限流/熔断 → 幂等缓存 → 审计落库，Agent 不能绕过网关直接写库/调外部 API
- **提案-校验-应用（Proposal → Validate → Apply）**：Agent 只产出"提案"（分镜、修改建议、质检报告），代码校验通过后才落库/触发媒体生成
- **独立评审**：生产者 Agent（Writer / Storyboard / 美术 / 配音 / 动态）与 CriticAgent 上下文隔离，质检不由生产者自评

### 1.2 为什么不直接做"全自主 Agent"

| 要求 | 全自主 Agent | 本方案（确定性骨架 + 专职 Agent） |
|------|-------------|------------------------------|
| 崩溃恢复 / 断点续跑 | 难（下一步不确定） | 状态机 + 检查点，逐 Step 可恢复 |
| 幂等与不重复计费 | 难 | 工具网关内容哈希缓存 + DB 状态 |
| 成本可控 | 不可预估 | 循环步数 / Token / 费用三重上限 |
| 可审计 | 弱 | 运行 / Step / 工具调用 / LLM 调用全落库 |
| flash 模型能力匹配 | 长链规划易跑偏 | 单轮决策 + 少量只读工具调用，边界清晰 |

### 1.3 高可用目标（单机自用口径）

- 进程被杀/断电重启后 <1 分钟自动恢复并续跑，已成功产物不重复调用 API
- 任一供应商 API 不可用时自动切换备用或降级（如视频降级 Ken Burns），不阻塞整集
- 预算超限、磁盘不足、卡死等异常自动暂停 + 告警，不产生"失控扣费"
- 数据每日自动备份，启动自检（DB 完整性 / 产物流失 / 环境检查）

### 1.4 使用体验目标

Web 控制台覆盖"配项目 → 看进度 → 审分镜 → 看产物 → 重跑 → 看 Agent 轨迹 → 看成片 → 看费用"全流程，核心操作 ≤3 次点击，实时进度刷新，失败可一键重跑。

---

## 2. Agent 总体架构

```
┌──────────────────────────── 交互层 ─────────────────────────────┐
│  Web 控制台 (Vue 3 SPA)  ◄── REST + SSE ──►  FastAPI 网关         │
└──────────────────────────────────┬──────────────────────────────┘
┌──────────────────────────── 编排层 ─────────────────────────────┐
│  Supervisor（编排器）  任务规划 · 派单 · 门禁 · 预算 · 升级人工     │
│  Workflow Engine    状态机 + DAG + 检查点 + 事件总线              │
│  Human Gate         审核门 · 审批队列 · 等待人工状态                │
└───┬─────────┬─────────┬──────────┬──────────┬──────────┬────────┘
    │         │         │          │          │          │
┌───▼───┐ ┌───▼────┐ ┌──▼─────┐ ┌──▼──────┐ ┌─▼──────┐ ┌─▼──────────┐
│Showrun│ │Writer  │ │Storybd │ │ArtDir.  │ │AudioD. │ │VideoD./    │
│ner    │ │Agent   │ │Agent   │ │Agent    │ │Agent   │ │Compose     │
└───┬───┘ └───┬────┘ └──┬─────┘ └──┬──────┘ └─┬──────┘ └─┬──────────┘
    │         │         │          │          │          │
    │    ┌────▼─────────▼──────────▼──────────▼──────────▼───┐
    │    │        CriticAgent（独立质检，只读工具）             │
    │    └───────────────────┬───────────────────────────────┘
┌───▼─────────────────────────▼──────────────────────────────────┐
│  Tool Gateway  权限 · 预算预检 · 限流 · 熔断 · 幂等缓存 · 审计     │
└──────────────────────────────┬─────────────────────────────────┘
┌────────────────────────── 能力 / 存储层 ─────────────────────────┐
│ DeepSeek flash · 生图/视频/TTS Provider(failover链) · ffmpeg     │
│ SQLite(WAL) · 本地文件/cache · 记忆库(canon_facts + FTS5)          │
└────────────────────────────────────────────────────────────────┘
```

### 2.1 Agent 角色清单

| Agent | 职责 | 关键输入 | 结构化输出 | 工具域（最小权限） | 循环上限 |
|-------|------|----------|-----------|-------------------|----------|
| **SupervisorAgent**（编排器，代码为主+LLM 决策异常） | 拆任务、派单、校验提案、门禁检查、升级人工 | 任务/阶段状态、Agent 结果 | ActionPlan | `workflow.*`（仅内部） | — |
| **ShowrunnerAgent** 总编剧 | 项目初始化：人设卡草案、世界观、分集大纲；向用户澄清 | 题材、设定、用户反馈 | `BibleDraft{characters, world, outline}` | `character.read`, `lore.read`, `ask_human`, `propose_bible` | 6 |
| **WriterAgent** 编剧 | 按人设/大纲/前文续写章节；产出章节摘要与新增事实 | 大纲、canon 事实、前 3 章 | `ChapterDraft{text, summary, new_facts[]}` | `memory.read`, `chapter.read`, `propose_fact` | 4 |
| **StoryboardAgent** 分镜师 | 章节 → Scene[]；自检枚举与结构 | 章节、角色卡、风格指南 | `SceneList` | `character.read`, `lore.read`, `schema.validate` | 4 |
| **CriticAgent** 审校（只读） | OOC / 连续性 / 时间线 / 枚举 / 敏感内容审查；输出问题清单与修复建议 | 产物 + 上下文 | `ReviewReport{verdict, issues[]}` | 全部只读工具（无外部调用、无写入） | 6 |
| **ArtDirectorAgent** 美术指导 | 定妆图/基准图方案；生图 prompt 审查；参考图与服装选择；生图质检（崩脸/串色）与重试决策 | Scene、角色卡、风格 | `ImagePlan`, `QualityVerdict` | `image.generate/inspect`, `character.read` | 6 |
| **AudioDirectorAgent** 配音导演 | 音色/情绪映射；台词 TTS 合成编排；音频质检（时长/静音异常）；音效/BGM 匹配 | dialogues、voice_profiles、场景标签 | `AudioPlan{lines[]}` | `tts.synthesize`, `audio.probe`, `sfx.search` | 6 |
| **VideoDirectorAgent** 动态导演 | 运镜 prompt 适配；时长档位选择；视频生成/降级决策；视频质检 | Scene、图片、目标时长 | `VideoPlan`, `QualityVerdict` | `video.generate/probe`, `kenburns.render` | 6 |
| **ComposeAgent** 剪辑 | 字幕样式/混音参数决策；触发合成；成片质检（时长/音画/黑帧） | 时间轴、产物、字幕配置 | `ComposePlan`, `FinalCheck` | `compose.run`, `subtitle.render`, `media.probe` | 4 |

说明：
- **Agent 负责决策/质检/异常处理，Worker 负责批量确定性执行**（如 30 个镜头并发跑 TTS/生图不需要 30 次 Agent 循环，由阶段 Worker 池执行，失败或质检不通过时才唤起对应 Director/Critic 介入）
- 无 Agent 直接写 DB / 写文件；所有写入经 `propose_*` 工具形成提案 → Supervisor + schema 校验 → Apply
- Supervisor 的编排决策 95% 是确定性状态机；仅在"异常分派"（如多次失败后选降级/换供应商/升级人工）时调用一次 LLM 决策，并带兜底规则

### 2.2 协作协议（消息信封）

```json
{
  "run_id": "r_20261218_0001",
  "task_id": "ep01",
  "scene_id": "ep01_sc005",
  "agent": "StoryboardAgent",
  "intent": "storyboard_chapter",
  "input_ref": { "chapter_hash": "...", "chapter_id": "ep01" },
  "output_schema": "SceneList",
  "budget": { "max_steps": 4, "max_tokens": 16000, "max_cost_cny": 0.5 },
  "trace_id": "t_..."
}
```

AgentResult 状态枚举：

| 状态 | 含义 | 后续动作 |
|------|------|----------|
| `OK` | 提案通过校验 | Supervisor Apply → 下一步 |
| `NEEDS_REVISION` | 自检发现需重做（如 Critic 提出问题） | 带问题清单重新派单（计入重试次数） |
| `NEEDS_HUMAN` | 不确定 / 超出权限 / 循环或预算上限 | 进审批队列，UI 展示结构化选项 |
| `DEGRADED` | 主能力不可用，已走降级（如 Ken Burns） | 记录降级原因，继续流程并在 UI 标记 |
| `FAILED` | 重试耗尽 / 永久错误 | 镜头标记 FAILED_MANUAL，任务 PARTIAL_FAILED |

### 2.3 阶段 × Agent 协作流程

```
TEXT 阶段
  用户建集 → ShowrunnerAgent(大纲/人设) → WriterAgent(章节正文)
  → StoryboardAgent(Scene[]) → CriticAgent(审校)
  → [人工审核门: 分镜] ────────────── 通过 ──────────────┐
                                                         ▼
TTS 阶段     Worker 并发逐条 TTS → AudioDirectorAgent 质检/重试 → 写回 final_duration_sec
IMAGE 阶段   Worker 并发生图(ArtDirector 选参考图/放 prompt) → CriticAgent/ArtDirector 质检(崩脸/串色)
VIDEO 阶段   VideoDirectorAgent(档位/运镜) → Worker 并发生成 → 质检 → 降级 Ken Burns
COMPOSE 阶段 ComposeAgent(混音/字幕参数) → Worker 执行 ffmpeg → CriticAgent 成片检查
  → [人工审核门: 成片] → DONE
```

---

## 3. Agent 运行时实现

### 3.1 有界 tool-calling 循环

基于 DeepSeek 的 OpenAI 兼容 function calling（`tools` + `tool_calls`），每个 Agent 是一个有界循环：

```python
class AgentRuntime:
    async def run(self, spec: AgentSpec, req: AgentRequest) -> AgentResult:
        run = await repo.start_run(req)
        state = await repo.load_checkpoint(run.id) or State(messages=[spec.system_prompt(req)])
        while True:
            if self._exceeded(state, spec.budget):          # 步/Token/费用三重上限
                return await self._escalate(run, "NEEDS_HUMAN", reason="budget")
            resp = await self.llm.chat(
                messages=state.messages,
                tools=spec.tool_schemas,                    # 最小权限工具集
                model=spec.model,                           # deepseek-flash
                tool_choice="auto",
            )
            if resp.tool_calls:
                state.messages.append(assistant_tool_msg(resp))
                for call in resp.tool_calls:
                    result = await self.gateway.execute(run, spec.agent, call)  # 权限/预算/幂等/审计
                    state.messages.append(tool_result_msg(call, result))
            else:
                proposal = self._parse_validate(resp.content, spec.output_schema)
                if proposal is None:                       # schema 校验失败带错误重问一次
                    state.messages.append(repair_msg(...)); continue
                state.step += 1
                await repo.save_checkpoint(run.id, state)  # 每步落检查点
                return AgentResult(status="OK", proposal=proposal, ...)
            state.step += 1
            state.messages = self.context_builder.compact(state.messages)  # 滚动摘要压缩
            await repo.save_checkpoint(run.id, state)
```

### 3.2 关键约束

- **有界性**：`max_steps`、`max_tool_calls`、`max_tokens`、`max_cost_cny` 四项上限全部来自 `config.agents`，超限 → `NEEDS_HUMAN`（或按策略重试后升级）
- **检查点**：每 Step 结束持久化 `agent_runs.current_step` + `checkpoints.state_json`（消息历史 + 已执行工具结果摘要）；进程崩溃后从最后检查点续跑，已执行的工具调用通过幂等缓存直接回放结果，不重复计费
- **消息压缩**：当估算 token > 24k 时，用一次低成本 flash 调用将早期消息压缩为摘要（保留 system + 摘要 + 最近 4 步），摘要作为新的稳定前缀
- **超时与取消**：单次 LLM 调用超时 120s；整个 run 超时 `max_run_sec`（默认 600s）；收到取消信号在 Step 边界终止并保留检查点
- **确定性前置/后置钩子**：输入预校验（schema）；输出后校验（pydantic + 业务规则：枚举、编号重写、引号/台词非空等）
- **重试与恢复**：LLM 瞬时错误由底层 tenacity 处理（不进 Agent 循环）；循环层面的失败（`NEEDS_REVISION`）计入 `scene_stage_state.retry_count`

### 3.3 AgentSpec 定义（声明式）

```python
@dataclass(frozen=True)
class AgentSpec:
    name: str                       # "StoryboardAgent"
    system_prompt_ref: str          # prompt_versions 中的名称，支持版本化
    tools: tuple[str, ...]          # 工具白名单（最小权限）
    output_schema: type[BaseModel]  # 最终输出必须通过的 pydantic 模型
    model: str = "deepseek-flash"
    max_steps: int = 4
    max_tokens: int = 16000
    max_cost_cny: float = 0.5
    temperature: float = 0.2
```

所有 Agent 的 spec 存于 `src/agent_video/agents/specs/*.py`（代码即配置），提示词存 `prompt_versions` 表并记录哈希，`agent_runs` 记录本次使用的 `prompt_version`。

### 3.4 Worker 与 Agent 的分工

| 层 | 职责 | 有没有 LLM |
|----|------|-----------|
| Stage Worker 池（asyncio 并发） | 批量执行确定性步骤：逐镜头 TTS、生图、视频、归一化、合成 | 无 |
| Director / Critic Agent | 前置决策（选参考图、运镜 prompt、档位）、失败诊断、质检、降级判断 | 有，有界循环 |
| Supervisor | 阶段推进、门禁、校验、Apply、升级 | 仅异常分派时可选调用 |

---

## 4. 工具网关（Tool Gateway）

所有 Agent 可执行的副作用与外部调用都经 `tools/gateway.py`：

```python
@dataclass(frozen=True)
class ToolSpec:
    name: str                    # 如 "image.generate"
    description: str
    args_schema: type[BaseModel]
    side_effect: Literal["read", "draft_write", "media_write", "external_call", "human"]
    allowed_agents: frozenset[str]
    cost_fn: Callable[[BaseModel], float] | None
    idempotency: Literal["hash_cache", "none"]     # external_call / media_write 必须 hash_cache
    timeout_sec: int = 120
```

网关执行管线：

```
validate_args(schema) → check_permission(agent, tool) → budget_precheck()
→ rate_limit(provider) → circuit_breaker(provider) → cache_lookup(idempotency_key)
→ execute (retry/timeout) → normalize_result() → audit_log(tool_calls) → return
```

### 4.1 权限矩阵（行=Agent，列=工具域）

| Agent | read（角色/剧情/场景/记忆） | schema.validate | image.* | tts.* | video.* | kenburns.render | compose.* / subtitle | propose_*（提案写入） | ask_human |
|-------|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| Showrunner | ✓ | ✓ | | | | | | bible/fact | ✓ |
| Writer | ✓ | ✓ | | | | | | fact | |
| Storyboard | ✓ | ✓ | | | | | | scene_edit | |
| Critic | ✓ | ✓ | | | | | | （无） | ✓ |
| ArtDirector | ✓ | ✓ | ✓ | | | | | image_plan | ✓ |
| AudioDirector | ✓ | ✓ | | ✓ | | | | audio_plan | ✓ |
| VideoDirector | ✓ | ✓ | | | ✓ | ✓ | | video_plan | ✓ |
| ComposeAgent | ✓ | ✓ | | | | | ✓ | compose_plan | ✓ |

- 任何 Agent 都**不能**：执行 shell、读写任意路径、直接写 DB、修改配置、调用未列入白名单的工具
- `Critic` 无任何写工具与外部调用工具——从机制上保证独立评审
- `propose_*` 只写入 `proposals` 表待 Apply，不直接生效

### 4.2 工具清单

| 分组 | 工具 | 副作用 | 说明 |
|------|------|--------|------|
| 上下文读取 | `character.read`, `lore.search`, `chapter.read`, `scene.read`, `outline.read`, `episode_summary.read` | read | 查 DB / 文件 / FTS5 |
| 校验 | `schema.validate` | read | 用 pydantic 校验提案/产物结构 |
| 图片 | `image.generate`, `image.inspect` | external_call | 生图 + 尺寸/内容检查（Pillow + 可选视觉检查） |
| 配音 | `tts.synthesize`, `audio.probe` | external_call / read | TTS 单句合成 + ffprobe 时长/静音检测 |
| 音效 | `sfx.search` | read | 场景标签匹配本地素材 |
| 视频 | `video.generate`, `video.probe`, `kenburns.render` | external_call / read / media_write | 视频生成、检测、本地降级 |
| 合成 | `compose.run`, `subtitle.render`, `media.probe` | media_write / read | 调 ffmpeg 管线、字幕生成、成片检测 |
| 提案 | `propose_scene_edit`, `propose_bible`, `propose_fact`, `propose_image_plan`, `propose_audio_plan`, `propose_video_plan`, `propose_compose_plan` | draft_write | 仅写 `proposals` 表 |
| 人机 | `ask_human`, `request_approval` | human | 创建审批项，UI 展示并挂起等待 |

### 4.3 幂等与成本控制

- **幂等键**：`external_call` / `media_write` 工具的参数 + 输入文件哈希 → `sha256`，命中 `cache_entries` 直接返回缓存结果（不重复扣费）；`tool_calls.idempotency_key` 落库用于检查点回放
- **预算预检**：网关按 `pricing` 表估算本次最坏成本，超项目/单集预算 → 抛 `BudgetExceeded` → 任务 `PAUSED`
- **熔断**：每 provider 维护连续失败计数与滑动窗口成功率；连续 3 次失败或最近 10 次失败 ≥ 5 → 打开 60s（期间直接失败不再等超时）；半开时放行 1 次探测；`provider_health` 表持久化
- **限流**：每个 provider 一个 `asyncio.Semaphore(concurrency)`；429 时读 `Retry-After`，并临时并发减半 30s
- **审计**：每次工具调用写 `tool_calls`（agent、run_id、工具名、参数哈希、结果摘要、耗时、成本、状态、错误），UI 轨迹页可查

---

## 5. 记忆体系

| 记忆层 | 内容 | 存储 | 读写方式 |
|--------|------|------|----------|
| 工作记忆（短时） | 当前 run 消息窗口 | `checkpoints.state_json` | 内存 + 超阈值滚动摘要 |
| 项目记忆（圣经） | 角色卡、世界观、大纲、风格指南、音色表 | JSON 文件 + DB | 固定前缀注入（缓存友好） |
| 剧情记忆（Canon） | 已确认事实、伏笔、关系、时间线 | `canon_facts` + FTS5 | `lore.search` 按关键词 / 角色 / 集检索 |
| 情景记忆 | 每集摘要、每镜头摘要 | `episode_summaries`, `scene_summaries` | 按集/角色过滤读取 |
| 产物记忆 | 图片/视频/音频 + 质检结论 | `assets.meta_json` | 工具查询 |

### 5.1 上下文组装器（ContextBuilder）

固定顺序保证 DeepSeek 前缀缓存命中：

```
[system 角色指令] → [agent 规范] → [项目圣经: 人设/世界观/风格]
→ [总大纲摘要] → [检索到的 canon 事实] → [本集前情摘要]
→ [最近 N 个镜头摘要] → [当前任务输入]
```

- Token 预算分配：静态前缀 ≤ 30%，检索事实 ≤ 20%，近期上下文 ≤ 30%，当前输入 ≤ 20%
- 前缀部分（system + 圣经 + 大纲）跨调用保持不变、不被截断；动态部分按需裁剪

### 5.2 Canon 事实写入与冲突检测

1. Writer/Critic 可 `propose_fact`（如 `{subject:"男主", predicate:"左眼有疤", value:true, source_scene:"ep01_sc012"}`）
2. Supervisor 校验：去重（subject+predicate+value 已存在则跳过）、冲突检测（同 subject+predicate 不同 value）→ 冲突进人工审核
3. 通过后写入 `canon_facts` 并同步 FTS5 索引

### 5.3 检索实现

- **关键词**：SQLite FTS5 `tokenize='trigram'`（支持中文子串匹配），按角色/集过滤，返回 top-k 片段
- **向量检索（可选升级）**：本地 `sentence-transformers`（bge-small-zh）+ `sqlite-vec`；不走外部 API，配置开关 `memory.vector_search: false` 默认关闭

---

## 6. 护栏与人工在环

### 6.1 五道门

| 门 | 检查内容 | 失败动作 |
|----|----------|----------|
| Input Gate | 输入 schema、必需字段、长度上限 | 拒绝派单，记录错误 |
| Output Gate | 输出符合 pydantic schema、枚举值、业务规则 | 带错误重问（≤2 次）→ NEEDS_HUMAN |
| Policy Gate | 敏感内容关键词 + 供应商审核错误归类 + 版权素材来源标记 | 改写重试一次 → 人工 |
| Budget Gate | 单次预估 + 累计预算（项目级 / 单集级） | 任务 PAUSED + 告警 |
| Human Gate | 审核门未通过 / Agent 升级人工 | 挂起等待，UI 弹审批项 |

### 6.2 人工审核门（HITL）

| 门 | 位置 | 必过 | 说明 |
|----|------|:---:|------|
| G1 设定确认 | 项目初始化后 | 是 | 人设卡 / 世界观 / 大纲 / 基准图 |
| G2 分镜审核 | TEXT 阶段结束、TTS 之前 | 是 | 分镜可在线编辑、拖拽排序；改动触发级联失效 |
| G3 成片审核 | COMPOSE 结束 | 是 | 预览成片，标记不合格镜头重跑 |

实现：`approvals` 表（gate、task_id、scene_id、requested_at、decided_at、decision、note），任务/镜头进入 `WAITING_HUMAN` 状态；UI 审核操作调用 `POST /api/approvals/{id}/decide` 唤醒工作流；Agent 的 `NEEDS_HUMAN` 同样进入此表并带"建议选项 + 一键采纳"。

### 6.3 自动升级人工规则

- 单环节重试超过 `max_retry`
- CriticAgent 给出 `severity=high` 问题
- Agent 循环步数/预算上限触发
- 预算达 80%（告警）/ 100%（暂停）
- 同一镜头连续两次降级失败

---

## 7. 高可用设计

### 7.1 故障模型与应对矩阵

| 故障场景 | 检测 | 自动应对 |
|----------|------|----------|
| 进程崩溃 / 断电 | 重启后残留 `RUNNING` 状态 | 启动恢复：`RUNNING → RETRYING`；加载 checkpoint 续跑；幂等缓存防重复计费 |
| Worker 进程卡死 | `worker_heartbeats` 超时（30s） | 看门狗回收其领取的任务 → 置 `RETRYING` 并重新派发 |
| API 超时 / 5xx | 网关重试与熔断 | 指数退避重试；连续失败熔断 → 切备用 Provider |
| 主供应商宕机 | 熔断器打开 | failover 链切换；视频最终降级 Ken Burns |
| 429 限流 | `RateLimitError` | `Retry-After` / 退避 + 临时并发减半 |
| 内容审核拒绝 | `ContentPolicyError` | 改写提示词重试一次 → 人工 |
| 磁盘不足 | 水位检查（剩余 < 2GB 或 < 10%） | 暂停视频/生图阶段 + 告警 + 清理 cache/tmp |
| SQLite 锁竞争 | `busy_timeout=5000` | 写事务 `BEGIN IMMEDIATE` + 重试；单写者模式 |
| DB 损坏 | 启动 `PRAGMA integrity_check` | 从每日备份恢复（runbook） |
| ffmpeg 失败 | 非零退出 + stderr | 重试；仍失败 → FAILED_MANUAL，保留中间产物 |
| 长任务中断 | checkpoint step | 从最近检查点续跑 |
| 产物文件被误删 | 启动扫描 `assets` 与磁盘不一致 | 标记该阶段回 `PENDING` 重生成 |

### 7.2 进程模型

```
service 守护（Windows 服务 NSSM / systemd，崩溃自动拉起）
 ├── agent-video daemon（主进程：FastAPI + Supervisor + 事件总线）
 └── agent-video worker × N（Worker 进程池：阶段执行 + Agent 循环）
        └─ 与主进程只通过 SQLite + 文件通信（无内存共享依赖，可独立重启）
```

- 任务领取 SQL 条件更新保证多进程下不会重复执行同一镜头同一阶段
- 主进程挂掉：守护拉起，重启后启动恢复逻辑接管
- Worker 挂掉：看门狗检测心跳过期，回收任务并重启 Worker 进程
- 跨进程写锁：SQLite WAL + `BEGIN IMMEDIATE` + `busy_timeout`，冲突自动重试 3 次

### 7.3 Provider 故障转移与降级

配置声明 failover 链：

```json
"image": {
  "chain": [
    {"provider": "wanxiang", "api_key_env": "IMAGE_API_KEY", "concurrency": 4},
    {"provider": "jimeng",   "api_key_env": "JIMENG_API_KEY", "concurrency": 4}
  ]
},
"video": {
  "enabled": true,
  "chain": [
    {"provider": "minimax", "model": "MiniMax-H3", "api_key_env": "VIDEO_API_KEY", "concurrency": 2}
  ],
  "fallback": "kenburns"
}
```

- 健康评估：滑动窗口（最近 20 次）成功率 + 连续失败计数；熔断打开 60s，半开探测 1 次
- **降级阶梯**：视频 = 主 API → 备用 API → Ken Burns；生图 = 主 API → 备用 API → 延迟重试；TTS = 主 → 备
- 降级不失败：返回 `DEGRADED`，产物照常产出，UI 标记降级徽标与原因
- 单场景失败不阻塞其他场景：任务进入 `PARTIAL_FAILED`，可单独重跑失败镜头

### 7.4 数据保护

- **每日备份**：定时 `sqlite3 tasks.db ".backup backups/tasks-YYYYMMDD.db"` + 打包 `script.json / char_card.json / voice_profiles.json / config.json`，保留 14 天；`agent-video backup [--restore]`
- **启动自检（doctor）**：ffmpeg/ffprobe、字体文件、环境变量、磁盘水位、DB 完整性、产物一致性、未清理 `.tmp` → 结果展示在控制台设置页
- **密钥**：只从环境变量读取，日志/轨迹/UI 全部脱敏

### 7.5 告警

- 触发事件：任务 `FAILED` / `PARTIAL_FAILED` / `PAUSED`、预算 80%、熔断打开、磁盘低、备份失败
- 通道：控制台站内通知（SSE 推送 + 铃铛）+ 可选 Webhook（企微/钉钉/飞书机器人地址配置）+ 可选桌面通知（Windows Toast）
- 告警去重与冷却（同一事件 10 分钟内不重复推送）

---

## 8. 使用体验设计（Web 控制台）

### 8.1 前端技术栈

| 项 | 选型 |
|----|------|
| 框架 | Vue 3 + TypeScript + Vite |
| 状态 | Pinia |
| 路由 | Vue Router（URL 深链） |
| UI 库 | Element Plus + 自定义深色主题 |
| 实时 | 原生 `EventSource`（SSE），断线重连带 `Last-Event-ID` |
| 媒体 | 原生 `<video>`/`<audio>`（Range 流式）+ 缩略图懒加载 |
| 构建 | `vite build` → `dist/` 由 FastAPI StaticFiles 托管 |
| 测试 | Vitest（核心 store/工具函数）+ 可选 Playwright 冒烟 |

### 8.2 信息架构（8 个页面）

| 路由 | 页面 | 核心内容 |
|------|------|----------|
| `/` | **总览 Dashboard** | 运行中任务卡片（阶段进度环）、待审核审批数、今日/本月费用、成功率、告警列表、快捷操作 |
| `/bible` | **角色与世界观** | 角色卡编辑、定妆图/基准图图集上传与挑选、服饰图、音色试听、世界观/大纲、风格指南 |
| `/episodes/:id` | **单集工作台** | 顶栏状态/阶段进度/预算条/审核·开始·导出按钮；分镜时间线卡片（缩略图、景别/运镜徽标、台词气泡、时长、状态灯、费用）；在线编辑（表单 + JSON 双模式）；拖拽排序；实时状态动画；失败行内重试 |
| `/episodes/:id/output` | **成片与导出** | 视频播放器（poster + Range 流式）、字幕开关、1080p/720p 下载、多规格导出（9:16 / 16:9） |
| `/runs` | **运行与轨迹** | Agent 运行列表；Step 时间线（思考→工具调用→结果、耗时/Token/费用）；错误详情；重放查看 |
| `/costs` | **费用报表** | 维度：日/周/月 × 项目/集/阶段/供应商；图表 + 明细表 + CSV 导出 |
| `/approvals` | **审批中心** | 待处理审核门、Agent 升级项（含建议选项一键采纳）、历史记录 |
| `/settings` | **设置** | 供应商与 failover 链、环境变量检查状态（不显示密钥）、并发/预算、告警 Webhook、备份/恢复、doctor 结果 |

镜头详情抽屉（从工作台点开）：产物预览（图 / 视频 / 音频 / 时间轴条）、**Agent 决策轨迹**（如 ArtDirector 选了哪张参考图、Critic 问题清单 + 一键采纳修复建议）、重跑按钮。

### 8.3 关键体验细节

- **实时**：SSE 事件 `task.status / scene.status / agent.step / tool.call / cost.updated / approval.requested / alert`；断线重连后从 `agent_events` 按 `Last-Event-ID` 补发，界面不丢状态
- **快速打开**：缩略图 320px WebP/PNG + `loading="lazy"`；`<video preload="metadata" poster>`；产物带内容哈希 → `Cache-Control: immutable`；视频支持 HTTP Range（206）可拖动
- **失败可恢复**：每个失败项给出原因人话翻译 + 操作按钮（"重试本镜头" / "切换备用供应商重试" / "降级 Ken Burns"）
- **审核高效**：分镜卡片批量操作（全选通过、批量重跑）、键盘快捷键（J/K 切换镜头、A 通过、R 重跑）、改动保存即提示受影响的下游产物（级联失效确认弹窗）
- **编辑安全**：表单编辑实时校验（枚举、台词非空）；JSON 模式带 schema 校验错误定位；未保存离开提示
- **首启引导**：首次启动向导 —— 检查环境变量 → 建角色（定妆图）→ 建第一集 → 审核分镜 → 生成
- **空状态 / 加载态 / 错误态** 三态齐全；toast 操作反馈；乐观更新后以 SSE 校正
- **中文文案 + 可行动错误信息**：如"TTS 密钥无效：请在环境变量设置 TTS_API_KEY 后重启服务"（错误码 → 文案映射表）
- **响应式**：桌面 ≥1024 优先，平板可用；深色主题默认（摄影棚风格）

### 8.4 REST + SSE API 一览

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/overview` | 总览聚合数据 |
| GET/PUT | `/api/bible` | 角色卡 / 世界观 / 大纲 / 风格 |
| POST | `/api/characters/{name}/base-image` | 生成定妆图 / 基准图 |
| GET | `/api/episodes` / `/api/episodes/{id}` | 集列表 / 详情（含镜头与状态） |
| POST | `/api/episodes` | 新建集（触发文本 + 分镜生成） |
| PUT | `/api/scenes/{scene_id}` | 编辑分镜（触发级联失效） |
| POST | `/api/scenes/{scene_id}/rerun` | 单镜头重跑（可指定阶段/降级模式） |
| POST | `/api/episodes/{id}/approve` | 审核通过（G2/G3） |
| GET | `/api/approvals` / `POST /api/approvals/{id}/decide` | 审批中心 |
| GET | `/api/media/{...}` | 媒体流式（Range + 缓存头） |
| GET | `/api/runs` / `/api/runs/{run_id}` | Agent 运行与 Step 轨迹 |
| GET | `/api/costs?period=month&group_by=stage` | 费用聚合 |
| GET | `/api/settings` / `PUT /api/settings` | 配置读写（密钥只回显"已配置/未配置"） |
| POST | `/api/backup` | 立即备份 |
| GET | `/api/events` | SSE 事件流（`Last-Event-ID` 补发） |

---

## 9. 数据模型扩展

在 `agent-video详细设计.md` 第 7 章 DDL 基础上追加：

```sql
-- Agent 运行
CREATE TABLE agent_runs (
  id            TEXT PRIMARY KEY,        -- r_20261218_0001
  task_id       TEXT NOT NULL,
  scene_id      TEXT,
  stage         TEXT NOT NULL,           -- TEXT/TTS/IMAGE/VIDEO/COMPOSE
  agent         TEXT NOT NULL,           -- StoryboardAgent / CriticAgent ...
  status        TEXT NOT NULL,           -- RUNNING/OK/NEEDS_REVISION/NEEDS_HUMAN/DEGRADED/FAILED
  prompt_version TEXT,
  model         TEXT NOT NULL,
  step_count    INTEGER NOT NULL DEFAULT 0,
  tokens_in     INTEGER NOT NULL DEFAULT 0,
  tokens_out    INTEGER NOT NULL DEFAULT 0,
  cost_est      REAL NOT NULL DEFAULT 0,
  error         TEXT,
  started_at    TEXT NOT NULL,
  ended_at      TEXT
);
CREATE INDEX idx_agent_runs_task ON agent_runs(task_id, started_at);

-- Agent 步进轨迹
CREATE TABLE agent_steps (
  run_id       TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
  step_no      INTEGER NOT NULL,
  kind         TEXT NOT NULL,            -- assistant / tool_call / tool_result / repair
  content      TEXT,                     -- 摘要或截断内容
  tool_name    TEXT,
  tokens       INTEGER DEFAULT 0,
  created_at   TEXT NOT NULL,
  PRIMARY KEY (run_id, step_no)
);

-- 工具调用审计
CREATE TABLE tool_calls (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id          TEXT,
  task_id         TEXT,
  scene_id        TEXT,
  agent           TEXT NOT NULL,
  tool            TEXT NOT NULL,
  args_hash       TEXT NOT NULL,
  idempotency_key TEXT,
  status          TEXT NOT NULL,         -- OK/FAILED/CACHED/DENIED
  cost_est        REAL DEFAULT 0,
  duration_ms     INTEGER,
  error           TEXT,
  created_at      TEXT NOT NULL
);
CREATE INDEX idx_tool_calls_run ON tool_calls(run_id);

-- 检查点
CREATE TABLE checkpoints (
  run_id      TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
  step_no     INTEGER NOT NULL,
  state_json  TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  PRIMARY KEY (run_id, step_no)
);

-- 提案（Proposal → Validate → Apply）
CREATE TABLE proposals (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT,
  task_id      TEXT NOT NULL,
  scene_id     TEXT,
  kind         TEXT NOT NULL,            -- scene_edit / bible / fact / image_plan ...
  payload_json TEXT NOT NULL,
  status       TEXT NOT NULL,            -- PENDING/APPLIED/REJECTED
  created_at   TEXT NOT NULL,
  applied_at   TEXT
);

-- 审批 / 人工在环
CREATE TABLE approvals (
  id            TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL,
  scene_id      TEXT,
  gate          TEXT NOT NULL,           -- G1_SETUP / G2_STORYBOARD / G3_OUTPUT / AGENT_ESCALATION
  run_id        TEXT,
  reason        TEXT,
  options_json  TEXT,                    -- 结构化建议选项（供一键采纳）
  status        TEXT NOT NULL,           -- PENDING / APPROVED / REJECTED
  requested_at  TEXT NOT NULL,
  decided_at    TEXT,
  decided_by    TEXT,
  note          TEXT
);

-- 剧情事实库 + FTS5 检索
CREATE TABLE canon_facts (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  project      TEXT NOT NULL,
  subject      TEXT NOT NULL,
  predicate    TEXT NOT NULL,
  value        TEXT NOT NULL,
  source_scene TEXT,
  status       TEXT NOT NULL DEFAULT 'CONFIRMED',   -- CONFIRMED / CONFLICT / PENDING
  created_at   TEXT NOT NULL
);
CREATE VIRTUAL TABLE canon_facts_fts USING fts5(
  subject, predicate, value, content='canon_facts', content_rowid='id',
  tokenize='trigram'
);

-- 情景摘要
CREATE TABLE episode_summaries (
  episode_id  TEXT PRIMARY KEY,
  summary     TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE TABLE scene_summaries (
  scene_id   TEXT PRIMARY KEY,
  summary    TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- 提示词版本
CREATE TABLE prompt_versions (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  name        TEXT NOT NULL,
  version     INTEGER NOT NULL,
  content     TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  active      INTEGER NOT NULL DEFAULT 0,
  created_at  TEXT NOT NULL,
  UNIQUE (name, version)
);

-- Worker 心跳（看门狗）
CREATE TABLE worker_heartbeats (
  worker_id     TEXT PRIMARY KEY,
  pid           INTEGER,
  last_heartbeat TEXT NOT NULL
);

-- Provider 健康
CREATE TABLE provider_health (
  provider      TEXT NOT NULL,
  capability    TEXT NOT NULL,           -- image/video/tts
  consecutive_fail INTEGER NOT NULL DEFAULT 0,
  window_ok     INTEGER NOT NULL DEFAULT 0,
  window_fail   INTEGER NOT NULL DEFAULT 0,
  circuit_open_until TEXT,
  updated_at    TEXT NOT NULL,
  PRIMARY KEY (provider, capability)
);

-- 事件日志（SSE 补发）
CREATE TABLE agent_events (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id     TEXT,
  scene_id    TEXT,
  run_id      TEXT,
  event_type  TEXT NOT NULL,             -- task.status/scene.status/agent.step/tool.call/cost.updated/approval.requested/alert
  payload_json TEXT NOT NULL,
  created_at  TEXT NOT NULL
);
CREATE INDEX idx_agent_events_task ON agent_events(task_id, id);
```

事件表保留策略：保留最近 30 天或 50 万行，定时清理。

---

## 10. 配置扩展

```json
{
  "agents": {
    "default_model": "deepseek-flash",
    "StoryboardAgent": { "max_steps": 4, "max_tokens": 16000, "max_cost_cny": 0.5, "temperature": 0.2 },
    "CriticAgent":     { "max_steps": 6, "max_tokens": 16000, "max_cost_cny": 0.5, "temperature": 0.1 },
    "WriterAgent":     { "max_steps": 4, "max_tokens": 24000, "max_cost_cny": 1.0, "temperature": 0.7 },
    "ArtDirectorAgent":  { "max_steps": 6, "max_tokens": 12000, "max_cost_cny": 0.5 },
    "AudioDirectorAgent": { "max_steps": 6, "max_tokens": 12000, "max_cost_cny": 0.5 },
    "VideoDirectorAgent": { "max_steps": 6, "max_tokens": 12000, "max_cost_cny": 0.5 },
    "ComposeAgent":      { "max_steps": 4, "max_tokens": 12000, "max_cost_cny": 0.5 }
  },
  "providers": {
    "text": {
      "provider": "deepseek",
      "model": "deepseek-flash",
      "model_high": "",
      "base_url": "https://api.deepseek.com",
      "api_key_env": "DEEPSEEK_API_KEY",
      "concurrency": 2
    },
    "image": {
      "chain": [
        { "provider": "wanxiang", "api_key_env": "IMAGE_API_KEY", "concurrency": 4 },
        { "provider": "jimeng", "api_key_env": "JIMENG_API_KEY", "concurrency": 4 }
      ]
    },
    "video": {
      "enabled": true,
      "chain": [
        { "provider": "minimax", "model": "MiniMax-H3",
          "duration_options": [4,5,6,7,8,9,10,11,12,13,14,15],
          "api_key_env": "VIDEO_API_KEY", "concurrency": 2 }
      ],
      "fallback": "kenburns"
    },
    "tts": {
      "chain": [{ "provider": "volcengine", "api_key_env": "TTS_API_KEY", "concurrency": 4 }],
      "voices_file": "voice_profiles.json",
      "narrator_voice_type": "narrator",
      "sample_rate": 48000
    }
  },
  "resilience": {
    "circuit_breaker": { "fail_threshold": 3, "window_size": 10, "window_fail_threshold": 5, "open_sec": 60 },
    "heartbeat_interval_sec": 10,
    "worker_stuck_sec": 30,
    "disk_free_min_gb": 2,
    "max_active_tasks": 2,
    "backup": { "enabled": true, "daily_at": "03:30", "retain_days": 14 }
  },
  "memory": {
    "rolling_summary_threshold_tokens": 24000,
    "fts_enabled": true,
    "vector_search": false
  },
  "events": { "retain_days": 30, "max_rows": 500000 },
  "notifications": {
    "webhooks": [],
    "desktop_toast": false
  },
  "server": { "host": "127.0.0.1", "port": 8000, "auth_token_env": "AV_AUTH_TOKEN" }
}
```

（与 `agent-video详细设计.md` 第 9 章配置模板合并使用；`pricing` / `budget_*` / `subtitle_config` / `tts_config` 等沿用原模板。）

---

## 11. 一次性交付范围与实施计划

### 11.1 交付范围（唯一版本一次交付，不分期）

**Agent 架构**
- [x] Supervisor 编排器 + 8 个专职 Agent（Showrunner / Writer / Storyboard / Critic / ArtDirector / AudioDirector / VideoDirector / Compose）
- [x] 有界 tool-calling 运行时（检查点续跑、滚动摘要、步数/Token/费用上限）
- [x] Tool Gateway（权限矩阵、预算预检、限流、熔断、幂等缓存、审计）
- [x] 记忆体系（ContextBuilder、Canon 事实库 + FTS5、情景摘要、冲突检测）
- [x] 五道门护栏 + 3 个人工审核门 + 自动升级人工 + 提案审批流

**生产链路**
- [x] DeepSeek flash 全文链路（`model_high` 缺省回退）
- [x] TTS 先行（audio-first 时间轴）、生图 + 角色一致性（定妆图→基准图→参考图）、AI 视频生成 + Ken Burns 降级、ffmpeg 合成（ASS/SRT 字幕、三轨混音、多规格导出）
- [x] Provider 适配器协议（生图 / 视频 / TTS 各带 failover 链）+ 本地模型适配器接入位

**高可用**
- [x] 状态恢复、检查点续跑、幂等缓存、看门狗与 Worker 进程池、供应商熔断/failover/降级
- [x] 预算守卫（项目级 + 单集级）、磁盘水位保护、每日备份/恢复、启动自检 doctor、告警通道

**使用体验（Web 控制台）**
- [x] 8 个页面 + 镜头详情抽屉 + SSE 实时进度与断线补发 + 缩略图/Range 流式播放 + 一键重跑 + Agent 轨迹查看 + 首启引导

### 11.2 内部并行工作流（同一发布，按依赖并行开发，1 次集成验收）

| 工作流 | 内容 | 依赖 | 估时（单人） |
|--------|------|------|--------------|
| P1 平台底座 | config / db 迁移（含 Agent 表）/ repo / 日志 / CLI / doctor / 备份 | — | 3-4 天 |
| P2 Agent 运行时 | AgentRuntime、Supervisor、Tool Gateway、proposals/approvals、记忆与 FTS5 | P1 | 5-7 天 |
| P3 文本 Agent 组 | Showrunner/Writer/Storyboard/Critic 提示词与 spec、schema 校验修复、Canon 写入 | P2 | 3-4 天 |
| P4 媒体管线 | providers 适配器 + failover/熔断、TTS 时间轴、生图、视频、Ken Burns、ffmpeg 合成、字幕 | P1 | 6-8 天 |
| P5 媒体 Agent 组 | ArtDirector/AudioDirector/VideoDirector/ComposeAgent 提示词与质检规则 | P2, P4 | 3-4 天 |
| P6 Web 后端 | FastAPI REST + SSE + 媒体流式 + 审批/设置/费用接口 | P1, P2 | 3-4 天 |
| P7 Web 前端 | Vue 3 SPA 8 页面 + 工作台编辑器 + 实时进度 + 画廊 | P6 | 5-7 天 |
| P8 高可用与守护 | Worker 进程池、看门狗、服务化、告警、故障注入 | P2, P4 | 3-4 天 |
| P9 测试与联调 | 单元/契约/集成/Fake providers/冒烟/真实 API 实跑 1 集 | 全部 | 4-6 天 |

**合计约 35-48 人日**，全部能力在唯一发布版本内交付，没有"先用 Ken Burns 再上视频""先 CLI 再 Web"之类的分期。

### 11.3 发布验收（DoD）

1. 单集 30+ 镜头端到端自动产出 1080p + 720p 成片（含 AI 视频 + Ken Burns 两条路径可切换）
2. 运行中强杀主进程 / Worker 进程后重启自动续跑，无重复 API 计费（对比 `api_calls`）
3. 模拟主供应商不可用（mock 500/超时/429）→ 自动 failover 或降级，任务不失败
4. 预算超限 → 任务 PAUSED + 告警；恢复预算后继续
5. Web 控制台完成：建项目 → 角色基准图 → 分镜审核编辑 → 实时进度 → 镜头详情/轨迹 → 成片预览导出 → 费用报表 → 备份/恢复
6. 全部单元/集成/故障注入测试通过；`doctor` 全绿
7. 连续运行 3 集无人工干预（除审核门）无异常

---

## 12. 测试与验收标准

### 12.1 Agent 专项测试

| 用例 | 验证点 |
|------|--------|
| Fake LLM 脚本化 tool_calls 循环 | 正确执行工具、写入轨迹、返回 OK 提案 |
| 步数/Token/成本上限 | 超限返回 NEEDS_HUMAN 并进审批队列 |
| 检查点续跑 | 模拟 Step 2 后崩溃 → 重启从 Step 2 继续，不重复执行已完成的工具调用（幂等命中） |
| Output Gate 校验失败 | 带错误重问一次，再失败升级人工 |
| 权限矩阵 | Critic 调 `image.generate` 被 DENIED 并审计 |
| 幂等缓存 | 同参数 external_call 第二次返回 CACHED、不产生费用 |
| 熔断器 | 连续 3 次失败打开 60s；半开放行 1 次；恢复后关闭 |
| 提案流 | `propose_scene_edit` 写入 proposals，Apply 后才改 scenes 并触发级联失效 |
| Canon 冲突检测 | 同 subject+predicate 不同 value → CONFLICT 进人工审核 |
| 上下文压缩 | 超阈值触发滚动摘要，前缀保持不变（缓存命中） |

### 12.2 高可用与故障注入测试

- `SIGKILL` 主进程 / Worker 进程（随机时机，重复 20 次）→ 重启后 1 分钟内续跑，产物一致
- Mock Provider：超时 / 500 / 429 / 内容审核拒绝 → 对应重试/熔断/failover/降级路径
- 磁盘水位模拟 → 阶段暂停 + 告警
- 删除某个已 DONE 产物文件 → 启动自检发现并回 PENDING 重生成
- 恢复测试：从每日备份还原 `tasks.db` 续跑
- 长时间稳定性：连续 3 集无人工干预跑通

### 12.3 体验验收

- 页面首屏与列表响应 < 500ms（本地）；缩略图加载后画廊滚动流畅
- 视频拖动进度条正常（Range 206）；SSE 断线自动重连补发无丢状态
- 分镜编辑保存后提示级联失效范围并确认；失败镜头一键重跑生效
- 首启向导可完整走通；错误提示全部为可行动中文文案
