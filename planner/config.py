"""Configuration: models (config/models.yaml), pipeline (config/pipeline.yaml),
the per-step model selection written by `optimize` (config/selected.yaml) and
runtime settings from environment variables.

Adding or swapping a model is a change to models.yaml only.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

_SRC = Path(__file__).resolve().parent.parent
# Relative paths are resolved against PLANNER_ROOT, else the source checkout, else the cwd.
ROOT = Path(os.environ.get("PLANNER_ROOT") or (_SRC if (_SRC / "config").is_dir() else Path.cwd()))

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def expand_env(value):
    """Expand ${VAR} and ${VAR:-default} inside config strings (e.g. base_url)."""
    if isinstance(value, str):
        return _ENV_REF.sub(lambda m: os.environ.get(m.group(1)) or (m.group(2) or ""), value)
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    return value


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as e:  # fail loudly on a typo rather than silently ignoring a cap
        raise ValueError(f"environment variable {name}={raw!r} is not a number") from e


def _env_path(name: str, default: str) -> Path:
    p = Path(os.environ.get(name, default))
    return p if p.is_absolute() else ROOT / p


# --------------------------------------------------------------------------- models


class Price(BaseModel):
    input: float = Field(ge=0, description="USD per million input tokens")
    output: float = Field(ge=0, description="USD per million output tokens")


class Limits(BaseModel):
    requests_per_minute: int = Field(gt=0)
    tokens_per_minute: int = Field(gt=0)
    max_concurrency: int | None = Field(default=None, gt=0)


class ModelSpec(BaseModel):
    id: str
    api: Literal["openai", "anthropic"]
    base_url: str
    api_key_env: str | None = None
    model: str
    price_per_million_tokens: Price
    limits: Limits
    # optional knobs
    timeout_s: float = 60.0
    max_output_tokens: int = 4096
    json_mode: bool = False  # send response_format={"type":"json_object"} (OpenAI-compatible only)
    max_tokens_param: str = "max_tokens"  # some OpenAI models want "max_completion_tokens"
    send_temperature: bool = True  # some reasoning models reject temperature
    extra_headers: dict[str, str] = Field(default_factory=dict)
    extra_body: dict = Field(default_factory=dict)

    @field_validator("base_url")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.rstrip("/")

    @property
    def api_key(self) -> str | None:
        return os.environ.get(self.api_key_env) if self.api_key_env else None

    @property
    def available(self) -> bool:
        """Usable if it needs no key (e.g. a local server) or its key is set."""
        return self.api_key_env is None or bool(self.api_key)

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        p = self.price_per_million_tokens
        return (input_tokens * p.input + output_tokens * p.output) / 1_000_000


class ModelsConfig(BaseModel):
    models: list[ModelSpec]

    @model_validator(mode="after")
    def _unique(self):
        ids = [m.id for m in self.models]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate model ids: {sorted(dupes)}")
        return self

    def get(self, model_id: str) -> ModelSpec:
        for m in self.models:
            if m.id == model_id:
                return m
        raise KeyError(f"unknown model id {model_id!r}; configured: {[m.id for m in self.models]}")

    def available(self) -> list[ModelSpec]:
        return [m for m in self.models if m.available]


# --------------------------------------------------------------------------- pipeline


class StepConfig(BaseModel):
    max_tokens: int = 1500
    temperature: float = 0.0
    optional: bool = False  # optional steps may be switched off ("none") by optimize


class RetrievalConfig(BaseModel):
    top_k: int = 14
    per_query_k: int = 10
    max_evidence_chars: int = 18000
    supersession_expansion: bool = True
    standing_queries: list[str] = Field(default_factory=list)  # added to every request at low weight
    rrf_k: int = 60  # rank fusion: small = the best hit of each query counts most


class RouterConfig(BaseModel):
    max_retries: int = 2
    backoff_base_s: float = 0.5
    backoff_max_s: float = 8.0
    rate_limit_max_wait_s: float = 3.0
    circuit_failures: int = 5
    circuit_cooldown_s: float = 30.0
    request_deadline_s: float = 180.0


class PipelineConfig(BaseModel):
    steps: dict[str, StepConfig]
    retrieval: RetrievalConfig = RetrievalConfig()
    router: RouterConfig = RouterConfig()


# --------------------------------------------------------------------------- selection

NONE_MODEL = "none"  # an optional step that is switched off


class StepSelection(BaseModel):
    model: str
    fallbacks: list[str] = Field(default_factory=list)


class Selection(BaseModel):
    steps: dict[str, StepSelection]
    min_quality: float | None = None
    source: str | None = None


# --------------------------------------------------------------------------- settings


class Settings(BaseModel):
    models_path: Path
    pipeline_path: Path
    selected_path: Path
    docs_dir: Path
    index_dir: Path
    cache_dir: Path
    ledger_path: Path | None
    max_cost_per_request_usd: float
    total_budget_usd: float
    max_inflight: int
    response_cache_size: int

    @classmethod
    def from_env(cls) -> "Settings":
        ledger = os.environ.get("LEDGER_PATH", "data/ledger.json")
        return cls(
            models_path=_env_path("MODELS_CONFIG", "config/models.yaml"),
            pipeline_path=_env_path("PIPELINE_CONFIG", "config/pipeline.yaml"),
            selected_path=_env_path("SELECTED_CONFIG", "config/selected.yaml"),
            docs_dir=_env_path("DOCS_DIR", "data/raw"),
            index_dir=_env_path("INDEX_DIR", "data/index"),
            cache_dir=_env_path("CACHE_DIR", "data/cache"),
            ledger_path=_env_path("LEDGER_PATH", ledger) if ledger else None,
            max_cost_per_request_usd=_env_float("MAX_COST_PER_REQUEST_USD", 0.10),
            total_budget_usd=_env_float("TOTAL_BUDGET_USD", 20.0),
            max_inflight=int(_env_float("MAX_INFLIGHT", 64)),
            response_cache_size=int(_env_float("RESPONSE_CACHE_SIZE", 256)),
        )


def _load_yaml(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a mapping at top level")
    return expand_env(data)


def load_models(path: Path) -> ModelsConfig:
    return ModelsConfig.model_validate(_load_yaml(path))


def load_pipeline(path: Path) -> PipelineConfig:
    return PipelineConfig.model_validate(_load_yaml(path))


def default_selection(models: ModelsConfig, pipeline: PipelineConfig) -> Selection:
    """Used before `optimize` has run: every step uses the first available model,
    falling back to the others in config order."""
    avail = [m.id for m in models.available()] or [m.id for m in models.models]
    return Selection(
        steps={s: StepSelection(model=avail[0], fallbacks=avail[1:]) for s in pipeline.steps},
        source="default (optimize has not been run)",
    )


def load_selection(path: Path, models: ModelsConfig, pipeline: PipelineConfig) -> Selection:
    if not path.exists():
        return default_selection(models, pipeline)
    sel = Selection.model_validate(_load_yaml(path))
    known = {m.id for m in models.models}
    for step, s in sel.steps.items():
        if step not in pipeline.steps:
            raise ValueError(f"{path}: unknown step {step!r}")
        for mid in [s.model, *s.fallbacks]:
            if mid != NONE_MODEL and mid not in known:
                raise ValueError(f"{path}: step {step!r} uses model {mid!r} not in models config")
        if s.model == NONE_MODEL and not pipeline.steps[step].optional:
            raise ValueError(f"{path}: step {step!r} is not optional and cannot be 'none'")
    for step in pipeline.steps:  # steps missing from selected.yaml get the default
        if step not in sel.steps:
            sel.steps[step] = default_selection(models, pipeline).steps[step]
    return sel


def save_selection(path: Path, sel: Selection) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(sel.model_dump(exclude_none=True), f, sort_keys=False)
