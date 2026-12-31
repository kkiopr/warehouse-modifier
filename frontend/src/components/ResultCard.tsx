import type { OptimizeResponse, OrderRoute } from '../types'
import { describeDelta, formatNumber, formatPct } from '../format'
import WarehouseGrid from './WarehouseGrid'

function MiniRoute({ route }: { route: OrderRoute }) {
  const maxX = Math.max(1, ...route.path.map(p => p.x))
  const maxY = Math.max(1, ...route.path.map(p => p.y))
  const pad = 0.12
  const viewBox = `${-maxX * pad} ${-maxY * pad} ${maxX * (1 + 2 * pad)} ${maxY * (1 + 2 * pad)}`
  const pointRadius = Math.max(maxX, maxY) * 0.028

  return (
    <svg
      viewBox={viewBox}
      role="img"
      aria-label={`Pick route for order ${route.order_index + 1}: ${formatNumber(route.distance, 1)} distance units`}
      className="mt-2 h-28 w-full rounded-lg border border-white/10 bg-[#1f1130]/70"
      preserveAspectRatio="xMidYMid meet"
    >
      <polyline
        points={route.path.map(p => `${p.x},${p.y}`).join(' ')}
        fill="none"
        stroke="#e0bfff"
        strokeWidth="1.6"
        strokeLinejoin="round"
        strokeLinecap="round"
        vectorEffect="non-scaling-stroke"
      />
      <circle cx={0} cy={0} r={pointRadius} fill="#87e5a0" />
      {route.stops.map(stop => (
        <circle key={`${stop.pick_seq}-${stop.sku_id}`} cx={stop.x} cy={stop.y} r={pointRadius} fill="#ffd47a">
          <title>{`#${stop.pick_seq} ${stop.sku_name ?? `SKU-${stop.sku_id}`} · aisle ${stop.aisle}, depth ${stop.depth}`}</title>
        </circle>
      ))}
    </svg>
  )
}

function MetricTile({
  label,
  value,
  sub,
  tone = 'neutral',
}: {
  label: string
  value: string
  sub?: string
  tone?: 'neutral' | 'good' | 'warn'
}) {
  return (
    <div className="rounded-xl border border-white/10 bg-[#2a173d]/55 px-3 py-2.5">
      <div className="text-[10px] font-medium tracking-wide text-mist/70 uppercase">{label}</div>
      <div
        className={`mt-1 text-lg leading-tight font-semibold ${
          tone === 'good' ? 'text-emerald-200' : tone === 'warn' ? 'text-amber-100' : 'text-[#fbf7ff]'
        }`}
      >
        {value}
      </div>
      {sub && <div className="mt-0.5 text-[11px] text-mist/70">{sub}</div>}
    </div>
  )
}

export default function ResultCard({ result }: { result: OptimizeResponse }) {
  const snapshot = result.baselines.snapshot
  const forcedInit = result.baselines.forced_init
  const fullAbc = result.baselines.full_abc
  const snapshotUsable = Boolean(snapshot?.feasible && snapshot.travel !== null)
  const reference = snapshotUsable ? snapshot : forcedInit
  const referenceLabel = snapshotUsable ? 'snapshot' : 'forced-only init'
  const best = result.results.find(r => r.solver === result.best_solver) ?? result.results[0]

  const travelBefore = reference?.travel ?? null
  const travelAfter = best?.travel ?? null
  const travelChangePct =
    travelBefore && travelAfter !== null ? 100 * (travelAfter / travelBefore - 1) : null
  const proxyBefore = reference?.proxy ?? null
  const proxyAfter = best?.proxy ?? null
  const proxyChangePct =
    proxyBefore && proxyAfter !== null ? 100 * (proxyAfter / proxyBefore - 1) : null
  const travelTone = travelChangePct !== null && travelChangePct < -0.05 ? 'good' : 'neutral'

  const resolved = result.scenario_summary.resolved_deltas
  const moved = result.moved_skus
  const movedSlots = moved.map(m => m.to_slot)
  const scenarioLabel =
    resolved.length > 0
      ? resolved
          .map(
            item =>
              `${describeDelta(
                {
                  target_type: item.target_type,
                  target: item.target,
                  multiplier: item.multiplier,
                },
                result.warehouse,
              )} (${item.matched_count} SKUs)`,
          )
          .join(', ')
      : 'baseline demand (no shifts applied)'
  const summaryText =
    `${moved.length} of ${result.math.n_skus} SKUs moved within cap K=${result.math.k_eff}. ` +
    `Held-out travel ${
      travelBefore !== null && travelAfter !== null
        ? `${formatNumber(travelBefore, 0)} → ${formatNumber(travelAfter, 0)} (${formatPct(travelChangePct)} vs ${referenceLabel})`
        : formatNumber(travelAfter, 0)
    }. ` +
    `Average travel per order ${formatNumber(best?.avg_travel_per_order ?? null, 1)} ` +
    `(solver: ${result.best_solver.toUpperCase()}, ${result.math.train_orders.toLocaleString()} train / ${result.math.test_orders.toLocaleString()} held-out orders). ` +
    `Scenario: ${scenarioLabel}.`

  return (
    <div className="mt-3 w-full max-w-[700px] rounded-2xl border border-[#d5b6f8]/20 bg-[#3a2150]/55 p-4 text-sm text-[#fbf7ff] shadow-[0_16px_40px_-24px_#12091e]">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="text-xs font-semibold tracking-wide text-[#d8b2ff] uppercase">
            Slotting optimization · {result.best_solver.toUpperCase()} best
          </div>
          <div className="mt-0.5 text-base font-semibold">
            {formatNumber(moved.length)} SKUs moved within a cap of K={result.math.k_eff}
          </div>
          <div className="text-[11px] text-mist/75">
            {result.math.n_skus} SKUs · {result.math.active_slots}/{result.math.total_slots} active slots ·{' '}
            {result.math.train_orders.toLocaleString()} train / {result.math.test_orders.toLocaleString()} held-out orders
            {result.math.forced_count > 0 ? ` · ${result.math.forced_count} forced moves` : ''}
          </div>
        </div>
        <span
          className={`rounded-full border px-2.5 py-1 text-[11px] font-medium ${
            travelTone === 'good'
              ? 'border-emerald-300/35 bg-emerald-300/10 text-emerald-100'
              : 'border-white/15 bg-white/5 text-mist'
          }`}
        >
          {travelChangePct === null ? 'n/a' : `${formatPct(travelChangePct)} travel`}
        </span>
      </div>

      <div className="mt-3 rounded-xl border border-[#d5b6f8]/18 bg-[#4c2d65]/25 p-3 text-[12px] leading-relaxed text-mist/90">
        <span className="font-semibold text-[#fbf7ff]">Summary: </span>
        {summaryText}
      </div>

      <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
        <MetricTile
          label="Held-out travel"
          value={formatNumber(travelAfter, 0)}
          sub={
            travelBefore !== null
              ? `before ${formatNumber(travelBefore, 0)} · ${formatPct(travelChangePct)} vs ${referenceLabel}`
              : undefined
          }
          tone={travelTone}
        />
        <MetricTile
          label="Avg travel / order"
          value={formatNumber(best?.avg_travel_per_order ?? null, 1)}
          sub="exact comb route on held-out orders"
        />
        <MetricTile
          label="Proxy objective"
          value={formatNumber(proxyAfter, 0)}
          sub={
            proxyBefore !== null
              ? `before ${formatNumber(proxyBefore, 0)} · ${formatPct(proxyChangePct)}`
              : undefined
          }
        />
        <MetricTile
          label="Moves / cap"
          value={`${formatNumber(best?.moves ?? null, 0)} / ${result.math.k_eff}`}
          sub={`proxy Δ-error ≤ ${result.accuracy.delta_max_abs_error.toExponential(1)}`}
        />
      </div>

      <div className="mt-3 rounded-xl border border-white/10 bg-[#2a173d]/40 p-3">
        <div className="text-[10px] font-semibold tracking-wide text-mist/70 uppercase">
          Scenario demand shifts
        </div>
        {resolved.length > 0 ? (
          <div className="mt-1.5 flex flex-wrap gap-1.5">
            {resolved.map((item, index) => (
              <span
                key={index}
                className="rounded-full border border-[#d5b6f8]/25 bg-[#4c2d65]/55 px-2.5 py-1 text-[11px] text-[#f4e5ff]"
              >
                {describeDelta(
                  {
                    target_type: item.target_type,
                    target: item.target,
                    multiplier: item.multiplier,
                  },
                  result.warehouse,
                )}{' '}
                <span className="text-mist/70">· {item.matched_count} SKUs</span>
              </span>
            ))}
          </div>
        ) : (
          <p className="mt-1 text-[11px] text-mist/75">No demand deltas applied — baseline demand only.</p>
        )}
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <WarehouseGrid
          layout={result.warehouse}
          loc={snapshot?.loc ?? result.warehouse.loc0}
          frequencies={result.sku_frequencies}
          title="Before · snapshot"
          subtitle={`travel ${formatNumber(snapshot?.travel ?? null, 0)}`}
          colorMode="heat"
        />
        <WarehouseGrid
          layout={result.warehouse}
          loc={result.best_loc}
          frequencies={result.sku_frequencies}
          movedSlots={movedSlots}
          title={`After · ${result.best_solver.toUpperCase()}`}
          subtitle={`travel ${formatNumber(travelAfter, 0)}`}
          colorMode="heat"
        />
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-2">
        <div className="min-w-0">
          <div className="mb-1.5 text-[10px] font-semibold tracking-wide text-mist/70 uppercase">
            Solver results
          </div>
          <div className="thin-scroll overflow-x-auto rounded-xl border border-white/10 bg-[#2a173d]/40">
            <table className="w-full text-left text-[11px]">
              <thead className="text-mist/60">
                <tr>
                  <th className="px-2.5 py-1.5 font-medium">Solver</th>
                  <th className="px-2.5 py-1.5 font-medium">Moves</th>
                  <th className="px-2.5 py-1.5 font-medium">Travel</th>
                  <th className="px-2.5 py-1.5 font-medium">vs {referenceLabel}</th>
                  <th className="px-2.5 py-1.5 font-medium">Iters</th>
                  <th className="px-2.5 py-1.5 font-medium">Time</th>
                </tr>
              </thead>
              <tbody>
                {result.results.map(run => (
                  <tr key={run.solver} className="border-t border-white/[0.06]">
                    <td className="px-2.5 py-1.5 font-semibold">{run.solver.toUpperCase()}</td>
                    <td className="px-2.5 py-1.5">{run.moves}</td>
                    <td className="px-2.5 py-1.5">{formatNumber(run.travel, 0)}</td>
                    <td
                      className={`px-2.5 py-1.5 ${
                        (run.travel_vs_reference_pct ?? 0) < 0 ? 'text-emerald-200' : 'text-mist/80'
                      }`}
                    >
                      {formatPct(run.travel_vs_reference_pct)}
                    </td>
                    <td className="px-2.5 py-1.5">{run.iterations}</td>
                    <td className="px-2.5 py-1.5">{run.elapsed_seconds.toFixed(2)}s</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[10px] text-mist/65">
            {snapshot && (
              <span>
                Snapshot travel: {formatNumber(snapshot.feasible ? snapshot.travel : null, 0)}
                {!snapshot.feasible ? ' (infeasible)' : ''}
              </span>
            )}
            {forcedInit && <span>Forced-only init: {formatNumber(forcedInit.travel, 0)}</span>}
            {fullAbc && <span>Full ABC: {formatNumber(fullAbc.travel, 0)}</span>}
            <span>
              Proxy vs exact r ={' '}
              {result.accuracy.proxy_exact_pearson_r === null
                ? '—'
                : result.accuracy.proxy_exact_pearson_r.toFixed(3)}
            </span>
          </div>
        </div>

        <div className="min-w-0">
          <div className="mb-1.5 flex items-baseline justify-between gap-2">
            <span className="text-[10px] font-semibold tracking-wide text-mist/70 uppercase">
              Sample pick routes
            </span>
            <span className="text-[10px] text-mist/55">{result.sample_routes[0]?.strategy ?? 'comb'}</span>
          </div>
          {result.sample_routes.length === 0 ? (
            <p className="rounded-xl border border-white/10 bg-[#2a173d]/40 p-3 text-[11px] text-mist/70">
              No sample routes requested. Ask for routes or re-run with sample_routes &gt; 0.
            </p>
          ) : (
            <div className="space-y-2">
              {result.sample_routes.slice(0, 2).map((route, index) => {
                const stops = route.stops
                  .map(stop => stop.sku_name ?? `SKU-${stop.sku_id}`)
                  .join(' → ')
                return (
                  <div key={route.order_index} className="rounded-xl border border-white/10 bg-[#2a173d]/40 p-2.5">
                    <div className="flex items-baseline justify-between gap-2 text-[11px]">
                      <span className="font-semibold text-[#fbf7ff]">
                        Order {route.order_index + 1} · {route.stops.length} stops
                      </span>
                      <span className="text-mist/70">distance {formatNumber(route.distance, 1)}</span>
                    </div>
                    <div className="mt-1 truncate text-[11px] text-mist/75" title={stops}>
                      {stops || 'No picks (empty order)'}
                    </div>
                    {index === 0 && route.stops.length > 0 && <MiniRoute route={route} />}
                  </div>
                )
              })}
            </div>
          )}
        </div>
      </div>

      <div className="mt-4">
        <div className="mb-1.5 flex items-baseline justify-between gap-2">
          <span className="text-[10px] font-semibold tracking-wide text-mist/70 uppercase">
            Moved SKUs
          </span>
          <span className="text-[10px] text-mist/55">
            {moved.length > 8 ? `showing top 8 by demand of ${moved.length}` : `${moved.length} total`}
          </span>
        </div>
        {moved.length === 0 ? (
          <p className="rounded-xl border border-white/10 bg-[#2a173d]/40 p-3 text-[11px] text-mist/70">
            No SKUs moved. K may be 0 or the snapshot is already a good fit.
          </p>
        ) : (
          <div className="thin-scroll overflow-x-auto rounded-xl border border-white/10 bg-[#2a173d]/40">
            <table className="w-full text-left text-[11px]">
              <thead className="text-mist/60">
                <tr>
                  <th className="px-2.5 py-1.5 font-medium">SKU</th>
                  <th className="px-2.5 py-1.5 font-medium">Cat</th>
                  <th className="px-2.5 py-1.5 font-medium">Demand</th>
                  <th className="px-2.5 py-1.5 font-medium">From</th>
                  <th className="px-2.5 py-1.5 font-medium">To</th>
                  <th className="px-2.5 py-1.5 font-medium">Δ distance-to-depot</th>
                </tr>
              </thead>
              <tbody>
                {moved.slice(0, 8).map(move => (
                  <tr key={move.sku_id} className="border-t border-white/[0.06]">
                    <td className="px-2.5 py-1.5">
                      <span className="font-semibold">{move.sku_name ?? `SKU-${move.sku_id}`}</span>{' '}
                      <span className="text-mist/55">#{move.sku_id}</span>
                    </td>
                    <td className="px-2.5 py-1.5">{move.sku_category}</td>
                    <td className="px-2.5 py-1.5">{formatNumber(move.frequency, 1)}</td>
                    <td className="px-2.5 py-1.5">
                      {move.from_active
                        ? `fa${move.from_aisle}·d${move.from_depth}`
                        : 'inactive/removed'}
                    </td>
                    <td className="px-2.5 py-1.5">
                      {move.forced ? 'forced → ' : ''}a{move.to_aisle}·d{move.to_depth}
                    </td>
                    <td
                      className={`px-2.5 py-1.5 ${
                        move.d0_change < 0 ? 'text-emerald-200' : move.d0_change > 0 ? 'text-amber-100' : ''
                      }`}
                    >
                      {move.d0_change > 0 ? '+' : ''}
                      {move.d0_change.toFixed(2)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      <details className="mt-3 text-[11px] text-mist/70">
        <summary className="cursor-pointer select-none font-medium text-mist/80 hover:text-[#fbf7ff]">
          Math & constraints
        </summary>
        <div className="mt-2 space-y-1.5 rounded-xl border border-white/10 bg-[#2a173d]/35 p-3 leading-relaxed">
          <p>
            <span className="text-[#fbf7ff]/85">Proxy:</span> {result.math.proxy_formula}
          </p>
          <p>
            <span className="text-[#fbf7ff]/85">Exact travel:</span> {result.math.exact_travel_formula}
          </p>
          <p>
            <span className="text-[#fbf7ff]/85">Constraint:</span> {result.math.move_constraint}
          </p>
          <p>
            pitch={result.math.pitch} · λ={result.math.lam} · K={result.math.k} · forced={result.math.forced_count} ·
            K_eff={result.math.k_eff} · SKUs={result.math.n_skus} · active={result.math.active_slots}/
            {result.math.total_slots}
          </p>
        </div>
      </details>
    </div>
  )
}
