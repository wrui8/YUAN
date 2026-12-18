from __future__ import annotations

from pathlib import Path
from typing import Any

from ..db.repo import Repo
from ..util import canonical_json, sha256_hex


class CacheStore:
    """内容哈希缓存：cache_entries 表 + cache/<kind>/<key>.<ext> 文件。"""

    def __init__(self, cache_dir: Path | str, repo: Repo | None = None):
        self.cache_dir = Path(cache_dir)
        self.repo = repo

    @staticmethod
    def make_key(kind: str, payload: Any) -> str:
        return sha256_hex(kind + "|" + canonical_json(payload))

    def path_for(self, kind: str, key: str, suffix: str = "") -> Path:
        return self.cache_dir / kind / f"{key}{suffix}"

    def get(self, key: str) -> Path | None:
        if self.repo is None:
            return None
        row = self.repo.get_cache(key)
        if not row:
            return None
        p = Path(row["file_path"])
        return p if p.exists() else None

    def get_meta(self, key: str) -> dict[str, Any]:
        """读取缓存条目的 meta（如 provider/model/engine，用于缓存命中时仍能记录来源）。"""
        if self.repo is None:
            return {}
        row = self.repo.get_cache(key)
        if not row or not row.get("meta_json"):
            return {}
        try:
            import json

            return json.loads(row["meta_json"])
        except Exception:
            return {}

    def put(self, key: str, kind: str, path: Path, meta: dict[str, Any] | None = None) -> None:
        if self.repo is not None:
            self.repo.put_cache(key, kind, str(Path(path).resolve()), meta)
