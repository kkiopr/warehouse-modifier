import type { ExtractionResponse } from '../types'
import { layoutSummary } from '../format'
import WarehouseGrid from './WarehouseGrid'

export default function LayoutCard({ extraction }: { extraction: ExtractionResponse }) {
  const { layout } = extraction
  const confidencePct = Math.round(extraction.confidence * 100)

  return (
    <div className="mt-3 w-full max-w-[660px] rounded-2xl border border-[#d5b6f8]/20 bg-[#3a2150]/55 p-4 text-sm text-[#fbf7ff] shadow-[0_16px_40px_-24px_#12091e]">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="text-xs font-semibold tracking-wide text-[#d8b2ff] uppercase">
            Extracted WMS layout
          </div>
          <div className="mt-0.5 text-base font-semibold">{layout.name ?? 'Uploaded screenshot'}</div>
          <div className="text-xs text-mist/80">{layoutSummary(layout)}</div>
        </div>
        <div className="flex flex-col items-end gap-1">
          <span
            className={`rounded-full border px-2.5 py-1 text-[11px] font-medium ${
              extraction.needs_review
                ? 'border-amber-300/35 bg-amber-300/10 text-amber-100'
                : 'border-emerald-300/35 bg-emerald-300/10 text-emerald-100'
            }`}
          >
            {extraction.needs_review ? 'Needs review' : 'Looks good'} · {confidencePct}% confident
          </span>
          <span className="text-[10px] text-mist/60">
            {extraction.provider} / {extraction.model}
          </span>
        </div>
      </div>

      <WarehouseGrid
        layout={layout}
        loc={layout.loc0}
        title="Extracted snapshot"
        subtitle={`${layout.n_aisles} aisles × ${layout.slots_per_aisle} depths`}
        colorMode="category"
      />

      {extraction.notes && (
        <p className="mt-3 text-xs leading-relaxed text-mist/85">
          <span className="font-semibold text-[#fbf7ff]/90">Model notes: </span>
          {extraction.notes}
        </p>
      )}

      {extraction.warnings.length > 0 && (
        <ul className="mt-2 space-y-1 rounded-lg border border-amber-200/20 bg-amber-200/[0.06] p-2.5 text-[11px] leading-relaxed text-amber-50/90">
          {extraction.warnings.map((warning, index) => (
            <li key={index}>• {warning}</li>
          ))}
        </ul>
      )}

      <p className="mt-3 text-[11px] leading-relaxed text-mist/70">
        {extraction.needs_review
          ? 'Check the grid and SKU labels before trusting the optimization. You can still test a demand shift now; the layout is loaded in this workspace.'
          : 'Layout loaded in this workspace. Describe a demand shift to optimize it.'}
      </p>
    </div>
  )
}
