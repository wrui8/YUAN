from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Issue(BaseModel):
    model_config = ConfigDict(extra="ignore")

    severity: Literal["low", "medium", "high"] = "low"
    scene_id: str | None = None
    message: str = ""
    suggestion: str = ""


class ReviewReport(BaseModel):
    model_config = ConfigDict(extra="ignore")

    verdict: Literal["pass", "revise", "reject"] = "pass"
    issues: list[Issue] = Field(default_factory=list)


class FactDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    subject: str
    predicate: str
    value: str


class ChapterDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    text: str = ""
    summary: str = ""
    new_facts: list[FactDraft] = Field(default_factory=list)


class PlanOutput(BaseModel):
    """Director / Compose 类 Agent 的通用结构化输出。"""

    model_config = ConfigDict(extra="ignore")

    summary: str = ""
    items: list[dict[str, Any]] = Field(default_factory=list)
