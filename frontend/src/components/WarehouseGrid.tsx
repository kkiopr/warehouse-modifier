import type { WarehouseLayout } from '../types'

type Props = {
  layout: WarehouseLayout
  loc: number[]
  frequencies?: number[] | null
  movedSlots?: number[] | Set<number>
  title: string
  subtitle?: string
  colorMode?: 'heat' | 'category' | 'uniform'
}

function rankHeat(frequencies: number[]): number[] {
  const n = frequencies.length
  if (n === 0) return []
  const indexed = frequencies.map((value, index) => ({ value, index }))
  indexed.sort((a, b) => a.value - b.value || a.index - b.index)
  const heat = new Array<number>(n).fill(0)
  const denom = Math.max(1, n - 1)
  indexed.forEach((item, rank) => {
    heat[item.index] = n <= 1 ? 1 : rank / denom
  })
  return heat
}

function formatFreq(value: number): string {
  if (value >= 100) return value.toFixed(0)
  if (value >= 10) return value.toFixed(1)
  return value.toFixed(2)
}

export default function WarehouseGrid({
  layout,
  loc,
  frequencies = null,
  movedSlots,
  title,
  subtitle,
  colorMode = frequencies ? 'heat' : 'category',
}: Props) {
  const nSlots = layout.n_aisles * layout.slots_per_aisle
  const occ = new Array<number>(nSlots).fill(-1)
  loc.forEach((slot, sku) => {
    if (slot >= 0 && slot < nSlots) occ[slot] = sku
  })

  const activeSet = layout.active_slots ? new Set(layout.active_slots) : null
  const movedSet =
    movedSlots instanceof Set ? movedSlots : new Set<number>(movedSlots ?? [])
  const heat = colorMode === 'heat' && frequencies ? rankHeat(frequencies) : null
  const depths = Array.from({ length: layout.slots_per_aisle }, (_, i) => layout.slots_per_aisle - i)

  return (
    <div className="min-w-0">
      <div className="mb-1.5 flex items-baseline justify-between gap-2">
        <span className="text-xs font-semibold tracking-wide text-[#fbf7ff]/90 uppercase">{title}</span>
        {subtitle && <span className="text-[11px] text-mist/70">{subtitle}</span>}
      </div>

      <div className="thin-scroll max-h-[340px] overflow-auto rounded-lg border border-white/10 bg-[#1f1130]/60 p-2">
        <div
          aria-label={`${title} warehouse grid: ${layout.n_aisles} aisles by ${layout.slots_per_aisle} slots`}
          className="grid gap-[2px]"
          style={{
            gridTemplateColumns: `repeat(${layout.n_aisles}, minmax(0, 1fr))`,
            gridAutoRows: '8px',
          }}
        >
          {depths.map(depth =>
            Array.from({ length: layout.n_aisles }, (_, aisle) => {
              const slot = aisle * layout.slots_per_aisle + (depth - 1)
              const active = activeSet ? activeSet.has(slot) : true
              const sku = active ? occ[slot] : -1
              if (!active) {
                return (
                  <div
                    key={slot}
                    title={`Aisle ${aisle} (index ${aisle}), depth ${depth} — inactive slot`}
                    className="rounded-[2px] border border-white/[0.03] bg-[repeating-linear-gradient(135deg,rgba(255,255,255,0.05),rgba(255,255,255,0.05)_1px,transparent_1px,transparent_4px)]"
                  />
                )
              }
              if (sku < 0) {
                return (
                  <div
                    key={slot}
                    title={`Aisle ${aisle} (index ${aisle}), depth ${depth} — empty`}
                    className="rounded-[2px] bg-white/[0.035]"
                  />
                )
              }
              const info = layout.sku_catalog[sku]
              let background: string
              if (colorMode === 'heat' && heat) {
                const h = heat[sku] ?? 0
                background = `rgba(224, 185, 255, ${(0.18 + 0.72 * h).toFixed(3)})`
              } else if (colorMode === 'category' && info) {
                const hue = (info.category * 53 + 265) % 360
                background = `hsl(${hue} 62% 58% / 0.78)`
              } else {
                background = 'rgba(216, 178, 255, 0.65)'
              }
              const moved = movedSet.has(slot)
              const frequencyText =
                frequencies && frequencies[sku] !== undefined
                  ? ` · relative demand ${formatFreq(frequencies[sku])}`
                  : ''
              const label = `${info?.name ?? `SKU-${sku}`} (id ${sku}, category ${info?.category ?? 0}) · aisle ${aisle} (index ${aisle}), depth ${depth}${frequencyText}${moved ? ' · moved here' : ''}`
              return (
                <div
                  key={slot}
                  title={label}
                  className="relative rounded-[2px]"
                  style={{
                    background,
                    boxShadow: moved
                      ? '0 0 0 1.5px rgba(255, 224, 130, 0.98), 0 0 6px rgba(255, 224, 130, 0.65)'
                      : undefined,
                    zIndex: moved ? 1 : undefined,
                  }}
                />
              )
            }),
          )}
        </div>
      </div>

      <div className="mt-1.5 flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-[10px] text-mist/65">
        <span>
          aisle 0 → {layout.n_aisles - 1} · depth {layout.slots_per_aisle} (top) → 1 (front, bottom)
        </span>
        <span className="inline-flex items-center gap-2">
          {colorMode === 'heat' && (
            <span className="inline-flex items-center gap-1">
              low
              <span className="inline-block h-1.5 w-12 rounded-full bg-gradient-to-r from-[#e0b9ff]/20 to-[#e0b9ff]" />
              high demand
            </span>
          )}
          {colorMode === 'category' && <span>coloured by SKU category</span>}
          {movedSet.size > 0 && (
            <span className="inline-flex items-center gap-1">
              <span className="inline-block size-2 rounded-[2px] shadow-[0_0_0_1.5px_rgba(255,224,130,0.98)]" />
              moved
            </span>
          )}
        </span>
      </div>
    </div>
  )
}
