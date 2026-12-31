"""Core: warehouse geometry, synthetic demand, and the evaluator.

Layout model: single block, parallel aisles, ONE cross aisle at the front
(a "comb" layout) with the depot at the front-left corner. In a comb layout a
picker must enter and leave every aisle from the front, so the optimal route
for an order has a closed form:

    cost = 2 * (distance to farthest aisle)  +  2 * sum over visited aisles of
           (depth of the deepest pick in that aisle)

That makes the "lower level" exact and vectorizable -- no routing heuristic.
"""
from __future__ import annotations

import copy
import numpy as np


class Warehouse:
    def __init__(self, n_aisles: int, slots_per_aisle: int, pitch: float = 3.0):
        self.n_aisles = n_aisles
        self.slots_per_aisle = slots_per_aisle
        self.pitch = pitch
        a = np.repeat(np.arange(n_aisles), slots_per_aisle)
        p = np.tile(np.arange(1, slots_per_aisle + 1), n_aisles)
        self.aisle = a
        self.x = a * pitch
        self.y = p.astype(float)
        self.n_slots = len(a)
        self.active = np.ones(self.n_slots, dtype=bool)
        same = a[:, None] == a[None, :]
        self.D = np.where(
            same,
            np.abs(self.y[:, None] - self.y[None, :]),
            self.y[:, None] + self.y[None, :] + np.abs(self.x[:, None] - self.x[None, :]),
        )
        self.d0 = self.x + self.y  # depot (0,0) -> slot

    def with_inactive(self, mask: np.ndarray) -> "Warehouse":
        """Copy of this warehouse with the slots in `mask` removed (capacity down)."""
        w = copy.copy(self)
        w.active = self.active & ~mask
        return w

    def last_aisles_mask(self, n_aisles_removed: int) -> np.ndarray:
        return self.aisle >= (self.n_aisles - n_aisles_removed)


class OrderSet:
    """A bag of orders (each a list of unique SKU ids) plus derived stats."""

    def __init__(self, orders: list[np.ndarray], n_skus: int):
        self.n_orders = len(orders)
        self.n_skus = n_skus
        self.sk = np.concatenate(orders)
        self.oid = np.repeat(np.arange(len(orders)), [len(o) for o in orders])
        self.f = np.bincount(self.sk, minlength=n_skus).astype(float)
        A = np.zeros((n_skus, n_skus))
        for o in orders:
            A[np.ix_(o, o)] += 1.0
        np.fill_diagonal(A, 0.0)
        self.A = A  # co-pick counts


class Catalog:
    """Synthetic SKUs: Zipf popularity, grouped into categories whose items are co-picked."""

    def __init__(self, n_skus=300, n_cats=8, zipf_s=0.9, seed=0):
        rng = np.random.default_rng(seed)
        self.n_skus, self.n_cats = n_skus, n_cats
        ranks = rng.permutation(n_skus) + 1
        self.pop = 1.0 / ranks**zipf_s
        self.cat = rng.integers(0, n_cats, n_skus)

    def orders(self, n_orders, cat_mult=None, seed=1, mean_size=4.0, p_cat=0.6,
               sku_mult=None) -> OrderSet:
        rng = np.random.default_rng(seed)
        mult = np.ones(self.n_cats)
        for c, m in (cat_mult or {}).items():
            mult[c] = m
        w = self.pop * mult[self.cat]  # scenario-adjusted weight per SKU
        if sku_mult is not None:
            sm = np.asarray(sku_mult, dtype=float)
            if len(sm) != self.n_skus:
                raise ValueError(f"sku_mult must have length {self.n_skus}")
            w = w * sm
        if not np.isfinite(w).all() or (w < 0).any() or w.sum() <= 0:
            raise ValueError("scenario weights must be finite, non-negative, and sum > 0")
        glob_cdf = np.cumsum(w) / w.sum()
        cat_ids, cat_cdf = [], []
        for c in range(self.n_cats):
            ids = np.where(self.cat == c)[0]
            cat_ids.append(ids)
            cat_cdf.append(np.cumsum(w[ids]) / w[ids].sum())
        cat_w = np.array([w[ids].sum() for ids in cat_ids])
        cat_w_cdf = np.cumsum(cat_w) / cat_w.sum()
        orders = []
        for _ in range(n_orders):
            size = int(min(1 + rng.poisson(mean_size - 1), 12))
            c = int(np.searchsorted(cat_w_cdf, rng.random()))
            c = min(c, self.n_cats - 1)
            items: list[int] = []
            tries = 0
            while len(items) < size and tries < 50:
                tries += 1
                if rng.random() < p_cat:
                    k = min(int(np.searchsorted(cat_cdf[c], rng.random())), len(cat_ids[c]) - 1)
                    s = int(cat_ids[c][k])
                else:
                    s = min(int(np.searchsorted(glob_cdf, rng.random())), self.n_skus - 1)
                if s not in items:
                    items.append(s)
            orders.append(np.array(items, dtype=int))
        return OrderSet(orders, self.n_skus)


def abc_snapshot(wh: Warehouse, f: np.ndarray, seed=0, noise=0.15) -> np.ndarray:
    """A plausible 'current layout': frequency-ranked slotting plus real-world drift noise."""
    rng = np.random.default_rng(seed)
    n = len(f)
    slots = np.where(wh.active)[0]
    slots = slots[np.argsort(wh.d0[slots], kind="stable")]
    loc = np.empty(n, dtype=int)
    loc[np.argsort(-f, kind="stable")] = slots[:n]
    for _ in range(int(noise * n / 2)):
        i, j = rng.integers(0, n, 2)
        loc[i], loc[j] = loc[j], loc[i]
    return loc


def travel_per_order(wh: Warehouse, loc: np.ndarray, os_: OrderSet) -> np.ndarray:
    """Exact pick-route length of every order under layout `loc` (comb layout)."""
    aisle = wh.aisle[loc][os_.sk]
    y = wh.y[loc][os_.sk]
    M = np.zeros(os_.n_orders * wh.n_aisles)
    np.maximum.at(M, os_.oid * wh.n_aisles + aisle, y)
    M = M.reshape(os_.n_orders, wh.n_aisles)
    present = M > 0
    far = np.where(present.any(1), (present * np.arange(wh.n_aisles)).max(1), 0)
    return 2 * M.sum(1) + 2 * wh.pitch * far


def travel(wh: Warehouse, loc: np.ndarray, os_: OrderSet) -> float:
    """Exact total pick-route length of `os_` under layout `loc`."""
    return float(travel_per_order(wh, loc, os_).sum())
