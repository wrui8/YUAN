from __future__ import annotations

from pathlib import Path

from ..config import Settings


class ProjectPaths:
    """项目目录约定（与设计文档 7.1 存储布局一致），所有入库路径都相对项目根目录。"""

    def __init__(self, root: Path | str, settings: Settings):
        self.root = Path(root)
        self.settings = settings
        self.db_path = self.root / settings.paths.db
        self.logs_dir = self.root / settings.paths.logs
        self.cache_dir = self.root / settings.paths.cache
        self.characters_dir = self.root / "characters"
        self.episodes_dir = self.root / "episodes"
        self.backups_dir = self.root / "backups"
        self.config_path = self.root / "config.json"
        self.voice_profiles_path = self.root / settings.providers.tts.voices_file

    def rel(self, path: Path) -> str:
        """转为相对项目根目录的 POSIX 路径字符串入库。"""
        return Path(path).resolve().relative_to(self.root.resolve()).as_posix()

    def abs(self, rel_path: str | Path) -> Path:
        p = Path(rel_path)
        return p if p.is_absolute() else self.root / p

    # --- characters
    def character_dir(self, name: str) -> Path:
        return self.characters_dir / name

    def char_card_path(self, name: str) -> Path:
        return self.character_dir(name) / "char_card.json"

    def character_base_dir(self, name: str) -> Path:
        return self.character_dir(name) / "base"

    def character_costume_dir(self, name: str) -> Path:
        return self.character_dir(name) / "costume"

    def list_character_cards(self) -> list[Path]:
        if not self.characters_dir.exists():
            return []
        return sorted(self.characters_dir.glob("*/char_card.json"))

    # --- episodes
    def episode_dir(self, episode_id: str) -> Path:
        return self.episodes_dir / episode_id

    def episode_images_dir(self, episode_id: str) -> Path:
        return self.episode_dir(episode_id) / "images"

    def episode_videos_dir(self, episode_id: str) -> Path:
        return self.episode_dir(episode_id) / "videos"

    def episode_audio_dir(self, episode_id: str) -> Path:
        return self.episode_dir(episode_id) / "audio"

    def episode_subs_dir(self, episode_id: str) -> Path:
        return self.episode_dir(episode_id) / "subs"

    def episode_output_dir(self, episode_id: str) -> Path:
        return self.episode_dir(episode_id) / "output"

    def script_json_path(self, episode_id: str) -> Path:
        return self.episode_dir(episode_id) / "script.json"

    def ensure_episode_dirs(self, episode_id: str) -> None:
        for d in (
            self.episode_images_dir(episode_id),
            self.episode_videos_dir(episode_id),
            self.episode_audio_dir(episode_id),
            self.episode_subs_dir(episode_id),
            self.episode_output_dir(episode_id),
        ):
            d.mkdir(parents=True, exist_ok=True)

    def ensure_base_dirs(self) -> None:
        for d in (self.logs_dir, self.cache_dir, self.characters_dir, self.episodes_dir, self.backups_dir):
            d.mkdir(parents=True, exist_ok=True)
