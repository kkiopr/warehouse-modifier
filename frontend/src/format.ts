import type { DemandDelta, LayoutImportResponse, WarehouseLayout } from './types'

export function formatNumber(value: number | null | undefined, digits = 0): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  return new Intl.NumberFormat('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value)
}

export function formatPct(value: number | null | undefined, digits = 1): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  const sign = value > 0 ? '+' : ''
  return `${sign}${value.toFixed(digits)}%`
}

export function formatMultiplier(multiplier: number): string {
  return Number.isInteger(multiplier) ? String(multiplier) : String(Number(multiplier.toFixed(3)))
}

export function describeDelta(delta: DemandDelta, layout?: WarehouseLayout | null): string {
  const mult = `×${formatMultiplier(delta.multiplier)}`
  if (delta.target_type === 'all') return `All SKUs ${mult}`
  if (delta.target_type === 'category') return `Category ${delta.target} ${mult}`
  const sku =
    layout && typeof delta.target === 'number' ? layout.sku_catalog[delta.target] : null
  if (sku) return `${sku.name ?? `SKU-${sku.id}`} (SKU ${sku.id}) ${mult}`
  return `SKU ${delta.target} ${mult}`
}

export function activeSlotCount(layout: WarehouseLayout): number {
  return layout.active_slots === null
    ? layout.n_aisles * layout.slots_per_aisle
    : layout.active_slots.length
}

export function layoutSummary(layout: WarehouseLayout): string {
  return `${layout.n_aisles}×${layout.slots_per_aisle} slots · ${layout.sku_catalog.length} SKUs · ${activeSlotCount(layout)} active`
}

export function layoutImportSummaryText(report: LayoutImportResponse): string {
  const s = report.summary
  const warnings = report.warnings.length
    ? `${report.warnings.length} warning${report.warnings.length === 1 ? '' : 's'}`
    : 'no warnings'
  return (
    `${s.n_aisles} aisles × ${s.slots_per_aisle} depths, ` +
    `${s.occupied_slots}/${s.active_slots} active slots occupied (${formatNumber(s.fill_rate_pct, 0)}% fill), ` +
    `${s.unique_sku_labels} unique SKU label${s.unique_sku_labels === 1 ? '' : 's'} across ` +
    `${s.categories_used} categor${s.categories_used === 1 ? 'y' : 'ies'} (${warnings})`
  )
}
