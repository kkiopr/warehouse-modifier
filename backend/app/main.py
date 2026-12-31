"""FastAPI application for the warehouse modifier backend."""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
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
    LayoutImportResponse,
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
from backend.app.security import DailyQuota, SecurityMiddleware
from backend.app.services.extraction import extraction_summary, payload_to_layout
from backend.app.services.import_layout import LayoutImportError, parse_layout_import
from backend.app.services.layout import synthetic_layout, warehouse_from_layout
from backend.app.services.optimize import OptimizationError, run_experiment
from backend.app.services.routes import routes_for_lists
from backend.app.services.scenario import parse_scenario_text

APP_VERSION = "0.3.0"
MAX_IMAGE_BYTES = int(float(os.getenv("VISION_MAX_IMAGE_MB") or "10") * 1024 * 1024)
MAX_IMPORT_BYTES = int(float(os.getenv("MAX_IMPORT_MB") or "5") * 1024 * 1024)
_ALLOWED_IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif", "image/bmp"}


def _vision_daily_limit() -> int:
    try:
        return max(0, int(os.getenv("VISION_DAILY_LIMIT") or "50"))
    except ValueError:
        return 50


# Hard cap on provider calls per UTC day (per process) to protect free/paid credits.
VISION_DAILY_QUOTA = DailyQuota(_vision_daily_limit())

app = FastAPI(
    title="Warehouse Modifier API",
    version=APP_VERSION,
    description=(
        "Move-capped warehouse slotting optimization (VNS/ALNS), pick-route generation, "
        "CSV/JSON layout import, and optional WMS layout screenshot extraction."
    ),
)

# Stateless by design: no database, no sessions, no server-side file writes.
# SecurityMiddleware is the inner layer; CORSMiddleware (when configured) wraps it.
app.add_middleware(
    SecurityMiddleware,
    upload_max_bytes=max(MAX_IMAGE_BYTES, MAX_IMPORT_BYTES) + 2 * 1024 * 1024,
)

# Cross-origin browser access is disabled unless explicitly allowlisted.
# The bundled frontend is same-origin (FastAPI serves it, or Vite proxies /api),
# so CORS is only needed for separate frontend/backend deployments.
_cors_origins = [o.strip() for o in (os.getenv("CORS_ORIGINS") or "").split(",") if o.strip()]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type"],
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


def _matches_image_type(content_type: str, data: bytes) -> bool:
    if content_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type in ("image/jpeg", "image/jpg"):
        return data.startswith(b"\xff\xd8\xff")
    if content_type == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if content_type == "image/bmp":
        return data.startswith(b"BM")
    if content_type == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


@app.post("/api/warehouse/import", response_model=LayoutImportResponse)
async def import_warehouse_layout(
    file: UploadFile = File(..., description="CSV or JSON warehouse layout export"),
) -> LayoutImportResponse:
    filename = file.filename or "layout"
    suffix = Path(filename).suffix.lower()
    content_type = (file.content_type or "").lower()
    if suffix == ".csv" or (
        not suffix and content_type in ("text/csv", "application/csv", "application/vnd.ms-excel")
    ):
        fmt = "csv"
    elif suffix == ".json" or (
        not suffix and content_type in ("application/json", "text/json")
    ):
        fmt = "json"
    else:
        raise HTTPException(
            status_code=415,
            detail="unsupported file type; upload a .csv or .json warehouse layout export",
        )
    data = await file.read(MAX_IMPORT_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="uploaded file is empty")
    if len(data) > MAX_IMPORT_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"file is too large; max is {MAX_IMPORT_BYTES} bytes",
        )
    try:
        layout, warnings, notes = parse_layout_import(
            data, fmt, default_name=Path(filename).stem or "imported"
        )
    except LayoutImportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return LayoutImportResponse(
        layout=layout,
        summary=extraction_summary(layout, warnings),
        format=fmt,  # type: ignore[arg-type]
        notes=notes,
        warnings=warnings,
    )


@app.post("/api/warehouse/extract", response_model=ExtractionResponse)
async def extract_warehouse(
    file: UploadFile = File(..., description="WMS layout screenshot (PNG/JPEG/WebP/GIF/BMP)"),
    provider: VisionProvider = Depends(get_vision_provider),
) -> ExtractionResponse:
    content_type = (file.content_type or "").lower()
    if content_type not in _ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=415,
            detail=f"unsupported image content type {content_type!r}; allowed: {sorted(_ALLOWED_IMAGE_TYPES)}",
        )
    # Read at most one byte past the limit so oversized uploads are never buffered in full.
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="uploaded image is empty")
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"image is too large; max is {MAX_IMAGE_BYTES} bytes",
        )
    if not _matches_image_type(content_type, data):
        raise HTTPException(
            status_code=400,
            detail=f"uploaded file is not a valid {content_type} image",
        )
    if not VISION_DAILY_QUOTA.try_consume():
        raise HTTPException(
            status_code=429,
            detail="Daily screenshot extraction limit reached. Try again tomorrow.",
        )
    payload = await run_in_threadpool(provider.extract_layout, data, content_type)
    layout, warnings = payload_to_layout(payload, name=file.filename or "extracted")
    if not payload.is_warehouse_layout or not layout.loc0:
        raise HTTPException(
            status_code=422,
            detail=(
                "This image doesn't look like a usable WMS warehouse layout. "
                "Upload a warehouse map screenshot; your current layout was not changed."
            ),
        )
    return ExtractionResponse(
        layout=layout,
        summary=extraction_summary(layout, warnings),
        provider=provider.provider_name,
        model=provider.model_name,
        confidence=payload.confidence,
        needs_review=bool(payload.needs_review or warnings),
        notes=payload.notes,
        warnings=warnings,
        raw_text=None,
    )


# --------------------------------------------------------------------------- built frontend (same-origin hosting)
# Running `npm run build` in frontend/ produces frontend/dist. When present, the
# API serves that SPA so one process/container hosts both UI and API.
_default_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
_frontend_dist = Path(os.getenv("FRONTEND_DIST") or _default_dist).resolve()
if _frontend_dist.is_dir():
    _assets_dir = _frontend_dist / "assets"
    if _assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=_assets_dir), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_frontend(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        target = (_frontend_dist / full_path).resolve()
        if target.is_file() and (_frontend_dist == target or _frontend_dist in target.parents):
            return FileResponse(target)
        return FileResponse(_frontend_dist / "index.html", headers={"Cache-Control": "no-cache"})
