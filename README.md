# Warehouse Modifier

Move-capped warehouse slotting optimization: reposition at most `K` SKUs to reduce
pick travel after demand shifts, using VNS and ALNS over a fast proxy objective
and an exact comb-layout route evaluator.

Includes a FastAPI backend (optimization, route generation, CSV/JSON layout
import, and optional WMS screenshot extraction), a terminal dashboard that
consumes the exact same service, and a local chat frontend (`frontend/`)
adapted from the Figma Make "Warehouse AI Chat Prototype" that connects to the
backend through `/api`.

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

- Upload or drag a **CSV or JSON layout export** (file button) to call
  `/api/warehouse/import`. Successful import shows a reading summary (grid
  dimensions, active/occupied slots, fill rate, unique labels, categories,
  notes/warnings) and immediately runs baseline optimization on the imported
  layout so you get travel math right away. Template files are available from
  the links under the message box.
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
- **CSV/JSON layout imports** are processed in memory, limited to
  `MAX_IMPORT_MB` (default 5 MB) and bounded row/SKU/slot counts. Invalid or
  incomplete files return 422 with a specific error and never replace the
  current workspace layout. No external service or model is called.
- **Optional screenshot uploads** are processed in memory, limited to
  `VISION_MAX_IMAGE_MB` (default 10 MB), checked for allowed MIME types and
  real image file signatures, and sent to the configured vision provider for
  that request only. The vision prompt treats text inside images as untrusted
  (not instructions) and explicitly flags non-WMS images; the backend rejects
  payloads marked as non-warehouse or with no extracted slots (returns 422) so
  a bad upload never replaces the current workspace layout. A daily
  provider-call cap (`VISION_DAILY_LIMIT`, default 50 per UTC day per process;
  0 disables) limits credit burn. With hosted providers the image leaves your
  server to that provider; use Ollama if screenshots must stay local.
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
- `POST /api/warehouse/import` — upload a CSV or JSON warehouse layout export
  (`multipart` field `file`) and get back a validated `WarehouseLayout`, the
  reading `summary`, `format`, `notes`, and `warnings`. This is the recommended
  input path and needs no model or API key.
- `POST /api/warehouse/extract` — optional WMS screenshot extraction: upload an
  image (`multipart` field `file`) and get back a normalized `WarehouseLayout`
  plus a reading `summary` and `confidence`, `notes`, `needs_review`, and
  `warnings`. Requires a configured vision model; review the grid/reading
  summary before trusting results.
- `GET /api/health`, `GET /api/settings` — status and vision provider readiness.

Full request/response schemas are defined in `backend/app/schemas.py` and shown
in `/docs` / `/openapi.json`.

## Layout import formats (CSV / JSON)

CSV/JSON import is exact and deterministic — no vision model is needed. The UI
has **CSV template** / **JSON template** download links under the message box.

### CSV (one row per occupied slot)

```csv
# name: Main warehouse
# n_aisles: 4
# slots_per_aisle: 5
# pitch: 3.0
# layout_type: comb
# inactive_slots: 19
aisle,depth,sku,category
1,1,SKU-101,0
1,2,SKU-102,0
2,1,SKU-103,1
```

- Required columns: `aisle`, `depth`, `sku` (header names are case-insensitive;
  common aliases like `aisle_id`, `sku_code`, `product` are accepted).
- Optional columns: `category`, `active` / `status` (`active`/`inactive`,
  `true`/`false`). Rows with an empty `sku` and active status are empty slots.
- `aisle` is **1-based by default** and converted to the internal 0-based grid.
  If any row uses aisle `0`, the file is treated as 0-based. Override with
  `# aisle_base: 0` or `# aisle_base: 1`.
- `depth` is 1-based from the front cross aisle.
- `#` comment lines carry optional metadata: `name`, `n_aisles`,
  `slots_per_aisle`, `pitch`, `layout_type`, `active_slots` or
  `inactive_slots` (comma-separated **0-based slot ids** =
  `aisle0 * slots_per_aisle + (depth - 1)`).
- If dimensions are omitted they are inferred from the rows present.
- `category` can be numeric or a label (labels are mapped to ids); if omitted,
  categories are inferred from SKU labels so demand shifts still work.
- File must be UTF-8, up to `MAX_IMPORT_MB` (default 5 MB), max 5000 SKUs.

### JSON

Friendlier format:

```json
{
  "name": "Main warehouse",
  "n_aisles": 4,
  "slots_per_aisle": 5,
  "pitch": 3.0,
  "layout_type": "comb",
  "inactive_slots": [19],
  "slots": [
    {"aisle": 1, "depth": 1, "sku": "SKU-101", "category": 0},
    {"aisle": 1, "depth": 2, "sku": "SKU-102", "category": 0}
  ]
}
```

Aisle rules, optional `active`/`status` per slot, derived dimensions, and
category inference are the same as CSV. `slots` may also be named `placements`,
`skus`, or `occupied_slots`. The full internal `WarehouseLayout` schema
(`n_aisles`, `slots_per_aisle`, `active_slots`, `loc0`, `sku_catalog`) is also
accepted and round-trips exactly.

## Vision model for WMS screenshot extraction (optional)

The CSV/JSON importer above works with no model configured. Screenshot
extraction (`/api/warehouse/extract`) is optional and requires a vision model.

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

Optional: `VISION_TIMEOUT` (default 60s), `VISION_MAX_TOKENS` (default 8192;
raise to `16384` if dense screenshots get cut off), `VISION_MAX_IMAGE_MB`
(default 10), `VISION_DAILY_LIMIT` (default 50 provider calls per UTC day per
process; `0` disables). Check readiness with `GET /api/settings` (reports
`vision_configured`, never returns the API key). If the vision provider is
missing/invalid, `/api/warehouse/extract` returns 503 (or 502 on provider
errors).

**Accuracy expectations:** screenshot extraction requires a vision-capable
model — there is no deterministic OCR/grid parser in this repo, so without a
configured provider uploads cannot be read (the demo and any API-supplied
layout still optimize normally). Even with a good model, screenshots are a
lossy input: dense grids, tiny labels, low resolution, or angled photos cause
misreads. The prompt prioritizes accuracy over coverage (unreadable labels are
flagged for review rather than guessed), and the response includes a reading
summary so gaps are visible. For production-grade accuracy, a WMS CSV/JSON
export (exact grid + SKU rows) is the better input format and can be added as
a separate import endpoint. Also note that travel math uses synthetic demand
generated from the layout (and your demand-shift prompts), not real order
history.

## Layout import → optimize flow

1. Frontend uploads a CSV/JSON layout export to `/api/warehouse/import`.
2. Backend parses/validates rows into a `WarehouseLayout` and returns a reading
   `summary`, `notes`, and `warnings`.
3. Frontend shows the imported layout card and immediately runs baseline
   `/api/optimize` on it.
4. Describe a demand shift to rerun `/api/optimize` with structured deltas; the
   UI shows before/after maps, moved SKUs, proxy/exact math, and sample routes
   from `sample_routes` (or call `/api/routes` for more orders).

Optional screenshot path: upload an image to `/api/warehouse/extract` (requires
a configured vision model) and it returns the same `layout` + `summary` shape.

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
- `backend/app/services/extraction.py` — vision payload → normalized layout + summary
- `backend/app/services/import_layout.py` — CSV/JSON layout export parser/validator
- `backend/app/providers/vision.py` — optional OpenAI-compatible vision provider
- `backend/app/security.py` — security headers, body caps, per-IP rate limiting
- `backend/app/main.py` — FastAPI endpoints + static serving of built frontend
- `Dockerfile` / `.dockerignore` — single-image deployment (API + frontend)
- `tests/test_algorithms.py` — core unit tests
- `backend/tests/test_api.py` — API and extraction tests
