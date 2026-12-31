"""Normalize a vision extraction payload into a frontend-editable WarehouseLayout."""
from __future__ import annotations

import zlib

from backend.app.schemas import (
    ExtractionSummary,
    SkuInfo,
    VisionExtractionPayload,
    WarehouseLayout,
)


def extraction_summary(layout: WarehouseLayout, warnings: list[str]) -> ExtractionSummary:
    total_slots = layout.n_slots
    active_slots = (
        total_slots if layout.active_slots is None else len(layout.active_slots)
    )
    occupied_slots = len(layout.loc0)
    labels = {
        (sku.name or "").strip().lower()
        for sku in layout.sku_catalog
        if (sku.name or "").strip()
    }
    categories = {sku.category for sku in layout.sku_catalog}
    return ExtractionSummary(
        n_aisles=layout.n_aisles,
        slots_per_aisle=layout.slots_per_aisle,
        total_slots=total_slots,
        active_slots=active_slots,
        inactive_slots=max(0, total_slots - active_slots),
        occupied_slots=occupied_slots,
        fill_rate_pct=(
            round(100.0 * occupied_slots / active_slots) if active_slots else 0.0
        ),
        unique_sku_labels=len(labels),
        categories_used=len(categories),
        warnings_count=len(warnings),
    )


def payload_to_layout(
    payload: VisionExtractionPayload, name: str | None = "extracted"
) -> tuple[WarehouseLayout, list[str]]:
    warnings: list[str] = []
    n_slots = payload.n_aisles * payload.slots_per_aisle

    inactive: set[int] = set()
    for s in payload.inactive_slots:
        if not 0 <= s < n_slots:
            warnings.append(f"ignored out-of-range inactive slot {s}")
            continue
        inactive.add(s)

    active_slots: list[int] | None
    if inactive:
        active_slots = [s for s in range(n_slots) if s not in inactive]
        if not active_slots:
            warnings.append("all slots were marked inactive; keeping the warehouse active")
            active_slots = None
    else:
        active_slots = None

    sku_catalog: list[SkuInfo] = []
    loc0: list[int] = []
    seen_slots: set[int] = set()
    label_counts: dict[str, int] = {}

    for entry in payload.occupied_slots:
        if entry.aisle >= payload.n_aisles:
            warnings.append(f"ignored occupied slot with out-of-range aisle {entry.aisle}")
            continue
        if entry.depth > payload.slots_per_aisle:
            warnings.append(f"ignored occupied slot with out-of-range depth {entry.depth}")
            continue
        slot = entry.aisle * payload.slots_per_aisle + (entry.depth - 1)
        if slot in inactive:
            warnings.append(f"ignored occupied entry in inactive slot {slot}")
            continue
        if slot in seen_slots:
            warnings.append(f"ignored duplicate occupied entry for slot {slot}")
            continue
        if entry.sku is None or str(entry.sku).strip() == "":
            warnings.append(f"ignored occupied slot {slot} with no SKU label")
            continue
        label = str(entry.sku).strip()
        label_counts[label] = label_counts.get(label, 0) + 1
        idx = len(sku_catalog)
        category = zlib.crc32(label.encode("utf-8")) % 8
        sku_catalog.append(SkuInfo(id=idx, name=label, category=int(category)))
        loc0.append(slot)
        seen_slots.add(slot)

    duplicates = sorted(k for k, v in label_counts.items() if v > 1)
    if duplicates:
        warnings.append(
            "duplicate SKU labels were kept as separate slot instances: "
            + ", ".join(duplicates[:5])
            + (" ..." if len(duplicates) > 5 else "")
        )
    if not loc0:
        warnings.append(
            "no occupied slots were extracted; add SKU placements in the layout editor before optimizing"
        )

    layout = WarehouseLayout(
        name=name,
        layout_type=payload.layout_type,
        n_aisles=payload.n_aisles,
        slots_per_aisle=payload.slots_per_aisle,
        pitch=payload.pitch,
        active_slots=active_slots,
        loc0=loc0,
        sku_catalog=sku_catalog,
    )
    return layout, warnings
