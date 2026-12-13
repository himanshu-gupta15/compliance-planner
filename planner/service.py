"""Wiring: build all components from Settings (shared by the API, eval and optimize)."""
from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from planner.config import (ROOT, ModelsConfig, PipelineConfig, Selection, Settings, load_models,
                            load_pipeline, load_selection)
from planner.corpus.index import BM25Index
from planner.corpus.ingest import build_index
from planner.llm.budget import BudgetLedger
from planner.llm.router import Router
from planner.pipeline.planner import Planner

log = logging.getLogger(__name__)


@dataclass
class Components:
    settings: Settings
    models: ModelsConfig
    pipeline: PipelineConfig
    selection: Selection
    index: BM25Index
    ledger: BudgetLedger
    router: Router
    planner: Planner


def load_or_build_index(settings: Settings) -> BM25Index:
    if BM25Index.exists(settings.index_dir):
        return BM25Index.load(settings.index_dir)
    log.info("no index at %s; building from %s", settings.index_dir, settings.docs_dir)
    try:
        return build_index(settings.docs_dir, settings.index_dir, ROOT / "config" / "documents.yaml")
    except FileNotFoundError as e:
        log.warning("%s: the service will answer 503 not_ready until documents are added and "
                    "`planner ingest` is run", e)
        return BM25Index([], {}, {})


def build_components(settings: Settings | None = None, *, ledger: BudgetLedger | None = None,
                     transport: httpx.AsyncBaseTransport | None = None,
                     selection: Selection | None = None, response_cache: bool = True,
                     rate_window_s: float = 60.0) -> Components:
    settings = settings or Settings.from_env()
    models = load_models(settings.models_path)
    pipeline = load_pipeline(settings.pipeline_path)
    sel = selection or load_selection(settings.selected_path, models, pipeline)
    index = load_or_build_index(settings)
    ledger = ledger or BudgetLedger(settings.total_budget_usd, settings.ledger_path)
    router = Router(models, pipeline.router, ledger, transport=transport, rate_window_s=rate_window_s)
    planner = Planner(models, pipeline, sel, index, router,
                      response_cache_size=settings.response_cache_size if response_cache else 0)
    return Components(settings, models, pipeline, sel, index, ledger, router, planner)
