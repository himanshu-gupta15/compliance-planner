"""Public request/response objects of POST /v1/plan."""
from __future__ import annotations

from pydantic import BaseModel, Field


class PlanRequest(BaseModel):
    scenario: str = Field(min_length=10, max_length=6000)
    max_cost_usd: float | None = Field(default=None, gt=0)


class Citation(BaseModel):
    document: str
    page: int
    quote: str


class PlanStep(BaseModel):
    step: str
    why: str
    citations: list[Citation]


class NotAllowed(BaseModel):
    what: str
    alternative: str
    citations: list[Citation]


class OpenQuestion(BaseModel):
    question: str
    why_unclear: str


class DocumentUsed(BaseModel):
    document: str
    issuer: str | None = None
    date: str | None = None
    status: str = "in_force"
    note: str | None = None


class StepModel(BaseModel):
    step: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


class Usage(BaseModel):
    cost_usd: float
    input_tokens: int
    output_tokens: int
    latency_ms: int
    models: list[StepModel]
    cached: bool = False


class PlanResponse(BaseModel):
    plan: list[PlanStep]
    not_allowed: list[NotAllowed]
    open_questions: list[OpenQuestion]
    documents_relied_on: list[DocumentUsed] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    usage: Usage
    disclaimer: str = "Engineering exercise, not legal advice."
