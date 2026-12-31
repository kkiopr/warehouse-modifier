import type { LayoutImportResponse } from '../types'
import { layoutSummary } from '../format'
import WarehouseGrid from './WarehouseGrid'

function SummaryTile({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border border-white/10 bg-[#2a173d]/50 px-2.5 py-2">
      <div className="text-[10px] font-medium tracking-wide text-mist/65 uppercase">{label}</div>
      <div className="mt-0.5 text-sm font-semibold text-[#fbf7ff]">{value}</div>
    </div>
  )
}

export default function LayoutCard({ report }: { report: LayoutImportResponse }) {
  const { layout, summary } = report
  const formatLabel = report.format.toUpperCase()
  const warningCount = report.warnings.length

  return (
    <div className="mt-3 w-full max-w-[660px] rounded-2xl border border-[#d5b6f8]/20 bg-[#3a2150]/55 p-4 text-sm text-[#fbf7ff] shadow-[0_16px_40px_-24px_#12091e]">
      <div className="mb-3 flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="text-xs font-semibold tracking-wide text-[#d8b2ff] uppercase">
            Imported WMS layout · {formatLabel}
          </div>
          <div className="mt-0.5 text-base font-semibold">{layout.name ?? 'Uploaded layout export'}</div>
          <div className="text-xs text-mist/80">{layoutSummary(layout)}</div>
        </div>
        <div className="flex flex-col items-end gap-1">
          <span
            className={`rounded-full border px-2.5 py-1 text-[11px] font-medium ${
              warningCount
                ? 'border-amber-300/35 bg-amber-300/10 text-amber-100'
                : 'border-emerald-300/35 bg-emerald-300/10 text-emerald-100'
            }`}
          >
            {warningCount
              ? `Check import · ${warningCount} warning${warningCount === 1 ? '' : 's'}`
              : 'Imported · clean'}
          </span>
          <span className="text-[10px] text-mist/60">{formatLabel} file</span>
        </div>
      </div>

      <div className="mb-3 rounded-xl border border-white/10 bg-[#2a173d]/40 p-3">
        <div className="text-[10px] font-semibold tracking-wide text-mist/70 uppercase">
          Reading summary
        </div>
        <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-3">
          <SummaryTile
            label="Grid"
            value={`${summary.n_aisles} aisles × ${summary.slots_per_aisle} depths`}
          />
          <SummaryTile label="Total slots" value={summary.total_slots.toLocaleString()} />
          <SummaryTile
            label="Active slots"
            value={`${summary.active_slots.toLocaleString()}${
              summary.inactive_slots ? ` (−${summary.inactive_slots.toLocaleString()})` : ''
            }`}
          />
          <SummaryTile
            label="Occupied slots"
            value={`${summary.occupied_slots.toLocaleString()} · ${Math.round(summary.fill_rate_pct)}% fill`}
          />
          <SummaryTile
            label="Unique SKU labels"
            value={summary.unique_sku_labels.toLocaleString()}
          />
          <SummaryTile label="Categories" value={summary.categories_used.toLocaleString()} />
        </div>
        <p className="mt-2 text-[11px] leading-relaxed text-mist/70">
          Categories are inferred from SKU labels when the file has no category column; demand shifts and
          travel math are generated from this layout.
        </p>
      </div>

      <WarehouseGrid
        layout={layout}
        loc={layout.loc0}
        title="Imported snapshot"
        subtitle={`${layout.n_aisles} aisles × ${layout.slots_per_aisle} depths`}
        colorMode="category"
      />

      {report.notes && (
        <p className="mt-3 text-xs leading-relaxed text-mist/85">
          <span className="font-semibold text-[#fbf7ff]/90">Import notes: </span>
          {report.notes}
        </p>
      )}

      {report.warnings.length > 0 && (
        <ul className="mt-2 space-y-1 rounded-lg border border-amber-200/20 bg-amber-200/[0.06] p-2.5 text-[11px] leading-relaxed text-amber-50/90">
          {report.warnings.map((warning, index) => (
            <li key={index}>• {warning}</li>
          ))}
        </ul>
      )}

      <p className="mt-3 text-[11px] leading-relaxed text-mist/70">
        {warningCount
          ? 'Review the import warnings before trusting the optimization. Baseline math runs next; describe a demand shift to rerun.'
          : 'Layout loaded in this workspace. Baseline math runs next; describe a demand shift to rerun with different demand.'}
      </p>
    </div>
  )
}
