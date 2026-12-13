"""HTTP API.

POST /v1/plan   {"scenario": "...", "max_cost_usd": 0.05}
GET  /healthz   liveness + whether the index is loaded
GET  /v1/usage  service-wide spend and tokens
GET  /v1/config the model chosen for each step, and the indexed documents
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from planner.errors import InvalidRequest, Overloaded, PlannerError
from planner.pipeline.schemas import PlanRequest, PlanResponse
from planner.service import Components, build_components

log = logging.getLogger("planner.api")


def create_app(components: Components | None = None) -> FastAPI:
    state: dict = {"c": components, "inflight": 0}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if state["c"] is None:
            state["c"] = build_components()
        c: Components = state["c"]
        log.info("ready: %d docs, %d chunks; steps=%s", len(c.index.docs), len(c.index.chunks),
                 {k: v.model for k, v in c.selection.steps.items()})
        yield
        await c.router.aclose()

    app = FastAPI(title="Compliance Planner", version="0.1.0", lifespan=lifespan)

    def err(status: int, type_: str, message: str, retry_after: float | None = None,
            cost_usd: float | None = None) -> JSONResponse:
        headers = {"Retry-After": str(int(max(1, retry_after)))} if retry_after else None
        body: dict = {"type": type_, "message": message}
        if cost_usd:
            body["cost_usd"] = cost_usd  # what the failed request had already spent
        return JSONResponse(status_code=status, content={"error": body}, headers=headers)

    @app.exception_handler(PlannerError)
    async def _planner_error(_: Request, e: PlannerError):
        return err(e.status, e.type, e.message, e.retry_after, e.cost_usd)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError):
        msgs = "; ".join(f"{'.'.join(str(x) for x in d['loc'][1:])}: {d['msg']}" for d in e.errors())
        return err(400, InvalidRequest.type, msgs or "invalid request")

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, e: Exception):
        log.exception("unhandled error")
        return err(500, "internal_error", f"{type(e).__name__}: internal error")

    @app.post("/v1/plan", response_model=PlanResponse)
    async def plan(req: PlanRequest) -> PlanResponse:
        c: Components = state["c"]
        if state["inflight"] >= c.settings.max_inflight:
            raise Overloaded(f"more than {c.settings.max_inflight} requests in flight", retry_after=2)
        cap = c.settings.max_cost_per_request_usd
        if req.max_cost_usd is not None:
            cap = min(cap, req.max_cost_usd)
        state["inflight"] += 1
        try:
            return await c.planner.plan(req.scenario, cap)
        finally:
            state["inflight"] -= 1

    @app.get("/healthz")
    async def healthz():
        c: Components = state["c"]
        return {"status": "ok", "documents": len(c.index.docs), "chunks": len(c.index.chunks),
                "inflight": state["inflight"]}

    @app.get("/v1/usage")
    async def usage():
        c: Components = state["c"]
        snap = c.ledger.snapshot()
        snap["per_model_peak_window"] = {
            mid: {"requests": lim.max_requests_in_window, "tokens": lim.max_tokens_in_window,
                  "rpm_limit": lim.rpm, "tpm_limit": lim.tpm}
            for mid, lim in c.router.limiters.items()}
        return snap

    @app.get("/v1/config")
    async def config():
        c: Components = state["c"]
        return {"steps": {k: v.model_dump() for k, v in c.selection.steps.items()},
                "selection_source": c.selection.source,
                "max_cost_per_request_usd": c.settings.max_cost_per_request_usd,
                "documents": [{"document": m.doc_id, "issuer": m.issuer, "date": m.date, "ref": m.ref,
                               "status": m.status, "title": m.title}
                              for m in sorted(c.index.docs.values(), key=lambda m: m.doc_id)]}

    return app


def app_factory() -> FastAPI:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    return create_app()
