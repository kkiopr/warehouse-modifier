"""FastAPI application for the warehouse modifier backend."""
from __future__ import annotations

import os

import numpy as np
from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from backend.app.providers.vision import (
    VisionNotConfiguredError,
    VisionProvider,
    VisionProviderError,
    get_vision_config,
    get_vision_provider,
)
from backend.app.schemas import (
    ExtractionResponse,
    OptimizeRequest,
    OptimizeResponse,
    RouteRequest,
    RouteResponse,
    ScenarioParseRequest,
    ScenarioParseResponse,
    SettingsInfo,
    SyntheticLayoutRequest,
    WarehouseLayout,
)
from backend.app.services.extraction import payload_to_layout
from backend.app.services.layout import synthetic_layout, warehouse_from_layout
from backend.app.services.optimize import OptimizationError, run_experiment
from backend.app.services.routes import routes_for_lists
from backend.app.services.scenario import parse_scenario_text

APP_VERSION = "0.2.0"
MAX_IMAGE_BYTES = int(float(os.getenv("VISION_MAX_IMAGE_MB") or "10") * 1024 * 1024)
ALLOWED_IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif", "image/bmp"}

app = FastAPI(
    title="Warehouse Modifier API",
    version=APP_VERSION,
    description=(
        "Move-capped warehouse slotting optimization (VNS/ALNS), pick-route generation, "
        "and WMS layout screenshot extraction."
    ),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # dev-friendly; restrict via reverse proxy/CORS config in production
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(OptimizationError)
async def _optimization_error_handler(_, exc: OptimizationError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(VisionNotConfiguredError)
async def _vision_not_configured_handler(_, exc: VisionNotConfiguredError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(VisionProviderError)
async def _vision_provider_error_handler(_, exc: VisionProviderError) -> JSONResponse:
    return JSONResponse(status_code=502, content={"detail": str(exc)})


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "version": APP_VERSION}


@app.get("/api/settings", response_model=SettingsInfo)
def settings() -> SettingsInfo:
    try:
        cfg = get_vision_config()
    except VisionNotConfiguredError as exc:
        return SettingsInfo(
            vision_provider=os.getenv("VISION_PROVIDER", "openai_compatible"),
            vision_configured=False,
            vision_model=os.getenv("VISION_MODEL") or None,
            vision_api_base=os.getenv("VISION_API_BASE") or None,
        )
    return SettingsInfo(
        vision_provider=cfg.provider,
        vision_configured=cfg.configured,
        vision_model=cfg.model,
        vision_api_base=cfg.api_base,
    )


@app.post("/api/warehouse/synthetic", response_model=WarehouseLayout)
def create_synthetic_layout(req: SyntheticLayoutRequest) -> WarehouseLayout:
    try:
        return synthetic_layout(req)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/scenario/parse", response_model=ScenarioParseResponse)
def parse_scenario(req: ScenarioParseRequest) -> ScenarioParseResponse:
    deltas, unresolved = parse_scenario_text(req.text, req.warehouse)
    return ScenarioParseResponse(
        text=req.text,
        demand_deltas=deltas,
        unresolved=unresolved,
    )


@app.post("/api/optimize", response_model=OptimizeResponse)
def optimize(req: OptimizeRequest) -> OptimizeResponse:
    return run_experiment(req)


@app.post("/api/routes", response_model=RouteResponse)
def routes(req: RouteRequest) -> RouteResponse:
    layout = req.warehouse
    wh = warehouse_from_layout(layout)
    loc = np.asarray(req.loc if req.loc is not None else layout.loc0, dtype=int)
    if len(loc) == 0:
        raise HTTPException(status_code=422, detail="layout has no SKUs")
    if len(set(loc.tolist())) != len(loc):
        raise HTTPException(status_code=422, detail="loc must assign each SKU a unique slot")
    if np.any(loc < 0) or np.any(loc >= wh.n_slots):
        raise HTTPException(status_code=422, detail="loc contains out-of-range slot ids")
    if not bool(wh.active[loc].all()):
        raise HTTPException(status_code=422, detail="loc places SKUs in inactive slots")
    for idx, order in enumerate(req.orders):
        for sku in order:
            if sku < 0 or sku >= len(loc):
                raise HTTPException(
                    status_code=422,
                    detail=f"order {idx} references unknown SKU id {sku}",
                )
    names = [s.name for s in layout.sku_catalog]
    routes_out = routes_for_lists(wh, loc, req.orders, sku_names=names)
    return RouteResponse(
        routes=routes_out,
        total_distance=float(sum(r.distance for r in routes_out)),
    )


@app.post("/api/warehouse/extract", response_model=ExtractionResponse)
async def extract_warehouse(
    file: UploadFile = File(..., description="WMS layout screenshot (PNG/JPEG/WebP)"),
    provider: VisionProvider = Depends(get_vision_provider),
) -> ExtractionResponse:
    content_type = (file.content_type or "").lower()
    if content_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=415,
            detail=f"unsupported image content type {content_type!r}; allowed: {sorted(ALLOWED_IMAGE_TYPES)}",
        )
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="uploaded image is empty")
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"image is too large ({len(data)} bytes); max is {MAX_IMAGE_BYTES} bytes",
        )
    payload = await run_in_threadpool(provider.extract_layout, data, content_type)
    layout, warnings = payload_to_layout(payload, name=file.filename or "extracted")
    return ExtractionResponse(
        layout=layout,
        provider=provider.provider_name,
        model=provider.model_name,
        confidence=payload.confidence,
        needs_review=bool(payload.needs_review or warnings),
        notes=payload.notes,
        warnings=warnings,
        raw_text=None,
    )
