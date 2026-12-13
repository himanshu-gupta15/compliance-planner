"""Request and response types (mirrors the service's POST /v1/plan contract)."""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow")  # tolerate fields added by newer servers


class PlanRequest(_Model):
    scenario: str = Field(min_length=10)
    max_cost_usd: Optional[float] = Field(default=None, gt=0)


class Citation(_Model):
    document: str
    page: int
    quote: str


class PlanStep(_Model):
    step: str
    why: str
    citations: List[Citation]


class NotAllowed(_Model):
    what: str
    alternative: str
    citations: List[Citation]


class OpenQuestion(_Model):
    question: str
    why_unclear: str


class DocumentUsed(_Model):
    document: str
    issuer: Optional[str] = None
    date: Optional[str] = None
    status: str = "in_force"
    note: Optional[str] = None


class StepModel(_Model):
    step: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


class Usage(_Model):
    cost_usd: float
    input_tokens: int
    output_tokens: int
    latency_ms: int
    models: List[StepModel]
    cached: bool = False


class PlanResponse(_Model):
    plan: List[PlanStep]
    not_allowed: List[NotAllowed]
    open_questions: List[OpenQuestion]
    documents_relied_on: List[DocumentUsed] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    usage: Usage
