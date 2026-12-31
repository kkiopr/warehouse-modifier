"""Pydantic schemas / API data contracts for the warehouse modifier backend."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


# --------------------------------------------------------------------------- layout
MAX_SKUS = 5000
MAX_SLOTS = 100_000


class SkuInfo(BaseModel):
    id: int = Field(ge=0)
    name: str | None = Field(default=None, max_length=200)
    category: int = Field(default=0, ge=0)


class WarehouseLayout(BaseModel):
    """Digital representation of a warehouse slotting layout (frontend-editable)."""

    name: str | None = Field(default=None, max_length=200)
    layout_type: Literal["comb", "custom"] = "comb"
    n_aisles: int = Field(gt=0, le=200)
    slots_per_aisle: int = Field(gt=0, le=500)
    pitch: float = Field(default=3.0, gt=0, le=1000)
    # None means all slots are active.
    active_slots: list[int] | None = Field(default=None, max_length=MAX_SLOTS)
    # loc0[i] is the slot occupied by SKU i in the current/snapshot layout.
    loc0: list[int] = Field(default_factory=list, max_length=MAX_SKUS)
    sku_catalog: list[SkuInfo] = Field(default_factory=list, max_length=MAX_SKUS)

    @field_validator("active_slots")
    @classmethod
    def _validate_active_slots(cls, v: list[int] | None) -> list[int] | None:
        if v is None:
            return None
        if len(set(v)) != len(v):
            raise ValueError("active_slots must not contain duplicates")
        return v

    @model_validator(mode="after")
    def _validate_consistency(self) -> "WarehouseLayout":
        n_slots = self.n_aisles * self.slots_per_aisle
        if self.active_slots is not None:
            if not self.active_slots:
                raise ValueError("active_slots must not be empty")
            for s in self.active_slots:
                if not 0 <= s < n_slots:
                    raise ValueError(f"active slot {s} out of range 0..{n_slots - 1}")
        if len(self.sku_catalog) != len(self.loc0):
            raise ValueError("sku_catalog and loc0 must have the same length")
        if len(set(self.loc0)) != len(self.loc0):
            raise ValueError("loc0 must assign each SKU a unique slot")
        for slot in self.loc0:
            if not 0 <= slot < n_slots:
                raise ValueError(f"loc0 slot {slot} out of range 0..{n_slots - 1}")
        for idx, sku in enumerate(self.sku_catalog):
            if sku.id != idx:
                raise ValueError(f"sku_catalog ids must be sequential from 0; got {sku.id} at index {idx}")
        return self

    @property
    def n_slots(self) -> int:
        return self.n_aisles * self.slots_per_aisle

    @property
    def n_skus(self) -> int:
        return len(self.loc0)


class SyntheticLayoutRequest(BaseModel):
    n_aisles: int = Field(default=16, gt=0, le=100)
    slots_per_aisle: int = Field(default=25, gt=0, le=200)
    n_skus: int = Field(default=300, gt=0)
    n_cats: int = Field(default=8, gt=0)
    pitch: float = Field(default=3.0, gt=0)
    seed: int = 0
    base_orders: int = Field(default=4000, gt=0, le=100_000)
    capacity_down: int = Field(default=0, ge=0, description="remove the last N aisles")
    name: str | None = "synthetic"


# --------------------------------------------------------------------------- scenario
class DemandDelta(BaseModel):
    """Multiplicative demand change for a SKU, category, or all SKUs."""

    target_type: Literal["sku", "category", "all"] = "sku"
    target: int | str | None = None
    multiplier: float = Field(gt=0)

    @model_validator(mode="after")
    def _validate_target(self) -> "DemandDelta":
        if self.target_type in ("sku", "category") and self.target is None:
            raise ValueError(f"target is required when target_type={self.target_type!r}")
        return self


class ScenarioSpec(BaseModel):
    text: str | None = Field(default=None, max_length=4000)
    demand_deltas: list[DemandDelta] = Field(default_factory=list, max_length=200)
    n_orders: int = Field(default=4000, gt=0, le=100_000)
    seed: int = 10
    test_seed: int | None = None
    mean_size: float = Field(default=4.0, gt=0, le=10_000)
    p_cat: float = Field(default=0.6, ge=0, le=1)


class ScenarioParseRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    warehouse: WarehouseLayout | None = None


class ScenarioParseResponse(BaseModel):
    text: str
    demand_deltas: list[DemandDelta] = Field(default_factory=list)
    unresolved: list[str] = Field(default_factory=list)
    note: str = (
        "Parsed with simple deterministic rules (e.g. 'categories 0 and 1 x3', "
        "'SKU-012 x2', 'all SKUs x1.2'). Confirm the structured deltas in the UI."
    )


# --------------------------------------------------------------------------- optimize
class OptimizeRequest(BaseModel):
    warehouse: WarehouseLayout
    scenario: ScenarioSpec = Field(default_factory=ScenarioSpec)
    K: int = Field(default=60, ge=0, le=100_000)
    time_limit: float = Field(default=2.0, gt=0, le=60.0)
    seed: int = 0
    lam: float = Field(default=0.3, ge=0)
    solvers: list[Literal["vns", "alns"]] = Field(default_factory=lambda: ["vns", "alns"])
    sample_routes: int = Field(default=5, ge=0, le=100)

    @field_validator("solvers")
    @classmethod
    def _validate_solvers(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("at least one solver must be requested")
        return list(dict.fromkeys(v))

    @field_validator("warehouse")
    @classmethod
    def _validate_sku_limit(cls, v: WarehouseLayout) -> WarehouseLayout:
        if len(v.sku_catalog) > MAX_SKUS:
            raise ValueError(f"layout has too many SKUs (max {MAX_SKUS})")
        if v.n_aisles * v.slots_per_aisle > MAX_SLOTS:
            raise ValueError(f"layout has too many slots (max {MAX_SLOTS})")
        return v


class LayoutMetrics(BaseModel):
    label: str
    feasible: bool
    valid: bool
    moves: int
    proxy: float | None = None
    depot_term: float | None = None
    copick_term: float | None = None
    proxy_improvement_pct: float | None = None
    travel: float | None = None
    travel_vs_reference_pct: float | None = None
    avg_travel_per_order: float | None = None
    loc: list[int] | None = None


class SolverResult(LayoutMetrics):
    solver: str
    k_eff: int
    iterations: int
    elapsed_seconds: float
    extra: dict[str, Any] = Field(default_factory=dict)


class MoveDetail(BaseModel):
    sku_id: int
    sku_name: str | None = None
    sku_category: int = 0
    frequency: float
    from_slot: int
    to_slot: int
    from_aisle: int | None = None
    from_depth: int | None = None
    to_aisle: int
    to_depth: int
    from_active: bool
    d0_change: float
    forced: bool = False


class PathPoint(BaseModel):
    x: float
    y: float


class RouteStop(BaseModel):
    pick_seq: int
    sku_id: int
    sku_name: str | None = None
    slot: int
    aisle: int
    depth: int
    x: float
    y: float


class OrderRoute(BaseModel):
    order_index: int
    skus: list[int]
    stops: list[RouteStop]
    path: list[PathPoint]
    distance: float
    strategy: str = "comb_optimal_front_cross_aisle"


class AccuracyInfo(BaseModel):
    delta_max_abs_error: float
    proxy_exact_pearson_r: float | None
    proxy_layouts_evaluated: int


class MathInfo(BaseModel):
    proxy_formula: str = "F(loc) = 2 * sum_i f_i * d0[loc_i] + (lam/2) * sum_{i,j} A_ij * D[loc_i, loc_j]"
    exact_travel_formula: str = (
        "T(loc) = 2 * sum_orders sum_aisles max_depth + 2 * pitch * sum_orders far_aisle"
    )
    move_constraint: str = "moves(loc) = |{i : loc_i != loc0_i}| <= K_eff = max(K, forced_count)"
    pitch: float
    lam: float
    k: int
    forced_count: int
    k_eff: int
    active_slots: int
    total_slots: int
    n_skus: int
    train_orders: int
    test_orders: int


class OptimizeResponse(BaseModel):
    warehouse: WarehouseLayout
    scenario: ScenarioSpec
    scenario_summary: dict[str, Any]
    math: MathInfo
    sku_frequencies: list[float]
    baselines: dict[str, LayoutMetrics]
    results: list[SolverResult]
    best_solver: str
    best_loc: list[int]
    moved_skus: list[MoveDetail]
    accuracy: AccuracyInfo
    sample_routes: list[OrderRoute] = Field(default_factory=list)
    solver_notes: str = (
        "Proxy/layout validity and exact held-out travel are computed by the same service "
        "used by the terminal dashboard."
    )


# --------------------------------------------------------------------------- routes
class RouteRequest(BaseModel):
    warehouse: WarehouseLayout
    loc: list[int] | None = Field(default=None, max_length=MAX_SKUS)
    orders: list[list[int]] = Field(max_length=500)

    @field_validator("orders")
    @classmethod
    def _validate_orders(cls, v: list[list[int]]) -> list[list[int]]:
        if any(len(order) > 500 for order in v):
            raise ValueError("each order may contain at most 500 SKUs")
        return [list(o) for o in v]


class RouteResponse(BaseModel):
    routes: list[OrderRoute]
    total_distance: float
    strategy: str = "comb_optimal_front_cross_aisle"


# --------------------------------------------------------------------------- screenshot extraction
class ExtractedOccupiedSlot(BaseModel):
    aisle: int = Field(ge=0)
    depth: int = Field(ge=1)
    sku: str | int | None = None


class VisionExtractionPayload(BaseModel):
    """Strict JSON contract returned by the vision provider for a WMS screenshot."""

    n_aisles: int = Field(gt=0, le=200)
    slots_per_aisle: int = Field(gt=0, le=500)
    pitch: float = Field(default=3.0, gt=0, le=1000)
    layout_type: Literal["comb", "custom"] = "comb"
    is_warehouse_layout: bool = True
    inactive_slots: list[int] = Field(default_factory=list, max_length=MAX_SLOTS)
    occupied_slots: list[ExtractedOccupiedSlot] = Field(
        default_factory=list, max_length=MAX_SKUS
    )
    notes: str = Field(default="", max_length=4000)
    confidence: float = Field(default=0.0, ge=0, le=1)
    needs_review: bool = True


class ExtractionSummary(BaseModel):
    n_aisles: int
    slots_per_aisle: int
    total_slots: int
    active_slots: int
    inactive_slots: int
    occupied_slots: int
    fill_rate_pct: float
    unique_sku_labels: int
    categories_used: int
    warnings_count: int


class ExtractionResponse(BaseModel):
    layout: WarehouseLayout
    summary: ExtractionSummary
    provider: str
    model: str
    confidence: float
    needs_review: bool
    notes: str
    warnings: list[str] = Field(default_factory=list)
    raw_text: str | None = None


class LayoutImportResponse(BaseModel):
    layout: WarehouseLayout
    summary: ExtractionSummary
    format: Literal["csv", "json"]
    notes: str = ""
    warnings: list[str] = Field(default_factory=list)


class SettingsInfo(BaseModel):
    model_config = ConfigDict(extra="allow")

    vision_provider: str
    vision_configured: bool
    vision_model: str | None = None
    vision_api_base: str | None = None
