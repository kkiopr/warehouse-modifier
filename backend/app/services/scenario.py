"""Scenario resolution: demand deltas -> synthetic train/test order sets."""
from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

from algorithms import Catalog, OrderSet
from backend.app.schemas import DemandDelta, ScenarioSpec, WarehouseLayout


class ScenarioError(ValueError):
    """Raised when a scenario cannot be resolved against the warehouse SKUs."""


@dataclass
class ResolvedScenario:
    train: OrderSet
    test: OrderSet
    sku_multipliers: np.ndarray
    resolved_deltas: list[dict]


def resolve_demand_deltas(
    layout: WarehouseLayout, deltas: list[DemandDelta]
) -> tuple[np.ndarray, list[dict]]:
    n = layout.n_skus
    mult = np.ones(n, dtype=float)
    resolved: list[dict] = []

    for delta in deltas:
        matched: list[int] = []
        if delta.target_type == "all":
            matched = list(range(n))
        elif delta.target_type == "category":
            raw = delta.target
            try:
                cat_id = int(raw)  # type: ignore[arg-type]
            except (TypeError, ValueError) as exc:
                raise ScenarioError(f"category target must be an integer id, got {raw!r}") from exc
            matched = [s.id for s in layout.sku_catalog if s.category == cat_id]
            if not matched:
                raise ScenarioError(f"no SKUs found in category {cat_id}")
        else:  # sku
            raw = delta.target
            raw_str = str(raw).strip()
            # Match integer id first, then exact name (case-insensitive).
            for s in layout.sku_catalog:
                if str(s.id) == raw_str:
                    matched.append(s.id)
            if not matched:
                for s in layout.sku_catalog:
                    if s.name is not None and s.name.strip().lower() == raw_str.lower():
                        matched.append(s.id)
            if not matched:
                raise ScenarioError(
                    f"no SKU matched target {raw!r} (use SKU id or SKU name from the layout)"
                )

        mult[matched] *= delta.multiplier
        resolved.append(
            {
                "target_type": delta.target_type,
                "target": delta.target,
                "multiplier": delta.multiplier,
                "matched_sku_ids": matched,
                "matched_count": len(matched),
            }
        )
    return mult, resolved


def build_scenario_data(layout: WarehouseLayout, scenario: ScenarioSpec) -> ResolvedScenario:
    if layout.n_skus == 0:
        raise ScenarioError("warehouse layout has no SKUs (empty sku_catalog/loc0)")

    n_cats = max([8] + [s.category + 1 for s in layout.sku_catalog])
    cat = Catalog(layout.n_skus, n_cats, seed=0)
    # Align synthetic item categories with the layout's catalog (e.g. from a screenshot).
    cat.cat = np.array([s.category for s in layout.sku_catalog], dtype=int)

    sku_mult, resolved = resolve_demand_deltas(layout, scenario.demand_deltas)
    test_seed = scenario.test_seed if scenario.test_seed is not None else scenario.seed + 1

    train = cat.orders(
        scenario.n_orders,
        seed=scenario.seed,
        mean_size=scenario.mean_size,
        p_cat=scenario.p_cat,
        sku_mult=sku_mult,
    )
    test = cat.orders(
        scenario.n_orders,
        seed=test_seed,
        mean_size=scenario.mean_size,
        p_cat=scenario.p_cat,
        sku_mult=sku_mult,
    )
    return ResolvedScenario(train=train, test=test, sku_multipliers=sku_mult, resolved_deltas=resolved)


# --------------------------------------------------------------------------- scenario text parsing
_WORD_MULTIPLIERS = {
    "double": 2.0,
    "doubles": 2.0,
    "doubled": 2.0,
    "twice": 2.0,
    "triple": 3.0,
    "triples": 3.0,
    "tripled": 3.0,
    "thrice": 3.0,
    "quadruple": 4.0,
    "quadruples": 4.0,
    "half": 0.5,
    "halve": 0.5,
    "halved": 0.5,
}
_CLAUSE_SPLIT = re.compile(
    r"(?:[;\n]+|(?<=[.!?])\s+|,\s*(?=(?:and\s+)?(?:categor|sku\b|all\b|everything\b)))",
    re.I,
)
_CATEGORY_RE = re.compile(
    r"\bcategor(?:y|ies)\s*(?:ids?\s*)?((?:\d+\s*(?:,|and|&|\+)?\s*)+)",
    re.I,
)
_SKU_RE = re.compile(
    r"\bsku(?=\s|[#:=\-])\s*(?:#|:|=|-)?\s*(?:\"([^\"]+)\"|'([^']+)'|([A-Za-z0-9][A-Za-z0-9_.-]*))",
    re.I,
)
_ALL_RE = re.compile(r"\b(?:all|every|everything)\b(?:\s+(?:skus?|items?|products?))?", re.I)


def _clause_multiplier(clause: str) -> float | None:
    # Percentage change forms: +50% -> 1.5, -20% -> 0.8.
    m = re.search(r"([+-])\s*([0-9]+(?:\.[0-9]+)?)\s*%", clause)
    if m:
        value = 1.0 + (1.0 if m.group(1) == "+" else -1.0) * float(m.group(2)) / 100.0
        if value > 0:
            return value
    # Explicit forms: x3, *2, by 150% (increase), 3x, 3 times, 3 times.
    m = re.search(r"(?:[x*]\s*|by\s+)([0-9]+(?:\.[0-9]+)?)\s*(%?)", clause, re.I)
    if m:
        value = float(m.group(1))
        if m.group(2) == "%":
            value = 1.0 + value / 100.0
        if value > 0:
            return value
    m = re.search(r"(?<![A-Za-z0-9])([0-9]+(?:\.[0-9]+)?)\s*(?:x|times)\b", clause, re.I)
    if m:
        value = float(m.group(1))
        if value > 0:
            return value
    for word in re.findall(r"[A-Za-z]+", clause.lower()):
        if word in _WORD_MULTIPLIERS:
            return _WORD_MULTIPLIERS[word]
    return None


def _resolve_sku_target(layout: WarehouseLayout | None, token: str) -> int | str | None:
    if layout is None:
        return int(token) if token.isdigit() else token
    lowered = token.lower()
    for sku in layout.sku_catalog:
        if sku.name is not None and sku.name.strip().lower() == lowered:
            return sku.id
    if token.isdigit():
        sku_id = int(token)
        if any(sku.id == sku_id for sku in layout.sku_catalog):
            return sku_id
    return None


def parse_scenario_text(
    text: str, layout: WarehouseLayout | None = None
) -> tuple[list[DemandDelta], list[str]]:
    """Extract simple demand-shift deltas from natural language.

    Examples:
      "categories 0 and 1 x3" -> category 0 x3, category 1 x3
      "category 0 doubles; SKU-012 x2" -> category 0 x2, sku 12 x2
      "all SKUs +50%" -> all x1.5
    """
    deltas: list[DemandDelta] = []
    unresolved: list[str] = []
    categories_in_layout = (
        {sku.category for sku in layout.sku_catalog} if layout is not None else None
    )

    for raw_clause in _CLAUSE_SPLIT.split(text.strip()):
        clause = raw_clause.strip(" ,-")
        if not clause:
            continue
        mult = _clause_multiplier(clause)
        if mult is None:
            continue
        found = False

        for cat_match in _CATEGORY_RE.finditer(clause):
            for cat_str in re.findall(r"\d+", cat_match.group(1)):
                cat_id = int(cat_str)
                if categories_in_layout is not None and cat_id not in categories_in_layout:
                    unresolved.append(f"category {cat_id} (not present in the layout)")
                    continue
                deltas.append(
                    DemandDelta(target_type="category", target=cat_id, multiplier=mult)
                )
                found = True

        if not found and _ALL_RE.search(clause):
            deltas.append(DemandDelta(target_type="all", target=None, multiplier=mult))
            found = True

        if not found:
            for sku_match in _SKU_RE.finditer(clause):
                token = next(g for g in sku_match.groups() if g is not None)
                target = _resolve_sku_target(layout, token)
                if target is None:
                    unresolved.append(f"SKU target {token!r} not found in the layout")
                    continue
                deltas.append(
                    DemandDelta(target_type="sku", target=target, multiplier=mult)
                )
                found = True

        if not found and not any(
            u in clause for u in ("category", "sku", "SKU", "all", "everything")
        ):
            if re.search(r"demand|increase|decrease|boost|spike|drop|shift", clause, re.I):
                unresolved.append(clause)

    # De-duplicate identical deltas while keeping declaration order.
    unique: list[DemandDelta] = []
    seen: set[tuple[str, int | str | None, float]] = set()
    for delta in deltas:
        key = (delta.target_type, delta.target, delta.multiplier)
        if key not in seen:
            seen.add(key)
            unique.append(delta)
    return unique, unresolved
