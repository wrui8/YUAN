from __future__ import annotations

from ..util import now_iso
from .database import Database

SCHEMA_VERSION = 1

SCHEMA_SQL = """
-- === 任务（集） ===
CREATE TABLE IF NOT EXISTS schema_version (
  version    INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
  id             TEXT PRIMARY KEY,
  project        TEXT NOT NULL,
  status         TEXT NOT NULL,
  stage          TEXT,
  budget_limit   REAL,
  cost_actual    REAL NOT NULL DEFAULT 0,
  approved_at    TEXT,
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);

-- === 镜头 ===
CREATE TABLE IF NOT EXISTS scenes (
  id                 TEXT PRIMARY KEY,
  task_id            TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  scene_index        INTEGER NOT NULL,
  status             TEXT NOT NULL,
  shot_json          TEXT NOT NULL,
  content_hash       TEXT NOT NULL,
  final_duration_sec REAL,
  updated_at         TEXT NOT NULL,
  UNIQUE (task_id, scene_index)
);
CREATE INDEX IF NOT EXISTS idx_scenes_task_status ON scenes(task_id, status);

-- === 章节（文本模块单位：章，独立于集） ===
CREATE TABLE IF NOT EXISTS chapters (
  id          TEXT PRIMARY KEY,            -- ch01
  project     TEXT NOT NULL,
  chapter_no  INTEGER NOT NULL DEFAULT 1,
  title       TEXT NOT NULL DEFAULT '',
  summary     TEXT NOT NULL DEFAULT '',
  text        TEXT NOT NULL DEFAULT '',
  status      TEXT NOT NULL DEFAULT 'DRAFT',   -- DRAFT / FINAL
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);

-- === 章 ↔ 集 多对多关联（一章可拆多集 / 多章可合一集，记录片段范围） ===
CREATE TABLE IF NOT EXISTS episode_chapters (
  episode_id   TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  chapter_id   TEXT NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
  part_no      INTEGER NOT NULL DEFAULT 1,   -- 同一章拆多集时的段序号
  range_start  INTEGER,                      -- 可选：章节正文起始字符下标
  range_end    INTEGER,                      -- 可选：章节正文结束字符下标（不含）
  seq          INTEGER NOT NULL DEFAULT 1,   -- 该集内章节拼接顺序
  PRIMARY KEY (episode_id, chapter_id, part_no)
);

-- === 镜头阶段状态 ===
CREATE TABLE IF NOT EXISTS scene_stage_state (
  scene_id    TEXT NOT NULL REFERENCES scenes(id) ON DELETE CASCADE,
  stage       TEXT NOT NULL,
  status      TEXT NOT NULL,
  retry_count INTEGER NOT NULL DEFAULT 0,
  last_error  TEXT,
  updated_at  TEXT NOT NULL,
  PRIMARY KEY (scene_id, stage)
);
CREATE INDEX IF NOT EXISTS idx_stage_status ON scene_stage_state(stage, status);

-- === 产物 ===
CREATE TABLE IF NOT EXISTS assets (
  scene_id     TEXT NOT NULL REFERENCES scenes(id) ON DELETE CASCADE,
  kind         TEXT NOT NULL,
  variant      TEXT NOT NULL DEFAULT 'main',
  file_path    TEXT NOT NULL,
  duration_sec REAL,
  status       TEXT NOT NULL,
  meta_json    TEXT,
  provider     TEXT,               -- 产出该产物的 provider，如 fake / comfyui / wanxiang / kenburns
  model        TEXT,               -- 子类：具体模型名，如 sd_xl_base_1.0 + IPAdapter / wanx2.1-t2i-turbo / kokoro
  engine       TEXT,               -- 大类：local / external / fake（由 provider 归类）
  updated_at   TEXT NOT NULL,
  PRIMARY KEY (scene_id, kind, variant)
);

-- === API 调用与计费 ===
CREATE TABLE IF NOT EXISTS api_calls (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id      TEXT,
  scene_id     TEXT,
  stage        TEXT NOT NULL,
  provider     TEXT NOT NULL,
  model        TEXT,
  units        REAL,
  unit_cost    REAL,
  cost_est     REAL NOT NULL DEFAULT 0,
  tokens_in    INTEGER,
  tokens_out   INTEGER,
  cache_hit_tokens INTEGER,
  ok           INTEGER NOT NULL,
  error        TEXT,
  created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_api_calls_task_time ON api_calls(task_id, created_at);
CREATE INDEX IF NOT EXISTS idx_api_calls_time ON api_calls(created_at);

-- === 内容缓存索引 ===
CREATE TABLE IF NOT EXISTS cache_entries (
  cache_key  TEXT PRIMARY KEY,
  kind       TEXT NOT NULL,
  file_path  TEXT NOT NULL,
  meta_json  TEXT,
  created_at TEXT NOT NULL
);

-- === Agent 运行 ===
CREATE TABLE IF NOT EXISTS agent_runs (
  id            TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL,
  scene_id      TEXT,
  stage         TEXT NOT NULL,
  agent         TEXT NOT NULL,
  status        TEXT NOT NULL,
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
CREATE INDEX IF NOT EXISTS idx_agent_runs_task ON agent_runs(task_id, started_at);

CREATE TABLE IF NOT EXISTS agent_steps (
  run_id       TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
  step_no      INTEGER NOT NULL,
  kind         TEXT NOT NULL,
  content      TEXT,
  tool_name    TEXT,
  tokens       INTEGER DEFAULT 0,
  created_at   TEXT NOT NULL,
  PRIMARY KEY (run_id, step_no)
);

CREATE TABLE IF NOT EXISTS tool_calls (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id          TEXT,
  task_id         TEXT,
  scene_id        TEXT,
  agent           TEXT NOT NULL,
  tool            TEXT NOT NULL,
  args_hash       TEXT NOT NULL,
  idempotency_key TEXT,
  status          TEXT NOT NULL,
  cost_est        REAL DEFAULT 0,
  duration_ms     INTEGER,
  error           TEXT,
  created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tool_calls_run ON tool_calls(run_id);

CREATE TABLE IF NOT EXISTS checkpoints (
  run_id      TEXT NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
  step_no     INTEGER NOT NULL,
  state_json  TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  PRIMARY KEY (run_id, step_no)
);

CREATE TABLE IF NOT EXISTS proposals (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id       TEXT,
  task_id      TEXT NOT NULL,
  scene_id     TEXT,
  kind         TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  status       TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  applied_at   TEXT
);

CREATE TABLE IF NOT EXISTS approvals (
  id            TEXT PRIMARY KEY,
  task_id       TEXT NOT NULL,
  scene_id      TEXT,
  gate          TEXT NOT NULL,
  run_id        TEXT,
  reason        TEXT,
  options_json  TEXT,
  status        TEXT NOT NULL,
  requested_at  TEXT NOT NULL,
  decided_at    TEXT,
  decided_by    TEXT,
  note          TEXT
);

-- === 剧情事实库 + FTS5 ===
CREATE TABLE IF NOT EXISTS canon_facts (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  project      TEXT NOT NULL,
  subject      TEXT NOT NULL,
  predicate    TEXT NOT NULL,
  value        TEXT NOT NULL,
  source_scene TEXT,
  status       TEXT NOT NULL DEFAULT 'CONFIRMED',
  created_at   TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS canon_facts_fts USING fts5(
  subject, predicate, value, fact_id UNINDEXED, tokenize='trigram'
);

CREATE TABLE IF NOT EXISTS episode_summaries (
  episode_id  TEXT PRIMARY KEY,
  summary     TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scene_summaries (
  scene_id   TEXT PRIMARY KEY,
  summary    TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prompt_versions (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  name         TEXT NOT NULL,
  version      INTEGER NOT NULL,
  content      TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  active       INTEGER NOT NULL DEFAULT 1,
  created_at   TEXT NOT NULL,
  UNIQUE (name, version)
);

CREATE TABLE IF NOT EXISTS worker_heartbeats (
  worker_id      TEXT PRIMARY KEY,
  pid            INTEGER,
  last_heartbeat TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS provider_health (
  provider      TEXT NOT NULL,
  capability    TEXT NOT NULL,
  consecutive_fail INTEGER NOT NULL DEFAULT 0,
  window_ok     INTEGER NOT NULL DEFAULT 0,
  window_fail   INTEGER NOT NULL DEFAULT 0,
  circuit_open_until TEXT,
  updated_at    TEXT NOT NULL,
  PRIMARY KEY (provider, capability)
);

CREATE TABLE IF NOT EXISTS agent_events (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id     TEXT,
  scene_id    TEXT,
  run_id      TEXT,
  event_type  TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_events_task ON agent_events(task_id, id);
"""


def migrate(db: Database) -> None:
    """初始化当前唯一版本的 schema（项目尚未上线，无历史版本包袱）。

    - 空库 / 同版本库：幂等执行 CREATE TABLE IF NOT EXISTS
    - 旧版本或不匹配的开发库：报错提示删除 tasks.db 重新初始化（不自动删数据）
    """
    db.executescript(SCHEMA_SQL)
    existing = db.query_one("SELECT version FROM schema_version ORDER BY version DESC LIMIT 1")
    if existing is not None and int(existing["version"]) != SCHEMA_VERSION:
        raise RuntimeError(
            f"tasks.db schema 版本为 v{existing['version']}，当前代码需要 v{SCHEMA_VERSION}。"
            "开发阶段未做历史版本兼容：请删除 tasks.db（及 -wal / -shm）后重新初始化。"
        )
    cols = {r["name"] for r in db.query("PRAGMA table_info(assets)")}
    if not {"provider", "model", "engine"} <= cols:
        raise RuntimeError(
            "tasks.db 的 assets 表结构与当前代码不一致（缺少 provider / model / engine 列）。"
            "开发阶段未做历史版本兼容：请删除 tasks.db 后重新初始化。"
        )
    if existing is None:
        db.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
            (SCHEMA_VERSION, now_iso()),
        )
