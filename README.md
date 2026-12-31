# Warehouse Modifier

Move-capped warehouse slotting optimization: reposition at most `K` SKUs to reduce
pick travel after demand shifts, using VNS and ALNS over a fast proxy objective
and an exact comb-layout route evaluator.

Includes a FastAPI backend (optimization, route generation, WMS screenshot
extraction), a terminal dashboard that consumes the exact same service, and a
local chat frontend (`frontend/`) adapted from the Figma Make "Warehouse AI Chat
Prototype" that connects to the backend through `/api`.

## Requirements

- Python 3.10+
- Node 20+ (for the frontend)
- `pip install -r requirements.txt`
- `cd frontend && npm install`

## Run

From `warehouse-modifier/`:

```bash
# Unit tests (core algorithms + backend API)
python -m pytest tests backend/tests -q

# Correctness / sanity checks
python src/algorithms/check.py

# Terminal dashboard (warehouse map, metrics, math)
python src/terminal_dashboard.py --time-limit 2 --K 60
python src/terminal_dashboard.py --capacity-down 3 --K 40 --no-color

# Benchmark (time limit per solver in seconds)
python src/benchmark.py 2

# API server (docs at http://localhost:8000/docs)
uvicorn backend.app.main:app --reload --port 8000
```

### Chat frontend

Run the API from the repo root, then the Vite dev server from `frontend/`:

```bash
cd frontend
npm run dev      # http://localhost:5173, proxies /api to http://127.0.0.1:8000
npm run build    # type-check + production build into frontend/dist
npm run preview  # preview the production build on http://localhost:4173
```

The dev/preview server proxies `/api` to `http://127.0.0.1:8000` by default.
Override the proxy target with `VITE_BACKEND_URL` (restart Vite), or serve the
built frontend from a different origin by setting `VITE_API_BASE`
(e.g. `http://localhost:8000`) at build time. The original Figma Make preview
cannot reach a local backend; run this local copy instead. To publish it back
to Figma Make you would need a publicly reachable backend URL and to replace
the `/api` references with that base URL.

On load the chat connects to `/api/health` and loads a demo warehouse
(`16×25`, 300 SKUs, 8 categories). You can then:

- Upload or drag a WMS layout screenshot (image button) to call
  `/api/warehouse/extract`. If extraction is unavailable the message explains
  that and keeps the current layout.
- Describe a demand shift such as `categories 0 and 1 x3`, `SKU-012 x2`, or
  `all SKUs +50%`. The text is parsed by `/api/scenario/parse`, then
  `/api/optimize` runs VNS/ALNS and renders before/after heatmaps, moved SKUs,
  solver metrics, and sample pick routes.
- Say `optimize`, `clear scenario`, or `load demo` to control the workspace;
  general warehouse questions still get canned guidance replies.

## Host as a website

The simplest deployment is **one service**: FastAPI serves both `/api` and the
built frontend from the same origin. No CORS or API-base configuration needed.

### Option 1: Docker (works on Render, Railway, Fly.io, VPS, etc.)

```bash
docker build -t warehouse-modifier .
docker run --rm -p 8000:8000 --env-file .env warehouse-modifier
# open http://localhost:8000
```

- Set `VISION_*` variables in the hosting dashboard (or `--env-file`) — never
  bake them into the frontend or commit `.env`.
- **Render**: create a Web Service from the repo, choose Docker, health check
  path `/api/health`, add env vars.
- **Railway / Fly.io**: deploy the repo Dockerfile, expose port `8000`, add env
  vars; Fly needs `internal_port = 8000` in `fly.toml`.
- **VPS**: run the container behind Caddy/nginx with HTTPS (Let's Encrypt), or
  use the platform's TLS. On a VPS, set `FORWARDED_ALLOW_IPS=127.0.0.1` (or your
  proxy's IP) and run Uvicorn behind the proxy; on a managed container platform
  where traffic only arrives through the platform proxy, set
  `FORWARDED_ALLOW_IPS=*` so rate limiting keys on the real client IP.
- Vision on a hosted site: hosted providers (OpenRouter/OpenAI) are easiest.
  Local Ollama requires running Ollama somewhere reachable from the container
  (usually a bigger VPS), and by default the backend expects Ollama at
  `http://localhost:11434/v1`.

### Option 2: Run directly on a server

```bash
cd frontend && npm ci && npm run build && cd ..
pip install -r requirements.txt
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --proxy-headers
```

When `frontend/dist` exists, opening `http://localhost:8000` serves the app.
Put nginx/Caddy in front for HTTPS and optionally request/rate limits.

## Sessions, privacy, and safety

- **No accounts or sessions.** The server keeps no database, no cookies, no
  server-side session state, and writes no uploaded files to disk. Chat state
  lives only in browser memory; closing/refreshing the tab ends the session.
  API responses send `Cache-Control: no-store`.
- **Uploads** are processed in memory, limited to `VISION_MAX_IMAGE_MB`
  (default 10 MB), checked for allowed MIME types and real image file
  signatures, and sent to the configured vision provider for that request only.
  With hosted providers the image leaves your server to that provider; use
  Ollama if screenshots must stay local.
- **Built-in HTTP safeguards:** security headers + Content-Security-Policy,
  same-origin API by default (cross-origin browser access disabled unless
  `CORS_ORIGINS` is set), per-IP in-memory rate limits (30/min optimize, 20/min
  extract, 300/min other API by default; tune with `RATE_LIMIT_*`), JSON body
  size cap (`MAX_JSON_BODY_BYTES`), bounded layout/order/time limits, and
  non-root Docker user.
- **Residual risks to remember:** there is no login, so anyone with the URL can
  spend optimizer CPU and vision-provider credits. The in-memory limiter is per
  process; for serious public traffic add edge rate limiting/WAF (Cloudflare,
  platform proxy) and optionally a CAPTCHA/Turnstile or access gate. Keep API
  keys server-side only, serve over HTTPS, and monitor provider usage/billing.

## Backend API

All optimization/scenario requests use the shared `WarehouseLayout` schema:

- `POST /api/warehouse/synthetic` — create a synthetic layout (for starting a
  session or tests). Body: `n_aisles`, `slots_per_aisle`, `n_skus`, `n_cats`,
  `pitch`, `seed`, `base_orders`, `capacity_down`.
- `POST /api/optimize` — run VNS and/or ALNS for a layout + scenario.
  Body: `warehouse`, `scenario`, `K`, `time_limit`, `seed`, `lam`, `solvers`,
  `sample_routes`.
  Scenario demand deltas support `target_type` = `sku` | `category` | `all`
  with `target` (SKU id or SKU name, category id, or null) and `multiplier`.
  Returns baselines, solver metrics, proxy terms, exact held-out travel, moved
  SKUs, accuracy checks, and sample pick routes.
- `POST /api/scenario/parse` — turn short natural-language demand shifts into
  structured `DemandDelta` items, optionally validated against a layout
  (e.g. "categories 0 and 1 x3; SKU-012 x2", "all SKUs +50%").
- `POST /api/routes` — generate exact comb-layout pick routes for a layout and
  list of orders (list of SKU-id lists). Returns ordered stops, polyline path,
  and exact route distance.
- `POST /api/warehouse/extract` — upload a WMS layout screenshot (`multipart`
  field `file`) and get back a normalized, editable `WarehouseLayout` plus
  `confidence`, `notes`, `needs_review`, and `warnings`. Image is processed by
  an OpenAI-compatible vision model; user review/correction in the frontend is
  expected before optimizing.
- `GET /api/health`, `GET /api/settings` — status and vision provider readiness.

Full request/response schemas are defined in `backend/app/schemas.py` and shown
in `/docs` / `/openapi.json`.

## Vision model for WMS screenshot extraction

Copy `.env.example` to `.env` in the repo root and uncomment one option. The
backend loads `.env` automatically on startup; real environment variables
(including your hosting dashboard's env vars) take precedence. Restart the API
after changing it.

**Option A — local Ollama (free, offline):**

```bash
# 1) Install Ollama, then in a terminal:
ollama pull qwen2.5vl:7b
ollama serve

# 2) In repo-root .env (or PowerShell $env:VISION_PROVIDER="ollama", etc.):
VISION_PROVIDER=ollama
VISION_MODEL=qwen2.5vl:7b
VISION_API_BASE=http://localhost:11434/v1
```

**Option B — hosted provider (OpenRouter / OpenAI / other OpenAI-compatible):**

```bash
VISION_PROVIDER=openrouter            # or: openai, openai_compatible
VISION_API_KEY=your-key
VISION_MODEL=<a vision-capable model id currently offered by your provider>
# VISION_API_BASE=https://openrouter.ai/api/v1   # defaults per provider, or set for custom
```

Optional: `VISION_TIMEOUT` (default 60s), `VISION_MAX_TOKENS` (default 8192),
`VISION_MAX_IMAGE_MB` (default 10). Check readiness with `GET /api/settings`
(reports `vision_configured`, never returns the API key). If the vision provider
is missing/invalid, `/api/warehouse/extract` returns 503 (or 502 on provider
errors). The extraction prompt asks the model to return only strict JSON; the
backend validates it and normalizes slots/SKUs into a layout for the frontend
editor.

## Screenshot → optimize flow

1. Frontend uploads a WMS layout screenshot to `/api/warehouse/extract`.
2. User reviews/corrects the returned `WarehouseLayout` (grid size, active
   slots, SKU placements/names).
3. Frontend sends the corrected layout + structured scenario deltas (from the
   user's hypothetical) to `/api/optimize`.
4. Show before/after map, moved SKUs, proxy/exact math, and pick routes from
   `sample_routes` (or call `/api/routes` for more orders).

## Layout

- `frontend/src/App.tsx` — Synkrato chat UI, workspace state, upload/optimize flow
- `frontend/src/api.ts` — typed backend client
- `frontend/src/components/` — grid heatmap, extraction card, optimization result card
- `src/algorithms/core.py` — warehouse geometry, synthetic demand, exact travel evaluator
- `src/algorithms/solver.py` — proxy objective, incremental state, repair, VNS, ALNS
- `src/algorithms/check.py` — validation script
- `src/terminal_dashboard.py` — terminal visualization over shared backend service
- `src/benchmark.py` — benchmark runner
- `backend/app/schemas.py` — Pydantic API data contracts
- `backend/app/services/layout.py` — layout ↔ warehouse conversion, synthetic layout
- `backend/app/services/scenario.py` — demand deltas → train/test order sets, scenario text parser
- `backend/app/services/optimize.py` — shared optimization/metrics service
- `backend/app/services/routes.py` — exact comb pick-route strategy
- `backend/app/services/extraction.py` — vision payload → editable layout
- `backend/app/providers/vision.py` — OpenAI-compatible vision provider
- `backend/app/security.py` — security headers, body caps, per-IP rate limiting
- `backend/app/main.py` — FastAPI endpoints + static serving of built frontend
- `Dockerfile` / `.dockerignore` — single-image deployment (API + frontend)
- `tests/test_algorithms.py` — core unit tests
- `backend/tests/test_api.py` — API and extraction tests
