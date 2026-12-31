import type {
  ExtractionResponse,
  LayoutImportResponse,
  OptimizeRequest,
  OptimizeResponse,
  ScenarioParseResponse,
  SettingsInfo,
  SyntheticLayoutRequest,
  WarehouseLayout,
} from './types'

const configuredBase = (import.meta.env.VITE_API_BASE as string | undefined)?.trim()
export const API_BASE = configuredBase ? configuredBase.replace(/\/+$/, '') : ''
export const API_DISPLAY = API_BASE || '/api (proxied to http://127.0.0.1:8000)'

export class ApiError extends Error {
  status: number
  detail: string

  constructor(status: number, detail: string) {
    super(detail)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

function formatDetail(detail: unknown): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map(item => {
        if (item && typeof item === 'object' && 'msg' in item) {
          const where = Array.isArray((item as { loc?: unknown[] }).loc)
            ? (item as { loc: unknown[] }).loc.filter(x => x !== 'body').join('.')
            : ''
          return `${where ? `${where}: ` : ''}${String((item as { msg: unknown }).msg)}`
        }
        return typeof item === 'string' ? item : JSON.stringify(item)
      })
      .join('; ')
  }
  if (detail && typeof detail === 'object') return JSON.stringify(detail)
  return 'Request failed'
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(`${API_BASE}${path}`, init)
  } catch {
    throw new ApiError(
      0,
      `Could not reach the backend at ${API_DISPLAY}. Start it from the repo root with: uvicorn backend.app.main:app --reload --port 8000`,
    )
  }

  const raw = await res.text()
  let data: unknown = null
  if (raw) {
    try {
      data = JSON.parse(raw)
    } catch {
      data = raw
    }
  }

  if (!res.ok) {
    const detail =
      data && typeof data === 'object' && 'detail' in data
        ? (data as { detail: unknown }).detail
        : raw || res.statusText
    throw new ApiError(res.status, formatDetail(detail))
  }

  return data as T
}

const jsonHeaders = { 'Content-Type': 'application/json' }

export function getHealth(): Promise<{ status: string; version: string }> {
  return request('/api/health')
}

export function getSettings(): Promise<SettingsInfo> {
  return request('/api/settings')
}

export function createSyntheticLayout(req: SyntheticLayoutRequest): Promise<WarehouseLayout> {
  return request('/api/warehouse/synthetic', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify(req),
  })
}

export function parseScenario(
  text: string,
  warehouse?: WarehouseLayout | null,
): Promise<ScenarioParseResponse> {
  return request('/api/scenario/parse', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify({ text, warehouse: warehouse ?? null }),
  })
}

export function runOptimization(req: OptimizeRequest): Promise<OptimizeResponse> {
  return request('/api/optimize', {
    method: 'POST',
    headers: jsonHeaders,
    body: JSON.stringify(req),
  })
}

export function importWarehouseLayout(file: File): Promise<LayoutImportResponse> {
  const form = new FormData()
  form.append('file', file)
  return request('/api/warehouse/import', {
    method: 'POST',
    body: form,
  })
}

export function extractWarehouse(file: File): Promise<ExtractionResponse> {
  const form = new FormData()
  form.append('file', file)
  return request('/api/warehouse/extract', {
    method: 'POST',
    body: form,
  })
}
