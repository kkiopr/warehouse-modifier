"""Pick-route generation for the comb warehouse layout.

For a single order in a comb layout (one front cross aisle, depot at (0, 0)),
the optimal route is:
  * walk along the front cross aisle to the farthest visited aisle,
  * for each visited aisle in left-to-right order, make a round trip from the
    front aisle down to that aisle's deepest pick and back,
  * return to the depot along the front cross aisle.

Length = 2 * sum_aisles(deepest pick depth) + 2 * pitch * farthest aisle index.
"""
from __future__ import annotations

from typing import Sequence

import numpy as np

from algorithms import OrderSet, Warehouse
from backend.app.schemas import OrderRoute, PathPoint, RouteStop


def comb_route_for_order(
    wh: Warehouse,
    loc: np.ndarray,
    skus: Sequence[int],
    order_index: int = 0,
    sku_names: Sequence[str | None] | None = None,
) -> OrderRoute:
    sku_list = list(dict.fromkeys(int(s) for s in skus))
    if not sku_list:
        return OrderRoute(
            order_index=order_index,
            skus=[],
            stops=[],
            path=[PathPoint(x=0.0, y=0.0)],
            distance=0.0,
        )

    # Compute each visited aisle's deepest pick.
    deepest: dict[int, float] = {}
    stops: list[RouteStop] = []
    for sku in sku_list:
        slot = int(loc[sku])
        aisle = int(wh.aisle[slot])
        depth = float(wh.y[slot])
        deepest[aisle] = max(deepest.get(aisle, 0.0), depth)
        stops.append(
            RouteStop(
                pick_seq=0,
                sku_id=sku,
                sku_name=sku_names[sku] if sku_names is not None and sku < len(sku_names) else None,
                slot=slot,
                aisle=aisle,
                depth=int(depth),
                x=float(wh.x[slot]),
                y=depth,
            )
        )

    # Pick sequence: aisle ascending, then depth ascending (the order encountered on the walk).
    stops.sort(key=lambda s: (s.aisle, s.depth, s.sku_id))
    for seq, stop in enumerate(stops, start=1):
        stop.pick_seq = seq

    visited_aisles = sorted(deepest)
    path: list[PathPoint] = [PathPoint(x=0.0, y=0.0)]
    for aisle in visited_aisles:
        x = float(aisle * wh.pitch)
        path.append(PathPoint(x=x, y=0.0))
        path.append(PathPoint(x=x, y=float(deepest[aisle])))
        path.append(PathPoint(x=x, y=0.0))
    path.append(PathPoint(x=0.0, y=0.0))

    far_aisle = visited_aisles[-1]
    distance = float(2.0 * sum(deepest.values()) + 2.0 * wh.pitch * far_aisle)
    return OrderRoute(
        order_index=order_index,
        skus=sku_list,
        stops=stops,
        path=path,
        distance=distance,
    )


def routes_for_order_set(
    wh: Warehouse,
    loc: np.ndarray,
    os_: OrderSet,
    sku_names: Sequence[str | None] | None = None,
    max_orders: int | None = None,
) -> list[OrderRoute]:
    orders: list[list[int]] = []
    n_orders = os_.n_orders if max_orders is None else min(os_.n_orders, max_orders)
    for oid in range(n_orders):
        orders.append(os_.sk[os_.oid == oid].tolist())
    return [
        comb_route_for_order(wh, loc, skus, order_index=i, sku_names=sku_names)
        for i, skus in enumerate(orders)
    ]


def routes_for_lists(
    wh: Warehouse,
    loc: np.ndarray,
    orders: list[list[int]],
    sku_names: Sequence[str | None] | None = None,
) -> list[OrderRoute]:
    return [
        comb_route_for_order(wh, loc, skus, order_index=i, sku_names=sku_names)
        for i, skus in enumerate(orders)
    ]
