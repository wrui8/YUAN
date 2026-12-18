from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..agents.runtime import AgentRuntime
from ..config import Settings, load_settings
from ..db import Database, Repo, migrate
from ..events import EventBus
from ..llm.client import DeepSeekClient, LLMClient
from ..media.ffmpeg import FFmpegRunner
from ..models.character import VoiceProfiles
from ..providers import ProviderChain, build_chains
from ..storage import CacheStore, ProjectPaths
from ..tools import ToolGateway, ToolRegistry, build_default_registry
from .budget import BudgetGuard, Pricer


@dataclass
class AppContext:
    root: Path
    settings: Settings
    db: Database
    repo: Repo
    paths: ProjectPaths
    runner: FFmpegRunner
    cache: CacheStore
    pricer: Pricer
    budget: BudgetGuard
    events: EventBus
    registry: ToolRegistry
    gateway: ToolGateway
    llm: LLMClient
    runtime: AgentRuntime
    chains: dict[str, ProviderChain]
    voice_profiles: VoiceProfiles

    def close(self) -> None:
        try:
            self.db.close()
        except Exception:
            pass


def build_context(
    root: Path | str,
    *,
    settings: Settings | None = None,
    llm: LLMClient | None = None,
    chains: dict[str, ProviderChain] | None = None,
    runner: FFmpegRunner | None = None,
) -> AppContext:
    root = Path(root)
    settings = settings or load_settings(root)
    paths = ProjectPaths(root, settings)
    paths.ensure_base_dirs()
    db = Database(paths.db_path)
    migrate(db)
    repo = Repo(db)
    runner = runner or FFmpegRunner()
    cache = CacheStore(paths.cache_dir, repo)
    pricer = Pricer(settings.pricing)
    events = EventBus(repo)
    budget = BudgetGuard(repo, pricer, settings=settings, events=events)
    registry = build_default_registry()
    gateway = ToolGateway(
        registry, repo, settings=settings, paths=paths, budget=budget, cache_dir=paths.cache_dir
    )
    if llm is None:
        llm = DeepSeekClient(settings.providers.text, pricer=pricer, repo=repo, budget=budget)
    runtime = AgentRuntime(llm, repo, gateway, settings)
    if chains is None:
        chains = build_chains(settings, repo, runner)
    voice_profiles = VoiceProfiles.load(paths.voice_profiles_path)
    return AppContext(
        root=root,
        settings=settings,
        db=db,
        repo=repo,
        paths=paths,
        runner=runner,
        cache=cache,
        pricer=pricer,
        budget=budget,
        events=events,
        registry=registry,
        gateway=gateway,
        llm=llm,
        runtime=runtime,
        chains=chains,
        voice_profiles=voice_profiles,
    )
