from __future__ import annotations

import json
from typing import Any, Sequence

from ..models.enums import STAGE_DONE_STATUS, STAGES
from ..models.scene import Scene, scene_hash
from ..util import canonical_json, now_iso, sha256_hex
from .database import Database

__all__ = ["Repo", "STAGES"]


class Repo:
    """SQLite 仓储层：所有读写都集中在这里（同步调用，本地毫秒级）。"""

    def __init__(self, db: Database):
        self.db = db

    # ------------------------------------------------------------------ tasks
    def create_task(
        self,
        task_id: str,
        project: str = "default",
        budget_limit: float | None = None,
        status: str = "CREATED",
    ) -> dict[str, Any]:
        now = now_iso()
        self.db.execute(
            "INSERT INTO tasks (id, project, status, budget_limit, cost_actual, created_at, updated_at) "
            "VALUES (?,?,?,?,0,?,?)",
            (task_id, project, status, budget_limit, now, now),
        )
        return self.get_task(task_id)  # type: ignore[return-value]

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        return self.db.query_one("SELECT * FROM tasks WHERE id = ?", (task_id,))

    def list_tasks(self) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM tasks ORDER BY created_at DESC")

    def update_task(self, task_id: str, **fields: Any) -> dict[str, Any] | None:
        if not fields:
            return self.get_task(task_id)
        fields["updated_at"] = now_iso()
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(f"UPDATE tasks SET {cols} WHERE id = ?", (*fields.values(), task_id))
        return self.get_task(task_id)

    def set_task_status(self, task_id: str, status: str, stage: str | None = None) -> dict[str, Any] | None:
        fields: dict[str, Any] = {"status": status}
        if stage is not None:
            fields["stage"] = stage
        return self.update_task(task_id, **fields)

    def approve_task(self, task_id: str) -> dict[str, Any] | None:
        return self.update_task(task_id, approved_at=now_iso())

    def unapprove_task(self, task_id: str) -> dict[str, Any] | None:
        return self.update_task(task_id, approved_at=None)

    def add_task_cost(self, task_id: str, amount: float) -> None:
        self.db.execute(
            "UPDATE tasks SET cost_actual = cost_actual + ?, updated_at = ? WHERE id = ?",
            (float(amount), now_iso(), task_id),
        )

    def project_cost(self, project: str) -> float:
        return float(
            self.db.scalar("SELECT COALESCE(SUM(cost_actual), 0) FROM tasks WHERE project = ?", (project,)) or 0.0
        )

    # ----------------------------------------------------------------- scenes
    def add_scenes(self, task_id: str, scenes: list[Scene]) -> None:
        now = now_iso()
        with self.db.transaction() as conn:
            for sc in scenes:
                conn.execute(
                    "INSERT OR REPLACE INTO scenes "
                    "(id, task_id, scene_index, status, shot_json, content_hash, updated_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (
                        sc.scene_id,
                        task_id,
                        sc.scene_index,
                        "PENDING",
                        sc.model_dump_json(),
                        scene_hash(sc),
                        now,
                    ),
                )
                for st in STAGES:
                    conn.execute(
                        "INSERT INTO scene_stage_state (scene_id, stage, status, retry_count, updated_at) "
                        "VALUES (?,?,?,0,?) ON CONFLICT(scene_id, stage) DO UPDATE SET "
                        "status = excluded.status, retry_count = 0, last_error = NULL, "
                        "updated_at = excluded.updated_at",
                        (sc.scene_id, st, "PENDING", now),
                    )

    def get_scene(self, scene_id: str) -> dict[str, Any] | None:
        return self.db.query_one("SELECT * FROM scenes WHERE id = ?", (scene_id,))

    def get_scene_model(self, scene_id: str) -> Scene:
        row = self.get_scene(scene_id)
        if row is None:
            raise KeyError(f"scene not found: {scene_id}")
        return Scene.model_validate_json(row["shot_json"])

    def list_scenes(self, task_id: str) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM scenes WHERE task_id = ? ORDER BY scene_index", (task_id,)
        )

    def get_scene_hash(self, scene_id: str) -> str | None:
        return self.db.scalar("SELECT content_hash FROM scenes WHERE id = ?", (scene_id,))

    def set_scene_status(self, scene_id: str, status: str) -> None:
        self.db.execute(
            "UPDATE scenes SET status = ?, updated_at = ? WHERE id = ?", (status, now_iso(), scene_id)
        )

    def set_scene_duration(self, scene_id: str, duration_sec: float) -> None:
        self.db.execute(
            "UPDATE scenes SET final_duration_sec = ?, updated_at = ? WHERE id = ?",
            (float(duration_sec), now_iso(), scene_id),
        )

    def apply_scene_edit(self, scene_id: str, new_scene: Scene) -> bool:
        """分镜内容变化 -> 级联失效：清产物、阶段回 PENDING、撤销任务审核。返回是否发生变化。"""
        row = self.get_scene(scene_id)
        if row is None:
            raise KeyError(f"scene not found: {scene_id}")
        new_hash = scene_hash(new_scene)
        if new_hash == row["content_hash"]:
            return False
        now = now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE scenes SET shot_json = ?, content_hash = ?, status = 'PENDING', "
                "final_duration_sec = NULL, updated_at = ? WHERE id = ?",
                (new_scene.model_dump_json(), new_hash, now, scene_id),
            )
            conn.execute("DELETE FROM assets WHERE scene_id = ?", (scene_id,))
            conn.execute(
                "UPDATE scene_stage_state SET status = 'PENDING', retry_count = 0, last_error = NULL, "
                "updated_at = ? WHERE scene_id = ?",
                (now, scene_id),
            )
            conn.execute(
                "UPDATE tasks SET approved_at = NULL, updated_at = ? WHERE id = ?",
                (now, row["task_id"]),
            )
        return True

    # ------------------------------------------------------------ stage state
    def list_stage_states(self, task_id: str, stage: str | None = None) -> list[dict[str, Any]]:
        sql = (
            "SELECT st.* FROM scene_stage_state st JOIN scenes s ON s.id = st.scene_id "
            "WHERE s.task_id = ?"
        )
        params: list[Any] = [task_id]
        if stage is not None:
            sql += " AND st.stage = ?"
            params.append(stage)
        sql += " ORDER BY s.scene_index, st.stage"
        return self.db.query(sql, params)

    def get_stage_state(self, scene_id: str, stage: str) -> dict[str, Any] | None:
        return self.db.query_one(
            "SELECT * FROM scene_stage_state WHERE scene_id = ? AND stage = ?", (scene_id, stage)
        )

    def pending_scene_ids(self, task_id: str, stage: str) -> list[str]:
        rows = self.db.query(
            "SELECT s.id FROM scenes s JOIN scene_stage_state st ON st.scene_id = s.id "
            "WHERE s.task_id = ? AND st.stage = ? AND st.status IN ('PENDING', 'RETRYING') "
            "ORDER BY s.scene_index",
            (task_id, stage),
        )
        return [r["id"] for r in rows]

    def claim_scene_stage(self, scene_id: str, stage: str) -> bool:
        """原子领取：PENDING/RETRYING -> RUNNING，仅一个 worker 能领到。"""
        now = now_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                "UPDATE scene_stage_state SET status = 'RUNNING', updated_at = ? "
                "WHERE scene_id = ? AND stage = ? AND status IN ('PENDING', 'RETRYING')",
                (now, scene_id, stage),
            )
            if cur.rowcount != 1:
                return False
            running = "COMPOSITING" if stage == "COMPOSE" else f"{stage}_RUNNING"
            conn.execute(
                "UPDATE scenes SET status = ?, updated_at = ? WHERE id = ?",
                (running, now, scene_id),
            )
        return True

    def mark_stage_done(self, scene_id: str, stage: str) -> None:
        now = now_iso()
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE scene_stage_state SET status = 'DONE', last_error = NULL, updated_at = ? "
                "WHERE scene_id = ? AND stage = ?",
                (now, scene_id, stage),
            )
            conn.execute(
                "UPDATE scenes SET status = ?, updated_at = ? WHERE id = ?",
                (STAGE_DONE_STATUS[stage], now, scene_id),
            )

    def record_stage_failure(self, scene_id: str, stage: str, error: str, max_retry: int) -> str:
        """retry_count+1；未超过 max_retry -> RETRYING，否则 FAILED_MANUAL。返回新状态。"""
        now = now_iso()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT retry_count FROM scene_stage_state WHERE scene_id = ? AND stage = ?",
                (scene_id, stage),
            ).fetchone()
            retry_count = (row["retry_count"] if row else 0) + 1
            new_status = "FAILED_MANUAL" if retry_count >= max_retry else "RETRYING"
            conn.execute(
                "UPDATE scene_stage_state SET status = ?, retry_count = ?, last_error = ?, updated_at = ? "
                "WHERE scene_id = ? AND stage = ?",
                (new_status, retry_count, error[:2000], now, scene_id, stage),
            )
            conn.execute(
                "UPDATE scenes SET status = ?, updated_at = ? WHERE id = ?",
                ("FAILED_MANUAL" if new_status == "FAILED_MANUAL" else "RETRYING", now, scene_id),
            )
        return new_status

    def reset_running_states(self) -> int:
        """进程启动恢复：所有 RUNNING 重置为 RETRYING。"""
        now = now_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                "UPDATE scene_stage_state SET status = 'RETRYING', updated_at = ? WHERE status = 'RUNNING'",
                (now,),
            )
            conn.execute(
                "UPDATE agent_runs SET status = 'FAILED', ended_at = ? WHERE status = 'RUNNING'",
                (now,),
            )
            return cur.rowcount

    def stage_has_unfinished(self, task_id: str, stage: str) -> bool:
        n = self.db.scalar(
            "SELECT COUNT(*) FROM scene_stage_state st JOIN scenes s ON s.id = st.scene_id "
            "WHERE s.task_id = ? AND st.stage = ? AND st.status != 'DONE'",
            (task_id, stage),
        )
        return bool(n)

    def stage_failures(self, task_id: str, stage: str | None = None) -> list[dict[str, Any]]:
        sql = (
            "SELECT st.* FROM scene_stage_state st JOIN scenes s ON s.id = st.scene_id "
            "WHERE s.task_id = ? AND st.status = 'FAILED_MANUAL'"
        )
        params: list[Any] = [task_id]
        if stage:
            sql += " AND st.stage = ?"
            params.append(stage)
        return self.db.query(sql, params)

    # ------------------------------------------------------------------ assets
    def upsert_asset(
        self,
        scene_id: str,
        kind: str,
        file_path: str,
        variant: str = "main",
        duration_sec: float | None = None,
        status: str = "DONE",
        meta: dict[str, Any] | None = None,
        provider: str | None = None,
        model: str | None = None,
        engine: str | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO assets (scene_id, kind, variant, file_path, duration_sec, status, meta_json, "
            "provider, model, engine, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(scene_id, kind, variant) DO UPDATE SET "
            "file_path = excluded.file_path, duration_sec = excluded.duration_sec, status = excluded.status, "
            "meta_json = excluded.meta_json, provider = excluded.provider, model = excluded.model, "
            "engine = excluded.engine, updated_at = excluded.updated_at",
            (
                scene_id,
                kind,
                variant,
                file_path,
                duration_sec,
                status,
                json.dumps(meta or {}, ensure_ascii=False),
                provider,
                model,
                engine,
                now_iso(),
            ),
        )

    def get_asset(self, scene_id: str, kind: str, variant: str = "main") -> dict[str, Any] | None:
        return self.db.query_one(
            "SELECT * FROM assets WHERE scene_id = ? AND kind = ? AND variant = ?",
            (scene_id, kind, variant),
        )

    def list_assets(self, scene_id: str) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM assets WHERE scene_id = ? ORDER BY kind, variant", (scene_id,))

    def list_task_assets(self, task_id: str) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT a.* FROM assets a JOIN scenes s ON s.id = a.scene_id "
            "WHERE s.task_id = ? ORDER BY s.scene_index, a.kind, a.variant",
            (task_id,),
        )

    def delete_assets(self, scene_id: str) -> None:
        self.db.execute("DELETE FROM assets WHERE scene_id = ?", (scene_id,))

    # --------------------------------------------------------------- api calls
    def record_api_call(
        self,
        task_id: str | None,
        scene_id: str | None,
        stage: str,
        provider: str,
        model: str | None = None,
        units: float | None = None,
        unit_cost: float | None = None,
        cost_est: float = 0.0,
        tokens_in: int | None = None,
        tokens_out: int | None = None,
        cache_hit_tokens: int | None = None,
        ok: int = 1,
        error: str | None = None,
        add_to_task: bool = True,
    ) -> int:
        now = now_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO api_calls (task_id, scene_id, stage, provider, model, units, unit_cost, "
                "cost_est, tokens_in, tokens_out, cache_hit_tokens, ok, error, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    task_id,
                    scene_id,
                    stage,
                    provider,
                    model,
                    units,
                    unit_cost,
                    float(cost_est),
                    tokens_in,
                    tokens_out,
                    cache_hit_tokens,
                    ok,
                    error,
                    now,
                ),
            )
            if add_to_task and task_id:
                conn.execute(
                    "UPDATE tasks SET cost_actual = cost_actual + ?, updated_at = ? WHERE id = ?",
                    (float(cost_est), now, task_id),
                )
            return int(cur.lastrowid)

    def cost_summary(self, group_by: str = "stage", since: str | None = None) -> list[dict[str, Any]]:
        allowed = {"stage", "provider", "model", "task_id"}
        col = "task_id" if group_by not in allowed else group_by
        sql = f"SELECT {col} AS key, COALESCE(SUM(cost_est), 0) AS cost, COUNT(*) AS calls FROM api_calls"
        params: list[Any] = []
        if since:
            sql += " WHERE created_at >= ?"
            params.append(since)
        sql += f" GROUP BY {col} ORDER BY cost DESC"
        return self.db.query(sql, params)

    # ------------------------------------------------------------------- cache
    def get_cache(self, cache_key: str) -> dict[str, Any] | None:
        return self.db.query_one("SELECT * FROM cache_entries WHERE cache_key = ?", (cache_key,))

    def put_cache(self, cache_key: str, kind: str, file_path: str, meta: dict[str, Any] | None = None) -> None:
        self.db.execute(
            "INSERT INTO cache_entries (cache_key, kind, file_path, meta_json, created_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(cache_key) DO UPDATE SET file_path = excluded.file_path, "
            "meta_json = excluded.meta_json, created_at = excluded.created_at",
            (cache_key, kind, file_path, json.dumps(meta or {}, ensure_ascii=False), now_iso()),
        )

    # ------------------------------------------------------------------ events
    def add_event(
        self,
        event_type: str,
        payload: dict[str, Any] | None = None,
        task_id: str | None = None,
        scene_id: str | None = None,
        run_id: str | None = None,
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO agent_events (task_id, scene_id, run_id, event_type, payload_json, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (task_id, scene_id, run_id, event_type, json.dumps(payload or {}, ensure_ascii=False), now_iso()),
        )
        return int(cur.lastrowid)

    def list_events_after(self, last_id: int = 0, task_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        sql = "SELECT * FROM agent_events WHERE id > ?"
        params: list[Any] = [last_id]
        if task_id:
            sql += " AND task_id = ?"
            params.append(task_id)
        sql += " ORDER BY id ASC LIMIT ?"
        params.append(limit)
        return self.db.query(sql, params)

    # --------------------------------------------------------------- agent runs
    def create_run(
        self,
        run_id: str,
        task_id: str,
        stage: str,
        agent: str,
        model: str,
        scene_id: str | None = None,
        prompt_version: str | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO agent_runs (id, task_id, scene_id, stage, agent, status, prompt_version, model, started_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (run_id, task_id, scene_id, stage, agent, "RUNNING", prompt_version, model, now_iso()),
        )

    def finish_run(
        self,
        run_id: str,
        status: str,
        step_count: int = 0,
        tokens_in: int = 0,
        tokens_out: int = 0,
        cost_est: float = 0.0,
        error: str | None = None,
    ) -> None:
        self.db.execute(
            "UPDATE agent_runs SET status = ?, step_count = ?, tokens_in = ?, tokens_out = ?, "
            "cost_est = ?, error = ?, ended_at = ? WHERE id = ?",
            (status, step_count, tokens_in, tokens_out, float(cost_est), error, now_iso(), run_id),
        )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        return self.db.query_one("SELECT * FROM agent_runs WHERE id = ?", (run_id,))

    def list_runs(self, task_id: str | None = None) -> list[dict[str, Any]]:
        if task_id:
            return self.db.query(
                "SELECT * FROM agent_runs WHERE task_id = ? ORDER BY started_at DESC", (task_id,)
            )
        return self.db.query("SELECT * FROM agent_runs ORDER BY started_at DESC")

    def add_step(
        self,
        run_id: str,
        step_no: int,
        kind: str,
        content: str | None = None,
        tool_name: str | None = None,
        tokens: int = 0,
    ) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO agent_steps (run_id, step_no, kind, content, tool_name, tokens, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (run_id, step_no, kind, (content or "")[:4000], tool_name, tokens, now_iso()),
        )

    def list_steps(self, run_id: str) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM agent_steps WHERE run_id = ? ORDER BY step_no", (run_id,))

    def save_checkpoint(self, run_id: str, step_no: int, state: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO checkpoints (run_id, step_no, state_json, created_at) VALUES (?,?,?,?)",
            (run_id, step_no, json.dumps(state, ensure_ascii=False), now_iso()),
        )

    def load_checkpoint(self, run_id: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT state_json FROM checkpoints WHERE run_id = ? ORDER BY step_no DESC LIMIT 1", (run_id,)
        )
        return json.loads(row["state_json"]) if row else None

    def log_tool_call(
        self,
        agent: str,
        tool: str,
        args_hash: str,
        status: str,
        run_id: str | None = None,
        task_id: str | None = None,
        scene_id: str | None = None,
        idempotency_key: str | None = None,
        cost_est: float = 0.0,
        duration_ms: int | None = None,
        error: str | None = None,
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO tool_calls (run_id, task_id, scene_id, agent, tool, args_hash, idempotency_key, "
            "status, cost_est, duration_ms, error, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                task_id,
                scene_id,
                agent,
                tool,
                args_hash,
                idempotency_key,
                status,
                float(cost_est),
                duration_ms,
                error,
                now_iso(),
            ),
        )
        return int(cur.lastrowid)

    # ---------------------------------------------------------------- proposals
    def create_proposal(
        self,
        run_id: str | None,
        task_id: str,
        kind: str,
        payload: dict[str, Any],
        scene_id: str | None = None,
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO proposals (run_id, task_id, scene_id, kind, payload_json, status, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (run_id, task_id, scene_id, kind, json.dumps(payload, ensure_ascii=False), "PENDING", now_iso()),
        )
        return int(cur.lastrowid)

    def set_proposal_status(self, proposal_id: int, status: str) -> None:
        self.db.execute(
            "UPDATE proposals SET status = ?, applied_at = ? WHERE id = ?",
            (status, now_iso() if status == "APPLIED" else None, proposal_id),
        )

    def list_proposals(self, task_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM proposals WHERE 1=1"
        params: list[Any] = []
        if task_id:
            sql += " AND task_id = ?"
            params.append(task_id)
        if status:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY id DESC"
        return self.db.query(sql, params)

    # ---------------------------------------------------------------- approvals
    def create_approval(
        self,
        approval_id: str,
        task_id: str,
        gate: str,
        scene_id: str | None = None,
        run_id: str | None = None,
        reason: str = "",
        options: list[Any] | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO approvals (id, task_id, scene_id, gate, run_id, reason, options_json, status, requested_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                approval_id,
                task_id,
                scene_id,
                gate,
                run_id,
                reason,
                json.dumps(options or [], ensure_ascii=False),
                "PENDING",
                now_iso(),
            ),
        )

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        return self.db.query_one("SELECT * FROM approvals WHERE id = ?", (approval_id,))

    def decide_approval(
        self, approval_id: str, decision: str, note: str = "", decided_by: str = "user"
    ) -> None:
        self.db.execute(
            "UPDATE approvals SET status = ?, decided_at = ?, decided_by = ?, note = ? WHERE id = ?",
            (decision, now_iso(), decided_by, note, approval_id),
        )

    def list_approvals(self, status: str | None = None, task_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM approvals WHERE 1=1"
        params: list[Any] = []
        if status:
            sql += " AND status = ?"
            params.append(status)
        if task_id:
            sql += " AND task_id = ?"
            params.append(task_id)
        sql += " ORDER BY requested_at DESC"
        return self.db.query(sql, params)

    # -------------------------------------------------------------------- canon
    def add_canon_fact(
        self,
        project: str,
        subject: str,
        predicate: str,
        value: str,
        source_scene: str | None = None,
    ) -> dict[str, Any]:
        conflict = self.db.query_one(
            "SELECT id FROM canon_facts WHERE project = ? AND subject = ? AND predicate = ? "
            "AND value != ? AND status = 'CONFIRMED' LIMIT 1",
            (project, subject, predicate, value),
        )
        status = "CONFLICT" if conflict else "CONFIRMED"
        now = now_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO canon_facts (project, subject, predicate, value, source_scene, status, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (project, subject, predicate, value, source_scene, status, now),
            )
            fact_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO canon_facts_fts (subject, predicate, value, fact_id) VALUES (?,?,?,?)",
                (subject, predicate, value, str(fact_id)),
            )
        return {"id": fact_id, "conflict": bool(conflict), "status": status}

    def search_canon(self, project: str, query: str, limit: int = 10) -> list[dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            return []
        if len(q) >= 3:
            try:
                match = '"' + q.replace('"', '""') + '"'
                return self.db.query(
                    "SELECT c.id, c.subject, c.predicate, c.value, c.source_scene, c.status "
                    "FROM canon_facts_fts f JOIN canon_facts c ON c.id = CAST(f.fact_id AS INTEGER) "
                    "WHERE canon_facts_fts MATCH ? AND c.project = ? LIMIT ?",
                    (match, project, limit),
                )
            except Exception:
                pass
        like = f"%{q}%"
        return self.db.query(
            "SELECT id, subject, predicate, value, source_scene, status FROM canon_facts "
            "WHERE project = ? AND (subject LIKE ? OR predicate LIKE ? OR value LIKE ?) "
            "ORDER BY id DESC LIMIT ?",
            (project, like, like, like, limit),
        )

    def list_canon_facts(
        self,
        project: str,
        *,
        predicate: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        sql = "SELECT id, subject, predicate, value, source_scene, status FROM canon_facts WHERE project = ?"
        params: list[Any] = [project]
        if predicate:
            sql += " AND predicate = ?"
            params.append(predicate)
        if status:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        return self.db.query(sql, params)

    def open_foreshadow(self, project: str, limit: int = 8) -> list[dict[str, Any]]:
        """未回收伏笔（predicate='伏笔' 且 status != 'RESOLVED'）。"""
        return self.db.query(
            "SELECT id, subject, predicate, value, source_scene, status FROM canon_facts "
            "WHERE project = ? AND predicate = '伏笔' AND status != 'RESOLVED' ORDER BY id DESC LIMIT ?",
            (project, limit),
        )

    def resolve_foreshadow(self, project: str, keyword: str) -> int:
        """把匹配关键词的未回收伏笔标记为 RESOLVED。"""
        kw = (keyword or "").strip()
        if not kw:
            return 0
        cur = self.db.execute(
            "UPDATE canon_facts SET status = 'RESOLVED' WHERE project = ? AND predicate = '伏笔' "
            "AND status != 'RESOLVED' AND (value LIKE ? OR subject LIKE ?)",
            (project, f"%{kw}%", f"%{kw}%"),
        )
        return cur.rowcount or 0

    # ---------------------------------------------------------------- summaries
    def upsert_episode_summary(self, episode_id: str, summary: str) -> None:
        self.db.execute(
            "INSERT INTO episode_summaries (episode_id, summary, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(episode_id) DO UPDATE SET summary = excluded.summary, updated_at = excluded.updated_at",
            (episode_id, summary, now_iso()),
        )

    def get_episode_summary(self, episode_id: str) -> str | None:
        return self.db.scalar("SELECT summary FROM episode_summaries WHERE episode_id = ?", (episode_id,))

    def upsert_scene_summary(self, scene_id: str, summary: str) -> None:
        self.db.execute(
            "INSERT INTO scene_summaries (scene_id, summary, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(scene_id) DO UPDATE SET summary = excluded.summary, updated_at = excluded.updated_at",
            (scene_id, summary, now_iso()),
        )

    # ----------------------------------------------------------- prompt versions
    def ensure_prompt_version(self, name: str, content: str) -> int:
        h = sha256_hex(content)
        existing = self.db.query_one(
            "SELECT version FROM prompt_versions WHERE name = ? AND content_hash = ?", (name, h)
        )
        if existing:
            return int(existing["version"])
        cur_max = self.db.scalar("SELECT COALESCE(MAX(version), 0) FROM prompt_versions WHERE name = ?", (name,))
        version = int(cur_max) + 1
        with self.db.transaction() as conn:
            conn.execute("UPDATE prompt_versions SET active = 0 WHERE name = ?", (name,))
            conn.execute(
                "INSERT INTO prompt_versions (name, version, content, content_hash, active, created_at) "
                "VALUES (?,?,?,?,1,?)",
                (name, version, content, h, now_iso()),
            )
        return version

    def get_active_prompt(self, name: str) -> dict[str, Any] | None:
        return self.db.query_one(
            "SELECT * FROM prompt_versions WHERE name = ? AND active = 1 ORDER BY version DESC LIMIT 1",
            (name,),
        )

    # -------------------------------------------------------------- heartbeats
    def upsert_heartbeat(self, worker_id: str, pid: int | None = None) -> None:
        self.db.execute(
            "INSERT INTO worker_heartbeats (worker_id, pid, last_heartbeat) VALUES (?,?,?) "
            "ON CONFLICT(worker_id) DO UPDATE SET pid = excluded.pid, last_heartbeat = excluded.last_heartbeat",
            (worker_id, pid, now_iso()),
        )

    def delete_heartbeat(self, worker_id: str) -> None:
        self.db.execute("DELETE FROM worker_heartbeats WHERE worker_id = ?", (worker_id,))

    def list_heartbeats(self) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM worker_heartbeats ORDER BY worker_id")

    # ---------------------------------------------------------- provider health
    def get_provider_health(self, provider: str, capability: str) -> dict[str, Any] | None:
        return self.db.query_one(
            "SELECT * FROM provider_health WHERE provider = ? AND capability = ?", (provider, capability)
        )

    def save_provider_health(
        self,
        provider: str,
        capability: str,
        consecutive_fail: int,
        window_ok: int,
        window_fail: int,
        circuit_open_until: str | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO provider_health (provider, capability, consecutive_fail, window_ok, window_fail, "
            "circuit_open_until, updated_at) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(provider, capability) DO UPDATE SET consecutive_fail = excluded.consecutive_fail, "
            "window_ok = excluded.window_ok, window_fail = excluded.window_fail, "
            "circuit_open_until = excluded.circuit_open_until, updated_at = excluded.updated_at",
            (provider, capability, consecutive_fail, window_ok, window_fail, circuit_open_until, now_iso()),
        )

    # ---------------------------------------------------------------- chapters
    def next_chapter_id(self) -> str:
        used = {r["id"] for r in self.db.query("SELECT id FROM chapters")}
        i = 1
        while f"ch{i:02d}" in used:
            i += 1
        return f"ch{i:02d}"

    def create_chapter(
        self,
        chapter_id: str,
        project: str,
        chapter_no: int | None = None,
        title: str = "",
        summary: str = "",
        text: str = "",
        status: str = "DRAFT",
    ) -> dict[str, Any]:
        if chapter_no is None:
            cur = self.db.scalar(
                "SELECT COALESCE(MAX(chapter_no), 0) FROM chapters WHERE project = ?", (project,)
            )
            chapter_no = int(cur or 0) + 1
        now = now_iso()
        self.db.execute(
            "INSERT INTO chapters (id, project, chapter_no, title, summary, text, status, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (chapter_id, project, chapter_no, title or f"第{chapter_no}章", summary, text, status, now, now),
        )
        return self.get_chapter(chapter_id)  # type: ignore[return-value]

    def get_chapter(self, chapter_id: str) -> dict[str, Any] | None:
        return self.db.query_one("SELECT * FROM chapters WHERE id = ?", (chapter_id,))

    def list_chapters(self, project: str | None = None) -> list[dict[str, Any]]:
        if project:
            return self.db.query("SELECT * FROM chapters WHERE project = ? ORDER BY chapter_no", (project,))
        return self.db.query("SELECT * FROM chapters ORDER BY project, chapter_no")

    def update_chapter(self, chapter_id: str, **fields: Any) -> dict[str, Any] | None:
        if not fields:
            return self.get_chapter(chapter_id)
        fields["updated_at"] = now_iso()
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(f"UPDATE chapters SET {cols} WHERE id = ?", (*fields.values(), chapter_id))
        return self.get_chapter(chapter_id)

    def delete_chapter(self, chapter_id: str) -> bool:
        """删除章节（episode_chapters 关联随外键级联删除；已生成的分镜/集保留）。"""
        cur = self.db.execute("DELETE FROM chapters WHERE id = ?", (chapter_id,))
        return cur.rowcount == 1

    def link_episode_chapter(
        self,
        episode_id: str,
        chapter_id: str,
        part_no: int = 1,
        range_start: int | None = None,
        range_end: int | None = None,
        seq: int | None = None,
    ) -> None:
        if seq is None:
            cur = self.db.scalar(
                "SELECT COALESCE(MAX(seq), 0) FROM episode_chapters WHERE episode_id = ?", (episode_id,)
            )
            seq = int(cur or 0) + 1
        self.db.execute(
            "INSERT INTO episode_chapters (episode_id, chapter_id, part_no, range_start, range_end, seq) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(episode_id, chapter_id, part_no) DO UPDATE SET "
            "range_start = excluded.range_start, range_end = excluded.range_end, seq = excluded.seq",
            (episode_id, chapter_id, part_no, range_start, range_end, seq),
        )

    def list_episode_chapters(self, episode_id: str) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT ec.episode_id, ec.chapter_id, ec.part_no, ec.range_start, ec.range_end, ec.seq, "
            "c.chapter_no, c.title, c.summary, c.status, c.text "
            "FROM episode_chapters ec JOIN chapters c ON c.id = ec.chapter_id "
            "WHERE ec.episode_id = ? ORDER BY ec.seq",
            (episode_id,),
        )

    def list_chapter_episodes(self, chapter_id: str) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT ec.episode_id, ec.part_no, t.status, t.approved_at FROM episode_chapters ec "
            "LEFT JOIN tasks t ON t.id = ec.episode_id WHERE ec.chapter_id = ? ORDER BY ec.episode_id",
            (chapter_id,),
        )

    def episode_source_text(self, episode_id: str, joiner: str = "\n\n") -> str:
        parts: list[str] = []
        for row in self.list_episode_chapters(episode_id):
            text = row.get("text") or ""
            rs, re_ = row.get("range_start"), row.get("range_end")
            if rs is not None or re_ is not None:
                text = text[rs:re_]
            if text.strip():
                parts.append(text)
        return joiner.join(parts)
