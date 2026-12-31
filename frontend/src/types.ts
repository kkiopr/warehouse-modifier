// API contracts mirror backend/app/schemas.py

export type DemandDelta = {
  target_type: 'sku' | 'category' | 'all'
  target: number | string | null
  multiplier: number
}

export type SkuInfo = {
  id: number
  name: string | null
  category: number
}

export type WarehouseLayout = {
  name: string | null
  layout_type: 'comb' | 'custom'
  n_aisles: number
  slots_per_aisle: number
  pitch: number
  active_slots: number[] | null
  loc0: number[]
  sku_catalog: SkuInfo[]
}

export type SyntheticLayoutRequest = {
  n_aisles?: number
  slots_per_aisle?: number
  n_skus?: number
  n_cats?: number
  pitch?: number
  seed?: number
  base_orders?: number
  capacity_down?: number
  name?: string | null
}

export type ScenarioSpec = {
  text?: string | null
  demand_deltas: DemandDelta[]
  n_orders?: number
  seed?: number
  test_seed?: number | null
  mean_size?: number
  p_cat?: number
}

export type OptimizeRequest = {
  warehouse: WarehouseLayout
  scenario?: ScenarioSpec
  K?: number
  time_limit?: number
  seed?: number
  lam?: number
  solvers?: ('vns' | 'alns')[]
  sample_routes?: number
}

export type LayoutMetrics = {
  label: string
  feasible: boolean
  valid: boolean
  moves: number
  proxy: number | null
  depot_term: number | null
  copick_term: number | null
  proxy_improvement_pct: number | null
  travel: number | null
  travel_vs_reference_pct: number | null
  avg_travel_per_order: number | null
  loc: number[] | null
}

export type SolverResult = LayoutMetrics & {
  solver: string
  k_eff: number
  iterations: number
  elapsed_seconds: number
  extra: Record<string, unknown>
}

export type MoveDetail = {
  sku_id: number
  sku_name: string | null
  sku_category: number
  frequency: number
  from_slot: number
  to_slot: number
  from_aisle: number | null
  from_depth: number | null
  to_aisle: number
  to_depth: number
  from_active: boolean
  d0_change: number
  forced: boolean
}

export type PathPoint = { x: number; y: number }

export type RouteStop = {
  pick_seq: number
  sku_id: number
  sku_name: string | null
  slot: number
  aisle: number
  depth: number
  x: number
  y: number
}

export type OrderRoute = {
  order_index: number
  skus: number[]
  stops: RouteStop[]
  path: PathPoint[]
  distance: number
  strategy: string
}

export type ResolvedDelta = {
  target_type: 'sku' | 'category' | 'all'
  target: number | string | null
  multiplier: number
  matched_sku_ids: number[]
  matched_count: number
}

export type ScenarioSummary = {
  resolved_deltas: ResolvedDelta[]
  sku_multipliers: number[]
  train_orders: number
  test_orders: number
  train_seed: number
  test_seed: number
  mean_size: number
  p_cat: number
  text: string | null
}

export type MathInfo = {
  proxy_formula: string
  exact_travel_formula: string
  move_constraint: string
  pitch: number
  lam: number
  k: number
  forced_count: number
  k_eff: number
  active_slots: number
  total_slots: number
  n_skus: number
  train_orders: number
  test_orders: number
}

export type AccuracyInfo = {
  delta_max_abs_error: number
  proxy_exact_pearson_r: number | null
  proxy_layouts_evaluated: number
}

export type OptimizeResponse = {
  warehouse: WarehouseLayout
  scenario: ScenarioSpec
  scenario_summary: ScenarioSummary
  math: MathInfo
  sku_frequencies: number[]
  baselines: Record<string, LayoutMetrics>
  results: SolverResult[]
  best_solver: string
  best_loc: number[]
  moved_skus: MoveDetail[]
  accuracy: AccuracyInfo
  sample_routes: OrderRoute[]
  solver_notes: string
}

export type ExtractionSummary = {
  n_aisles: number
  slots_per_aisle: number
  total_slots: number
  active_slots: number
  inactive_slots: number
  occupied_slots: number
  fill_rate_pct: number
  unique_sku_labels: number
  categories_used: number
  warnings_count: number
}

export type ExtractionResponse = {
  layout: WarehouseLayout
  summary: ExtractionSummary
  provider: string
  model: string
  confidence: number
  needs_review: boolean
  notes: string
  warnings: string[]
  raw_text: string | null
}

export type LayoutImportResponse = {
  layout: WarehouseLayout
  summary: ExtractionSummary
  format: 'csv' | 'json'
  notes: string
  warnings: string[]
}

export type SettingsInfo = {
  vision_provider: string
  vision_configured: boolean
  vision_model: string | null
  vision_api_base: string | null
  [key: string]: unknown
}

export type ScenarioParseResponse = {
  text: string
  demand_deltas: DemandDelta[]
  unresolved: string[]
  note: string
}
