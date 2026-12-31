"""Layout conversion and synthetic layout generation."""
from __future__ import annotations

import numpy as np

from algorithms import Catalog, Warehouse, abc_snapshot
from backend.app.schemas import SkuInfo, SyntheticLayoutRequest, WarehouseLayout


def warehouse_from_layout(layout: WarehouseLayout) -> Warehouse:
    wh = Warehouse(layout.n_aisles, layout.slots_per_aisle, layout.pitch)
    if layout.active_slots is not None:
        active = np.zeros(wh.n_slots, dtype=bool)
        active[np.asarray(layout.active_slots, dtype=int)] = True
        wh.active = active
    return wh


def synthetic_layout(req: SyntheticLayoutRequest) -> WarehouseLayout:
    wh_full = Warehouse(req.n_aisles, req.slots_per_aisle, req.pitch)
    if req.n_skus > wh_full.n_slots:
        raise ValueError(
            f"n_skus ({req.n_skus}) cannot exceed total slots ({wh_full.n_slots})"
        )
    if req.capacity_down >= req.n_aisles:
        raise ValueError("capacity_down must be less than n_aisles")
    if req.n_skus > wh_full.n_slots - req.capacity_down * req.slots_per_aisle:
        raise ValueError("n_skus does not fit in the remaining active slots after capacity_down")

    cat = Catalog(req.n_skus, req.n_cats, seed=req.seed)
    base = cat.orders(req.base_orders, seed=req.seed + 1)
    loc0 = abc_snapshot(wh_full, base.f, seed=req.seed)

    active_slots: list[int] | None = None
    if req.capacity_down > 0:
        wh_active = wh_full.with_inactive(wh_full.last_aisles_mask(req.capacity_down))
        active_slots = np.where(wh_active.active)[0].tolist()

    sku_catalog = [
        SkuInfo(id=i, name=f"SKU-{i:03d}", category=int(cat.cat[i]))
        for i in range(req.n_skus)
    ]
    return WarehouseLayout(
        name=req.name,
        layout_type="comb",
        n_aisles=req.n_aisles,
        slots_per_aisle=req.slots_per_aisle,
        pitch=req.pitch,
        active_slots=active_slots,
        loc0=[int(s) for s in loc0],
        sku_catalog=sku_catalog,
    )
