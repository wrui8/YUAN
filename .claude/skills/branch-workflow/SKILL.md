---
name: branch-workflow
description: YUAN作 仓库分支与合并工作流约束（main / dev / 文 / 声 / 音 / 视 / 全）。在 D:\sd-code\agent-video（GitHub wrui8/YUAN）里改代码、提交、push、建分支、合并、开 PR、发版时必须使用。强制：main 禁止直接 commit/push/合并，只能 dev→main 开 PR 由负责人审核；dev 可直接合并；需求按模块在 文/声/音/视/全 分支开发；密钥与产物不入库；提交前跑 pytest。
---

# YUAN作 分支工作流（强制执行）

本 skill 同时是**行为约束**：在 YUAN 仓库里做任何代码变更前后都必须按此执行。

## 铁律

1. **main 受保护**：绝不直接 commit / push / 本地 merge 到 `main`。`main` 的变更只能来自 GitHub 本地 PR（head=`dev` → base=`main`），并由负责人（wrui8 / wangrui1）review 后合并。
2. **dev 是集成分支**：模块分支可以直接合并进 `dev`（`git merge --no-ff <模块>` + push），无需 PR / 审核；合并前保证 `pytest -q` 通过。
3. **五个模块分支（从 dev 拉出）**：
   - `文`：文本模块（章节「章」、分镜生成/编辑、Writer/Storyboard/Critic 文本 Agent、文 Tab）
   - `声`：配音模块（TTS 阶段、voice_profiles、音色、local_tts / volcengine 适配、声 Tab）
   - `音`：音频资源模块（音效/BGM 素材匹配、时间轴、音频拼接、字幕 ASS/SRT 等）
   - `视`：视觉模块（生图 comfyui/wanxiang、角色参考图、动态镜头 minimax/vidu/KenBurns、ffmpeg 合成输出、图 / 大结果 Tab）
   - `全`：全流程与公共底座（一条龙 Supervisor 编排、Agent 运行时/工具网关/预算、API/CLI、Web 外壳、配置、文档、发版）
4. **只允许在 `dev` 与 `文 / 声 / 音 / 视 / 全` 上提交**；其他分支名会被 `.githooks/pre-commit` 拦截（临时分支用 `ALLOW_ANY_BRANCH=1`，仅限用户明确同意）。
5. **密钥与产物绝不入库**：`config.json`、`.env`、`.env.*`、`tasks.db*`、`episodes/`、`characters/`、`cache/`、`logs/`、`backups/`、`node_modules/` 均已在 `.gitignore`；提交前必须看 `git status`。

## 标准操作流程

1. 查当前分支：`git branch --show-current`
   - 若在 `main`：**立刻停止**，按需求切到对应模块分支：`git checkout <文|声|音|视|全>`（首次不存在则 `git checkout -b <模块> dev`）
   - 落后于 dev 时先同步：`git merge dev`
2. 确认本地钩子已启用：`git config core.hooksPath` 应为 `.githooks`（否则执行 `git config core.hooksPath .githooks`）
3. 开发改动 → `pytest -q` 全绿 → `git status` 确认没有 `config.json` / `.env` / 产物
4. 提交：`git add -A && git commit -m "type(scope): 描述"`
   - scope 取 `文 / 声 / 音 / 视 / 全`（如 `feat(文): 章节支持片段范围拆集`、`fix(视): comfyui 参考图占位符转义`）
   - type 用 feat / fix / docs / refactor / test / chore；需要时结尾加 `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`
5. push 模块分支：`git push origin <模块>`
6. 合入 dev（可直接合）：
   ```bash
   git checkout dev && git pull origin dev
   git merge --no-ff <模块> -m "merge(<模块>): 变更摘要"
   git push origin dev
   ```
7. 发布到 main **只能开 PR**：GitHub → Pull requests → New pull request → base `main` ← compare `dev` → 填写说明 → 等负责人审核合并。

## 禁止事项

- 禁止 `git push origin main`、`git push --force`、在本地 merge 后 push 到 main
- 禁止在 `main` 上直接改文件提交
- 禁止把 `D:\ai-projects\my-drama` 里的 `config.json`（含密钥）或任何产物拷入仓库
- 禁止擅自用 `ALLOW_MAIN_COMMIT=1` / `ALLOW_MAIN_PUSH=1` / `ALLOW_ANY_BRANCH=1` 绕过钩子（除非用户明确要求）

## 流程速查

```bash
git checkout 文 && git merge dev          # 1) 进入模块分支并同步
# ... 开发 ...
pytest -q && git status                   # 2) 验证 + 防泄漏
git add -A && git commit -m "feat(文): ..."  # 3) 提交
git push origin 文                        # 4) 推送模块分支
git checkout dev && git pull && git merge --no-ff 文 && git push origin dev  # 5) 直接合并 dev
# 6) 发版：GitHub 开 PR dev → main，负责人审核合并
```
