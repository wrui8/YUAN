# AI 漫剧自动化生产流水线设计方案

> 版本：v2.0
> 定位：面向个人 / 小团队**自用**的端到端自动化生产流水线（非对外商用平台）
> 技术栈：DeepSeek API（文本）+ 生图 / 视频模型（API 或本地）+ TTS + ffmpeg 合成 + 多 Agent 运行时 + Web 控制台（Vue 3）

> **v2.0 修订要点**：**取消分期发布，全部能力一次性交付**；引入成熟的多 Agent 架构（Supervisor 编排 + 专职 Agent + Tool Gateway + 记忆体系 + 护栏与人工在环）；补齐高可用设计（检查点续跑、供应商 failover/熔断/降级、看门狗进程模型、备份与告警）；Web 控制台全量使用体验；Agent / HA / UX / 数据模型扩展详见《agent-video-Agent架构与全量交付设计.md》。

> **v1.1 修订要点**：时长链路改为音频驱动（audio-first）；统一文本量 / 镜头数 / 时长口径；补齐镜头级状态机、幂等断点续跑与 SQLite 表设计；修正 JSON 输出模式与调用骨架；完善多角色 / 多台词数据模型；补充 ffmpeg 合成细节、配置项与耗时估算；在分镜阶段增加人工审核门。

## 目录

1. [概述](#1-概述)
2. [整体架构](#2-整体架构)
3. [核心模块详细设计](#3-核心模块详细设计)
4. [标准工作流时序](#4-标准工作流时序)
5. [技术选型方案](#5-技术选型方案)
6. [数据结构与配置模板](#6-数据结构与配置模板)
7. [核心提示词模板](#7-核心提示词模板)
8. [成本与性能估算](#8-成本与性能估算)
9. [全量交付实施计划](#9-全量交付实施计划)
10. [全量交付内置增强能力](#10-全量交付内置增强能力)
11. [风险与注意事项](#11-风险与注意事项)

---

## 1. 概述

本文档定义一套**面向个人 / 小团队自用**的 AI 漫剧自动化生产流水线，而非对外提供服务的商用平台。流水线以 DeepSeek API 为文本核心，串联生图、动态视频、语音合成、自动剪辑全链路，实现从小说原文到漫剧成片的端到端自动化生产。

### 1.1 设计原则

- **模块化**：各环节可插拔替换，支持 API 与本地部署混合方案
- **可重试**：单镜头失败自动重试，不阻塞整体任务
- **成本可控**：分级调用模型，实时统计消耗，支持预算告警
- **素材本地化**：所有中间产物与成片统一归档，版权链路清晰
- **角色一致性优先**：从人设管理到生图全链路保障角色不崩脸
- **音频驱动时长**：以 TTS 实际音频时长决定镜头时长，画面前后对齐
- **Agent 协作**：确定性编排骨架保证可恢复可审计，专职 Agent 负责决策与质检；所有副作用经 Tool Gateway（权限 / 预算 / 幂等 / 审计）
- **高可用**：检查点续跑、供应商 failover / 熔断 / 降级、Worker 看门狗、每日备份与告警
- **体验完善**：Web 控制台覆盖配置、审核、编辑、实时进度、预览、轨迹、费用全流程，失败可一键重跑

### 1.2 适用场景

- 个人创作者批量生产短视频漫剧
- 小团队固定题材连载漫剧
- 小说 IP 快速漫剧化验证

### 1.3 范围边界

| 包含 | 不包含 |
|------|--------|
| 小说 / 分镜脚本生成 | 对外用户系统、充值计费、多租户隔离 |
| 静态分镜图生成 | 面向公众的 SaaS 网站与运维体系 |
| 镜头动态化、配音、音效、BGM | 真人拍摄、人工精修美术 |
| 自动拼接成片、字幕导出 | 平台账号运营、投放推广 |

---

## 2. 整体架构

采用五层分层架构，自上而下分别为任务调度层、文本生产层、视觉生产层、音频合成层、视频合成输出层。

```
┌─────────────────────────────────────────────────────────────────┐
│                      任务调度与管理层                            │
│  任务队列 · 状态机 · 失败重试 · 断点续跑 · 预算监控 · 素材归档    │
└─────────┬───────────────────┬───────────────────┬─────────────┘
          │                   │                   │
┌─────────▼───────┐  ┌────────▼───────┐  ┌──────▼──────────┐
│   文本生产层    │  │   视觉生产层    │  │   音频合成层    │
│  DeepSeek API   │  │  生图 + 动效    │  │  TTS 语音合成   │
│  小说·分镜·提示词│  │  角色一致性控制 │  │  多音色·情绪    │
└─────────┬───────┘  └────────┬───────┘  └───────┬──────────┘
          │                   │                   │
┌─────────▼───────────────────▼───────────────────▼─────────────┐
│                      视频合成与输出层                            │
│  ffmpeg 拼接 · 字幕对齐 · BGM 混入 · 成片导出 · 多分辨率输出     │
└─────────────────────────────────────────────────────────────────┘
```

> 依赖关系：文本层产出分镜 JSON → 音频层（TTS）先产出每个镜头的**实际时长** → 视觉层按该时长生图 / 生成视频 → 合成层统一剪辑。

### 2.1 分层职责

| 层级 | 职责 | 主要输入 | 主要输出 |
|------|------|----------|----------|
| 任务调度层 | 任务排队、状态流转、重试、预算、归档 | 原始任务请求 | 任务状态、成片归档 |
| 文本生产层 | 人设、大纲、正文、分镜 JSON、生图 Prompt | 题材、设定、前文 | 结构化分镜脚本 |
| 视觉生产层 | 角色基准图、静态分镜图、动态镜头 | 分镜 JSON、参考图、目标时长 | 图片 / 视频片段 |
| 音频合成层 | 台词配音、音效、BGM | 台词、场景标签 | 音频片段、各镜头实际时长、混音轨 |
| 合成输出层 | 拼接、字幕、混音、导出 | 画面 + 音频 + 字幕 + 实际时长 | 最终成片 |

---

## 3. 核心模块详细设计

### 3.1 文本生产引擎（DeepSeek API 驱动）

整条流水线的源头，统一管理所有文字产出，保障人设与剧情一致性。

#### 3.1.1 子模块划分

- **人设管理子模块**：角色库 JSON 化存储，支持多角色、多服饰、多表情、多姿态
- **大纲生成子模块**：总纲 → 分卷 → 分集 → 分镜 四级结构递进
- **小说正文字模块**：按章节续写，自带上下文窗口滑动机制
- **分镜转换子模块**：小说正文 → 结构化分镜 JSON（核心输出）
- **提示词优化子模块**：中文分镜描述转生图模型友好的英文 `image_prompt`（只写画面内容，不写画风前缀）

#### 3.1.2 上下文窗口管理策略

- **固定前缀**：人设库 + 世界观设定 + 总大纲摘要，固定放在消息最前，**不参与截断**，保证每次请求前缀稳定、命中缓存
- **滑动上下文**：保留最近 3 章正文 + 当前章节前文，追加在固定前缀之后
- **截断策略**：常规章节（每章 1500-2500 字）远低于 DeepSeek V4 的上下文上限，截断仅作兜底；触发时按「远期背景 → 更早章节正文 → 总大纲摘要细节」顺序裁剪，且只裁剪固定前缀之后的内容（避免前缀变化导致缓存全部失效）
- **模型分级调用**：
  - 草稿、续写、批量分镜：`deepseek-flash`（低成本、高速度）
  - 精修文笔、关键台词、人设校验：`deepseek-v4-pro`（高质量）
  - 注：模型 ID 以 DeepSeek 官方文档当前列表为准（旧别名 `deepseek-chat` / `deepseek-reasoner` 已于 2026-07-24 下线）；分镜等结构化输出建议使用低温度、非思考模式以稳定 JSON 格式

#### 3.1.3 对外接口（建议）

```python
class TextEngine:
    def generate_outline(self, premise: str) -> Outline: ...
    def generate_chapter(self, episode_id: str, previous_text: str) -> str: ...
    def storyboard(self, chapter_text: str, episode_id: str) -> list[Scene]: ...
    def refine_prompt(self, scene: Scene) -> str: ...
```

### 3.2 视觉生产引擎

根据分镜生成静态漫画帧，再转为动态镜头，是漫剧画质的核心。

#### 3.2.1 角色一致性方案（漫剧核心痛点）

采用「**定妆图 → 基准角色图 → 参考图生图**」两段式方案：

1. **定妆图**：先按 `char_card.json` 的文本设定生成 1 张定妆图，人工挑选确认
2. **基准图衍生**：以定妆图作为参考图，衍生生成 3～5 张标准基准图（正面、侧面、半身、全身、常用表情、多套服饰），避免直接用文本分别生成导致基准图之间自己就不一致；每张同样人工挑选确认
3. **分镜生图**：每张分镜生图时，传入该镜头出场角色的基准图作为形象参考
4. **画风统一**：`art_style_prefix` 由代码在调用生图接口时统一拼接，LLM 生成的 `image_prompt` 不含画风词，避免重复叠加
5. **多角色同框策略**：按出场角色传多张参考图时，为每个角色标注主体位置 / 权重；对多参考图支持较弱的平台，降级为「分角色生成后按构图拼合」或只保留主角参考图。验收标准：同一角色跨镜头脸部、发色、服饰一致，无串脸串色

#### 3.2.2 生图子模块

- **输入**：分镜 JSON 中的 `image_prompt`（仅画面内容）+ 对应角色基准图 + `config.json` 的 `art_style_prefix`（代码拼接）
- **适配层**：各供应商的请求参数（参考图权重、负向提示词、尺寸）由 `ImageProvider` 适配器统一封装
- **可选技术路线**：
  - API 模式：通义万相 / 即梦 / 可灵 API，按张计费，部署简单
  - 本地模式：ComfyUI + Flux / Qwen-Image + IP-Adapter，显卡运行，量大成本低
- **平台准入**：只纳入支持参考图 / 主体保持的图像生成入口；接入前需逐个核实各平台参考图能力与多参考图上限
- **输出规范**：按 `ep01_sc005.png` 命名，存入对应集数的 images 目录

#### 3.2.3 动态化子模块

- **输入**：静态分镜图 + 运镜参数（`camera_move`）+ **目标时长**（由 TTS 实际音频时长决定，见 3.3.1）
- **可选技术路线**：
  - API 模式：Vidu / MiniMax H3 / Runway API，单镜头生成
  - 本地模式：Wan 系列 / SVD 本地部署
- **时长匹配**：视频模型的时长档位通常大于镜头时长（例如 MiniMax Hailuo 2.3 仅支持 6s / 10s 档，MiniMax H3 系列为 4~15s、最短 4s）。生成时取 ≥ 目标时长的最小可用档位，合成阶段再裁剪到目标时长；2~3 秒的镜头同样按最小档位计费后裁剪
- **运镜适配**：枚举值不直接传给模型，由 `VideoProvider` 适配层转换为各平台的运镜参数或自然语言 motion prompt
- **预设运镜映射表**：

  | 枚举值 | 效果 | 适配建议 |
  |--------|------|----------|
  | `static` | 轻微呼吸动效 | motion prompt: subtle breathing, minimal movement |
  | `slow_pan_left/right` | 缓慢左右平移 | 平台运镜参数或 camera slowly panning left/right |
  | `zoom_in/out` | 缓慢推近 / 拉远 | 平台运镜参数或 slow zoom in/out |
  | `parallax` | 视差位移（模拟 3D 纵深） | 仅 Ken Burns 本地实现；API 模型不支持时退化为平移 + 缩放组合 |

#### 3.2.4 本地降级方案（Ken Burns）

当视频生成 API 不可用、未启用或熔断时，动态化自动降级由合成层用 **Ken Burns 效果**（图片缓慢推拉 / 平移）实现，保证成片链路不中断（该降级属于高可用降级阶梯的一环，不是分期方案）。

### 3.3 音频合成引擎

负责台词配音、音效与 BGM 混合。

#### 3.3.1 台词配音

- **执行顺序（audio-first）**：TTS 在生图、视频之前执行。每个镜头的最终时长 = 该镜头全部台词音频时长 + 固定气口（如 0.3~0.5s）；分镜里的 `duration_sec` 仅作 LLM 预估参考，不参与最终剪辑
- **角色-音色映射**：`voice_profiles.json` 统一保存每个 `voice_type` 对应的供应商、音色 ID、默认情绪参数与语速；`char_card.json` 只引用 `voice_type`
- **镜头内多条台词**：按 `dialogues` 数组逐条合成（`ep01_sc005_d01.wav`、`_d02.wav` 后拼接，单条台词时可简化为 `ep01_sc005_vo.wav`），并记录每条台词在镜头内的起始偏移，用于字幕时间轴
- **可选方案**：
  - API：火山引擎 / 字节语音 / 阿里云语音，支持多情绪
  - 本地：CosyVoice / ChatTTS 开源部署，零边际成本
- **输出规范**：与镜头一一对应归档，音频时长回写数据库

#### 3.3.2 音效与 BGM

- **音效库**：本地素材库，根据场景标签自动匹配（雨声、脚步声、开门声等）
- **BGM 库**：按情绪标签（紧张、抒情、悬疑）从本地曲库选取片段
- **自动闪避**：有人声时 BGM 自动降低音量（ducking 效果）

### 3.4 视频合成引擎

全部通过 ffmpeg 命令行实现，无需 GUI 操作，自动完成画面、语音、字幕、BGM 的拼接与混合。

#### 3.4.1 合成流程

1. **时长计算**：以 3.3.1 的 TTS 实际时长得到每个镜头的最终时长与累计时间轴；视频片段超过则裁剪，不足则补最后一帧 / 轻微减速
2. **片段归一化**：拼接前统一所有镜头的分辨率、帧率、像素格式与时基（`fps` / `scale` / `pad` / `format=yuv420p`），避免 concat demuxer 因参数不一致产生花屏或音画不同步
3. **单镜头合成**：视频片段 + 对应语音 + 字幕 → 单个镜头成品
4. **镜头拼接**：按 `scene_index` 顺序拼接（concat demuxer，参数已归一）
5. **整集字幕**：按累计时间轴一次性生成整集 SRT 再烧录 / 外挂，避免逐镜头偏移错位
6. **音轨混合**：人声轨 + 音效轨 + BGM 轨三轨混音，BGM 用 `sidechaincompress` 实现人声闪避；各轨时长不一致时以人声轨总长为基准 `apad` / `atrim`
7. **成片导出**：输出 1080p 主版本 + 720p 压缩版本，H.264 + AAC，`-profile:v high -pix_fmt yuv420p -movflags +faststart`

#### 3.4.2 字幕处理

- 从分镜 JSON 的 `dialogues` 自动生成字幕（`type` 为 dialogue / narration / inner 均显示，旁白可选不同样式）；`subtitle_text` 为可选的覆盖字段，为空时直接使用台词文本
- 支持字幕样式配置（字体文件、大小、描边、位置、每行字数）
- 自动对齐语音时间轴：由各条 TTS 音频的真实时长累加得到
- 字体使用配置中的**字体文件路径**（跨平台：Windows 用 `C:/Windows/Fonts/simhei.ttf` 且 ffmpeg 滤镜中需转义冒号；Linux 指向系统字体目录），不硬编码 `SimHei` 字体名
- 长句按标点自动断行（每行不超过约 14 个汉字，最多两行）

#### 3.4.3 典型 ffmpeg 处理链

```
归一化：fps=24, scale/pad 到 1080x1920, format=yuv420p, libx264（参数统一后再拼接）
单镜头：[视频] + [人声] + [字幕烧录] → clip.mp4（时长 = TTS 实际时长）
拼接：  concat demuxer（参数已归一，按 scene_index 排序）→ 全集视频
字幕：  按累计时间轴生成整集 SRT，整集烧录或外挂
混音：  amix 三轨（人声 + 音效 + BGM），BGM 经 sidechaincompress 闪避，统一到人声轨总长
导出：  1080x1920 / 720x1280，H.264(high, yuv420p) + AAC，-movflags +faststart
```

### 3.5 任务调度与管理层

串起全流程，管理状态，处理异常，控制成本。

#### 3.5.1 任务状态机

任务（集）级与镜头级分离：

```
任务级：
CREATED → TEXT_GENERATING → TEXT_DONE → [人工审核分镜] → TTS_GENERATING → TTS_DONE
    → IMAGE_GENERATING → IMAGE_DONE
    → VIDEO_GENERATING → VIDEO_DONE
    → COMPOSITING → DONE
PARTIAL_FAILED：部分镜头失败，仅对失败镜头重试，不阻塞整集
FAILED：关键环节（文本 / 合成）失败
PAUSED：预算超限或人工暂停，补齐预算后可恢复

镜头级：
PENDING → TTS_RUNNING → TTS_DONE → IMAGE_RUNNING → IMAGE_DONE → VIDEO_RUNNING → VIDEO_DONE → DONE
    （任一环节失败 → RETRYING（retry_count + 1）→ 超过 max_retry → FAILED_MANUAL）
```

- 每步产物完成即登记（数据库 + 文件），重试 / 续跑只处理未完成镜头，已成功产物直接复用（幂等）
- 审核中改动分镜（如修改台词）触发**级联失效**：该镜头的 TTS / 图片 / 视频产物作废并回到 PENDING
- 重试次数按「镜头 + 环节」记录，单环节超过 `max_retry` 标记 `FAILED_MANUAL` 等待人工处理

#### 3.5.2 核心功能

- **队列管理**：支持批量提交任务；按阶段使用**带限流的 worker 池并发执行**（文本类低并发、生图 / TTS 并发 4~6、视频生成并发 2~3，具体值可配），既避免串行导致单集耗时过长，也不超过供应商 QPS 上限
- **失败重试**：单镜头失败自动重试 N 次，超过阈值标记为人工处理；重试消耗计入预算
- **幂等与断点续跑**：每个镜头产物落盘后在 `tasks.db` 登记状态，任务中断 / 重启后从最后一个未完成镜头继续，已成功产物不重复调用 API
- **预算监控**：
  - 各模块实时统计 token / 调用次数 / 费用（单位：元，按配置单价估算）
  - 预算分项目级与单集级（`budget_per_project` / `budget_per_episode`），超预算自动暂停（任务进入 PAUSED），人工确认后可继续
  - 每日 / 每月费用统计报表
  - 预算估算需包含重试开销：`max_retry = 3` 时最坏为单次成本的 4 倍，建议按期望成本 1.2~1.4 倍预留
- **素材归档**：按项目-集数-镜头三级目录存储所有中间产物

#### 3.5.3 标准目录结构

```
project_name/
├── tasks.db                   # SQLite：任务、镜头、产物、调用计费
├── logs/                      # 运行日志
├── cache/                     # 接口响应缓存 / 断点续跑临时文件
├── voice_profiles.json        # 音色映射表
├── characters/                # 角色基准图与设定
│   ├── hero/
│   │   ├── char_card.json
│   │   ├── base/              # 定妆图与基准图（front/side/...）
│   │   └── costume/           # 多服饰参考图
│   └── heroine/
├── episodes/
│   ├── ep01/
│   │   ├── script.json        # 完整分镜脚本
│   │   ├── images/            # 静态分镜图
│   │   ├── videos/            # 动态镜头片段
│   │   ├── audio/             # 配音、音效、BGM
│   │   ├── subs/              # 字幕文件
│   │   └── output/            # 成片
│   └── ep02/
└── config.json                # 项目全局配置
```

#### 3.5.4 SQLite 表设计

```sql
-- 任务（集）
CREATE TABLE tasks (
  id           TEXT PRIMARY KEY,   -- ep01
  project      TEXT NOT NULL,
  status       TEXT NOT NULL,      -- CREATED/TEXT_GENERATING/.../DONE/PAUSED/PARTIAL_FAILED/FAILED
  stage        TEXT,               -- 当前环节
  budget_limit REAL,               -- 元
  cost_actual  REAL DEFAULT 0,
  created_at   TEXT,
  updated_at   TEXT
);

-- 镜头
CREATE TABLE scenes (
  id           TEXT PRIMARY KEY,   -- ep01_sc005
  task_id      TEXT NOT NULL,
  scene_index  INTEGER NOT NULL,
  status       TEXT NOT NULL,      -- PENDING/TTS_RUNNING/.../DONE/FAILED_MANUAL
  retry_count  INTEGER DEFAULT 0,
  shot_json    TEXT NOT NULL,      -- 分镜单元 JSON 快照
  content_hash TEXT,               -- 分镜内容哈希；变化时触发级联失效
  updated_at   TEXT
);

-- 产物
CREATE TABLE assets (
  scene_id     TEXT NOT NULL,
  kind         TEXT NOT NULL,      -- tts/image/video/sub/clip
  file_path    TEXT NOT NULL,
  duration_sec REAL,
  status       TEXT NOT NULL,
  updated_at   TEXT,
  PRIMARY KEY (scene_id, kind)
);

-- 调用与计费
CREATE TABLE api_calls (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id    TEXT,
  scene_id   TEXT,
  stage      TEXT,
  provider   TEXT,
  model      TEXT,
  units      REAL,
  unit_cost  REAL,
  cost_est   REAL,
  tokens_in  INTEGER,
  tokens_out INTEGER,
  ok         INTEGER,
  error      TEXT,
  created_at TEXT
);
```

### 3.6 Agent 协作层（全量交付内置）

> 完整设计见《agent-video-Agent架构与全量交付设计.md》，此处为总览。

采用「**确定性编排骨架 + 受控多 Agent**」：状态机、检查点、预算、门禁由代码驱动，决策与质检由专职 Agent 在受限工具集与有界循环内完成，所有副作用经 Tool Gateway。

| 角色 | 职责 | 权限要点 |
|------|------|----------|
| Supervisor（编排器） | 任务规划、派单、校验提案、门禁、预算、升级人工 | 唯一可 Apply 提案与推进状态机 |
| ShowrunnerAgent | 人设卡 / 世界观 / 分集大纲生成与澄清 | 提案写入 + ask_human |
| WriterAgent | 章节续写、章节摘要、新增剧情事实 | 只读上下文 + propose_fact |
| StoryboardAgent | 章节 → 分镜 JSON | 只读 + schema.validate + propose_scene_edit |
| CriticAgent | 独立质检（OOC / 连续性 / 枚举 / 合规） | 全只读，无写工具与外部调用 |
| ArtDirectorAgent | 定妆图 / 基准图方案、参考图选择、生图 prompt、生图质检 | image.* + propose_image_plan |
| AudioDirectorAgent | 音色 / 情绪映射、TTS 质检、音效匹配 | tts.* + propose_audio_plan |
| VideoDirectorAgent | 运镜适配、时长档位、视频质检、降级决策 | video.* + kenburns + propose_video_plan |
| ComposeAgent | 字幕 / 混音参数、合成触发、成片质检 | compose.* + propose_compose_plan |

核心机制：

- **有界循环**：Step / Token / 费用三重上限，超限升级人工；每步落检查点可续跑
- **Proposal → Validate → Apply**：Agent 只产出提案，Supervisor 校验通过后才落库 / 触发媒体生成
- **Tool Gateway**：权限矩阵、预算预检、限流熔断、内容哈希幂等缓存、全量审计
- **记忆体系**：工作记忆（滚动摘要）+ 项目圣经（固定前缀、缓存友好）+ Canon 事实库（SQLite FTS5）+ 情景摘要
- **护栏**：Input / Output / Policy / Budget / Human 五道门 + 3 个人工审核门（设定确认、分镜审核、成片审核）
- **高可用**：状态恢复、Worker 看门狗、供应商 failover 链（视频最终降级 Ken Burns）、每日备份、doctor 自检、告警

---

## 4. 标准工作流时序

### 步骤 1：项目初始化

1. 录入角色设定、世界观、总大纲
2. 生成定妆图 → 以定妆图衍生基准图（多角度 / 表情 / 服饰），人工挑选确认
3. 配置画风、音色（voice_profiles）、分辨率、并发数、预算上限等全局参数

### 步骤 2：单集分镜生成

1. 输入集数与本集概要
2. DeepSeek 生成小说正文片段（每章 1500-2500 字）
3. DeepSeek 将正文转为结构化分镜 JSON（约 30-40 个镜头，每镜头 1-2 句台词）
4. 生成对应英文生图内容 Prompt（画风前缀由代码拼接）

### 步骤 3：分镜审核（人工，低成本门禁）

1. 人工确认分镜 JSON（镜头数、台词、景别、运镜）
2. 确认后再进入后续付费环节；修改台词 / 分镜会触发对应镜头的级联失效

### 步骤 4：批量配音（TTS 先行）

1. 遍历分镜 `dialogues`，按角色音色调用 TTS
2. 汇总每个镜头实际时长 = 台词音频总时长 + 气口，回写数据库，作为后续生图 / 视频 / 合成的时长依据
3. 根据场景标签匹配音效与 BGM 片段

### 步骤 5：批量生成分镜图

1. 遍历分镜列表，逐个调用生图接口
2. 自动带入对应角色基准图，画风前缀由代码统一拼接
3. 失败自动重试，成功归档

### 步骤 6：批量生成动态镜头

1. 遍历静态分镜图，逐个调用视频生成接口
2. 按镜头实际时长选择视频模型时长档位（取 ≥ 时长的最小档位），运镜参数经适配层转换
3. 生成后裁剪到目标时长

### 步骤 7：自动合成成片

1. 片段归一化后 ffmpeg 逐镜头合成画面、语音、字幕
2. 按 `scene_index` 顺序拼接所有镜头
3. 按累计时间轴生成整集字幕
4. 混音处理与人声闪避，输出最终视频文件

### 步骤 8：人工审核成片

1. 预览成片
2. 标记不合格镜头，单独重跑（只重跑该镜头，不影响已完成镜头）
3. 确认后归档

---

## 5. 技术选型方案

| 模块 | 入门方案（省事、低投入） | 进阶方案（长期量大、边际成本低） |
|------|--------------------------|----------------------------------|
| 文本 | DeepSeek API（flash + pro 混合） | DeepSeek API（不变） |
| 生图 | 通义万相 API / 即梦 API | 本地 Flux + ComfyUI API 服务 |
| 动态视频 | Vidu API / MiniMax H3 API | 本地 Wan 系列模型 |
| 配音 | 火山引擎语音 API | 本地 CosyVoice |
| 视频合成 | ffmpeg 命令行 | ffmpeg 命令行（不变） |
| 调度与管理 | Python 脚本 + SQLite | Python 脚本 + SQLite + 简易 Web 管理页 |

### 5.1 选型决策要点

- **冷启动 / 试错**：全 API 路线，零硬件投入，先验证题材与节奏
- **月产 20 集以上**：优先把生图、TTS 本地化；视频生成成本最高，按单集质量要求再决定是否本地化
- **一致性优先**：所有图像 / 视频入口必须支持参考图（角色基准图），否则不纳入选型；上述 API 接入前需逐项核实参考图 / 主体保持能力与多参考图上限，以核实结果维护候选清单
- **并发与限流**：各供应商 QPS / 并发上限写入适配层配置，调度层按阶段并发（见 3.5.2）
- **时长档位**：视频模型需支持或可裁剪到目标时长（≥ 目标时长的最小档位生成后裁剪）

---

## 6. 数据结构与配置模板

### 6.1 分镜单元（Scene）

```json
{
  "episode_id": "ep01",
  "scene_index": 5,
  "scene_id": "ep01_sc005",
  "duration_sec": 3.5,
  "shot_type": "medium_shot",
  "camera_move": "slow_pan_right",
  "characters": [
    {
      "name": "男主",
      "pose": "侧身站立",
      "expression": "惊讶",
      "costume": "黑色风衣"
    }
  ],
  "scene_description": "雨夜街道，霓虹灯牌倒映在积水路面",
  "image_prompt": "young man in black trench coat standing sideways on a rainy street at night, neon signs reflecting on wet pavement, medium shot, moody lighting",
  "dialogues": [
    {
      "speaker": "男主",
      "type": "inner",
      "emotion": "惊讶",
      "text": "怎么会在这里遇到她？"
    }
  ]
}
```

说明：

- `duration_sec` 为 LLM 预估，仅作参考；最终时长由 TTS 实际音频时长决定并回写数据库
- `image_prompt` 只含画面内容，**不含画风前缀**（由代码统一拼接 `art_style_prefix`）
- 字幕文本由 `dialogues` 派生，不再单独维护；`subtitle_text` 可作为可选的覆盖字段
- 台词类型 `type`：`dialogue` 对白 / `narration` 旁白 / `inner` 内心独白；无台词镜头 `dialogues` 为空数组
- 镜头内多条台词按 `dialogues` 顺序合成，每条记录音频时长，用于字幕对齐

### 6.2 角色卡（char_card.json）

```json
{
  "name": "男主",
  "age": 22,
  "gender": "male",
  "appearance": "黑色短发，丹凤眼，身形偏瘦",
  "default_costume": "黑色风衣，白色内搭，深色长裤",
  "voice_type": "male_young",
  "base_images": [
    "characters/hero/base/front.png",
    "characters/hero/base/side.png"
  ],
  "costume_images": {
    "黑色风衣": ["characters/hero/costume/black_trench.png"]
  },
  "personality": "外表冷淡，内心敏感"
}
```

### 6.3 音色映射表（voice_profiles.json）

```json
{
  "male_young": {
    "provider": "volcengine",
    "voice_id": "zh_male_xxx",
    "emotion_map": {
      "平静": "neutral",
      "惊讶": "surprised"
    },
    "speed": 1.0,
    "volume": 0.9
  }
}
```

### 6.4 项目全局配置（config.json）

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
  "providers": {
    "text": {
      "model": "deepseek-flash",
      "model_high": "deepseek-v4-pro",
      "api_key_env": "DEEPSEEK_API_KEY"
    },
    "image": {
      "provider": "wanxiang",
      "api_key_env": "IMAGE_API_KEY",
      "concurrency": 4
    },
    "video": {
      "provider": "minimax",
      "model": "MiniMax-H3",
      "api_key_env": "VIDEO_API_KEY",
      "concurrency": 2
    },
    "tts": {
      "provider": "volcengine",
      "api_key_env": "TTS_API_KEY",
      "voices_file": "voice_profiles.json",
      "concurrency": 4
    }
  },
  "paths": {
    "db": "tasks.db",
    "logs": "logs",
    "cache": "cache"
  },
  "tts_config": {
    "speed": 1.0,
    "volume": 0.9,
    "pause_between_lines_sec": 0.3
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

> API Key 一律通过环境变量读取（`api_key_env` 仅存变量名），不得写入配置文件或代码。

### 6.5 枚举值约束

| 字段 | 可选值 |
|------|--------|
| `scene_id` | 格式 `{episode_id}_sc{三位序号}`，集内唯一；按 `scene_index` 排序 |
| `shot_type` | `close_up` 特写、`medium_shot` 中景、`wide_shot` 全景、`over_shoulder` 过肩 |
| `camera_move` | `static`、`slow_pan_left`、`slow_pan_right`、`zoom_in`、`zoom_out`、`parallax`（API 模型不支持视差时回退 Ken Burns） |
| `dialogues[].type` | `dialogue` 对白、`narration` 旁白、`inner` 内心独白 |

---

## 7. 核心提示词模板

### 7.1 分镜转换 System Prompt（DeepSeek 用）

```
你是专业漫剧分镜师。将输入的小说段落转换为结构化分镜 JSON。
要求：
1. 按剧情节奏拆分镜头：每镜头 1-2 句台词（约 30-60 字原文），单集约 30-40 个镜头
2. 景别 shot_type 可选值：close_up(特写)、medium_shot(中景)、wide_shot(全景)、over_shoulder(过肩)
3. 运镜类型 camera_move 可选值：static、slow_pan_left、slow_pan_right、zoom_in、zoom_out、parallax
4. duration_sec 仅给出 2-5 秒的预估，最终时长由配音音频决定
5. image_prompt 字段输出英文画面提示词，只描述画面内容（角色动作 + 场景 + 光影 + 构图），不要写画风词（画风前缀由程序统一拼接）
6. dialogues 为数组，type 可选值：dialogue(对白)、narration(旁白)、inner(内心独白)；无台词镜头输出空数组
7. 严格输出合法 JSON 对象 {"scenes": [...]}，不要额外解释文字，不要 markdown 包裹
8. 保持角色设定一致性，参考提供的角色卡信息；scene_id 格式为 ep{集号}_sc{三位序号}，scene_index 从 1 递增

输出格式示例：
{
  "scenes": [
    {
      "episode_id": "ep01",
      "scene_index": 1,
      "scene_id": "ep01_sc001",
      "duration_sec": 3,
      "shot_type": "wide_shot",
      "camera_move": "slow_pan_right",
      "characters": [
        {
          "name": "角色名",
          "pose": "动作姿态",
          "expression": "表情",
          "costume": "服饰"
        }
      ],
      "scene_description": "中文场景描述",
      "image_prompt": "英文画面提示词（不含画风前缀）",
      "dialogues": [
        {
          "speaker": "角色名",
          "type": "dialogue",
          "emotion": "情绪",
          "text": "台词内容"
        }
      ]
    }
  ]
}
```

### 7.2 小说正文续写 System Prompt（建议）

```
你是网文作者，负责按给定人设与大纲续写章节。
要求：
1. 严格遵循角色卡中的性格、口癖与服饰设定，不得 OOC
2. 保持前文情节连贯，不新增与当前主线无关的支线
3. 语言节奏适配短视频漫剧：多对话、少大段心理描写，场景转换清晰
4. 每章 1500-2500 字（约对应一集 90-120 秒、30-40 个镜头），章末保留钩子
5. 输出纯正文，不要章节标题之外的解释
```

### 7.3 调用骨架（Python，OpenAI 兼容）

```python
import json
import os

from openai import OpenAI

client = OpenAI(
    api_key=os.environ["DEEPSEEK_API_KEY"],
    base_url="https://api.deepseek.com",
)


def call_deepseek(
    sys_prompt: str,
    user_content: str,
    model: str = "deepseek-flash",
    *,
    json_mode: bool = False,
    temperature: float = 0.7,
    max_tokens: int = 4096,
):
    kwargs = {}
    if json_mode:
        # json_object 要求顶层为 object，且 prompt 中必须出现 "JSON" 字样
        kwargs["response_format"] = {"type": "json_object"}
        temperature = min(temperature, 0.3)  # 结构化输出降低随机性
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_content},
        ],
        temperature=temperature,
        max_tokens=max_tokens,
        **kwargs,
    )
    return resp.choices[0].message.content


def storyboard_scenes(chapter_text: str, sys_prompt: str):
    """分镜转换：json_mode + {"scenes": [...]} 包装 + 解析校验重试。"""
    for _ in range(3):
        raw = call_deepseek(
            sys_prompt,
            chapter_text,
            json_mode=True,
            max_tokens=8192,
        )
        try:
            data = json.loads(raw)
            scenes = data["scenes"]
            if isinstance(scenes, list) and scenes:
                return scenes
        except (json.JSONDecodeError, KeyError, TypeError):
            pass
    raise RuntimeError("分镜 JSON 解析失败，已重试 3 次，转人工处理")
```

> 要点：分镜用 `json_mode=True` 且输出 `{"scenes": [...]}` 对象包装（`json_object` 不接受顶层数组）；正文续写用 `json_mode=False`；必须显式设置 `max_tokens` 并做解析失败重试。

---

## 8. 成本与性能估算

以 **单集 90 秒、约 30 个镜头、正文 1500-2500 字（台词约 350-450 字）** 为例，基于 API 路线估算（单价为 2026-12 量级，仅作参考，接入前以各平台官网为准）：

| 环节 | 消耗量级 | 成本区间（人民币） | 备注 |
|------|----------|------------------|------|
| 文本（小说+分镜+提示词） | 1-2 万 tokens | 0.1 - 0.5 元 | flash 为主，成本极低 |
| 生图 30 张 | 30 次调用 | 3 - 15 元 | 不同平台单价差异较大 |
| 动态视频 30 个 | 30 次调用 | 30 - 90 元 | 按 4~6s 最小档位计，生成后裁剪；成本最高环节 |
| 配音 30 条 | 约 350-450 字 | 0.5 - 3 元 | 按字数计费 |
| 音效 / BGM | 本地素材库 | 0（一次性采购 / 自制） | 需合法授权 |
| 重试冗余 | 约 20%-40% | 约 7 - 40 元 | `max_retry=3` 最坏为单次成本 4 倍 |
| **单集合计** | - | **约 40 - 150 元/集** | 不含基准图与人工 |

### 8.1 单集耗时估算（阶段内并发）

| 阶段 | 并发 | 耗时估算（单集 30 镜头） |
|------|------|--------------------------|
| 文本生成 + 分镜转换 | 1 | 1 - 3 分钟 |
| TTS 配音（30 条台词） | 4 | 1 - 2 分钟 |
| 生图（30 张） | 4 | 3 - 8 分钟 |
| 视频生成（30 个） | 2 - 3 | 10 - 30 分钟 |
| 合成导出 | 1 | 1 - 2 分钟 |
| **合计** | - | **约 20 - 45 分钟/集**（全部降级为 Ken Burns 时约 5-10 分钟） |

> **本地部署方案**：一次性显卡投入 8000-20000 元，之后边际成本接近电费，适合月产 20 集以上的量产场景。选定显卡前需按同时加载的生图 + 视频 + TTS 模型核算显存需求。

### 8.2 成本控制要点

- 尽量集中续写，复用相同上下文前缀，命中缓存优惠
- 草稿 / 续写用 flash，仅关键章节、台词、分镜校验上 pro
- 项目级与单集级双预算上限 + 余额告警，避免异常批量调用；重试成本计入预算
- 视频生成先小样验证，再批量跑全集
- 在分镜阶段做人工审核门禁，避免高成本环节为错误脚本买单

---

## 9. 全量交付实施计划

> 本项目**不分期发布**，以下全部能力在唯一版本中一次交付；内部按工作流并行开发、最后统一集成验收（详见《agent-video-Agent架构与全量交付设计.md》第 11 章）。

### 9.1 交付范围

**Agent 架构**
- Supervisor 编排器 + 8 个专职 Agent（总编剧 / 编剧 / 分镜师 / 审校 Critic / 美术指导 / 配音导演 / 动态导演 / 剪辑）
- 有界 tool-calling 运行时：检查点续跑、滚动摘要、步数 / Token / 费用上限
- Tool Gateway：权限矩阵、预算预检、限流、熔断、幂等缓存、审计落库
- 记忆体系：工作记忆 + 项目圣经 + Canon 事实库（SQLite FTS5）+ 情景摘要
- 护栏：Input / Output / Policy / Budget / Human 五道门 + 3 个人工审核门 + 自动升级人工

**生产链路**
- 文本（DeepSeek `deepseek-flash` 全覆盖，`model_high` 缺省回退）
- TTS 先行（audio-first 时间轴）、生图 + 角色一致性、AI 视频生成 + Ken Burns 降级、ffmpeg 合成（ASS/SRT 字幕、三轨混音、多规格导出）
- Provider 适配器协议：生图 / 视频 / TTS 各支持 failover 链与本地模型接入

**高可用**
- 检查点续跑、幂等缓存、看门狗与 Worker 进程池、供应商熔断 / failover / 降级
- 项目级 + 单集级预算守卫、磁盘水位保护、每日备份 / 恢复、启动自检 doctor、告警通道

**使用体验（Web 控制台）**
- 总览、角色与世界观、单集工作台（分镜在线编辑 / 拖拽 / 审核 / 实时进度）、镜头详情与 Agent 轨迹、成片预览与导出、运行轨迹、费用报表、设置
- SSE 实时推送与断线补发、缩略图、Range 流式播放、失败一键重跑、首启引导

### 9.2 发布验收（DoD）

1. 单集 30+ 镜头端到端自动产出 1080p + 720p 成片（AI 视频 + Ken Burns 两条路径可切换）
2. 运行中强杀主进程 / Worker 后重启自动续跑，无重复 API 计费
3. 模拟主供应商不可用 → 自动 failover / 降级，任务不失败
4. 预算超限 → 任务 PAUSED + 告警，恢复预算后继续
5. Web 控制台走通：建项目 → 基准图 → 分镜审核编辑 → 实时进度 → 镜头详情 / 轨迹 → 成片导出 → 费用报表 → 备份恢复
6. 单元 / 集成 / 故障注入测试全部通过，`doctor` 全绿

### 9.3 部署形态

- 单机自用（Windows 11 为主，可迁移 Linux）：`agent-video serve` 常驻服务 + Worker 进程池，由守护工具自动拉起
- 不引入外部中间件；未来多机扩容再按演进路径升级

---

## 10. 全量交付内置增强能力

以下原扩展项已并入本次全量交付：

1. **多项目管理**：同时运行多个小说项目，素材与配置完全隔离，队列并发数可配（`max_active_tasks`）
2. **多平台导出**：一键导出抖音 9:16、B站 16:9、横版预告等多规格成片
3. **智能质检**：CriticAgent / ArtDirectorAgent 自动检测 OOC、连续性错误、崩脸、穿模、画面闪烁，输出问题清单并可一键采纳修复
4. **数据看板**：产出效率、成本趋势、合格率、Agent 成功率统计分析（Web 控制台内置费用报表）
5. **人设 / 剧情检索**：Canon 事实库 + SQLite FTS5 关键词检索（本地向量检索作为可选升级开关）
6. **风格迁移**（保留为后续可选）：一套分镜批量生成多种画风版本

---

## 11. 风险与注意事项

### 11.1 版权合规

- 各模型 API 的输出商用授权需分别确认，避免侵权风险
- 角色基准图、BGM、音效素材需拥有合法商用授权
- AI 辅助创作内容发布至网文平台时，需遵守平台 AI 申报规则
- 投稿签约前仔细核对**漫剧 / 短视频改编权归属**，若打算自行改编变现，避免签订独家转让条款

### 11.2 技术风险

- 生图与视频生成存在随机性，需通过参考图 + 固定 Prompt 降低方差
- 多角色同框时参考图易串脸串色，需降级策略或人工复审
- API 服务存在限流与波动，必须实现重试与降级机制；供应商参考图 / 时长档位能力以接入时实测为准
- 长篇剧情存在人设漂移风险，需定期校验人设一致性
- 不直接使用他人图片作为角色参考图商用

### 11.3 成本风险

- 视频生成环节成本占比最高，批量生产前先做小范围成本验证
- 设置项目级与单集级预算上限，避免异常调用导致超额扣费；重试与档位裁剪按最坏情况预留
- 长期量产优先考虑本地部署，摊薄边际成本
