"""Unit tests for warehouse-modifier core algorithms and solvers.

Run from the repo root:
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algorithms import (  # noqa: E402
    Catalog,
    Problem,
    Warehouse,
    abc_snapshot,
    alns,
    initial_layout,
    travel,
    vns,
)
from algorithms.solver import _State  # noqa: E402


def valid(P: Problem, loc: np.ndarray) -> bool:
    return (
        len(set(loc.tolist())) == P.n
        and bool(P.wh.active[loc].all())
        and P.moves(loc) <= P.K_eff
    )


class TestCore(unittest.TestCase):
    def test_warehouse_geometry(self):
        wh = Warehouse(4, 5, pitch=3.0)
        self.assertEqual(wh.n_slots, 20)
        # symmetric, zero diagonal
        np.testing.assert_allclose(wh.D, wh.D.T)
        np.testing.assert_allclose(np.diag(wh.D), 0.0)
        # same aisle distance is |dy|
        self.assertAlmostEqual(wh.D[0, 2], 2.0)
        # cross-aisle distance = y_i + y_j + |x_i - x_j|
        self.assertAlmostEqual(wh.D[0, 6], 1.0 + 2.0 + 3.0)
        # depot distance = x + y
        self.assertAlmostEqual(wh.d0[7], 3.0 + 3.0)

    def test_with_inactive_does_not_mutate_original(self):
        wh = Warehouse(4, 5)
        removed = wh.last_aisles_mask(1)
        self.assertEqual(int(removed.sum()), 5)
        wh2 = wh.with_inactive(removed)
        self.assertEqual(int(wh.active.sum()), 20)
        self.assertEqual(int(wh2.active.sum()), 15)

    def test_order_statistics(self):
        cat = Catalog(n_skus=40, n_cats=4, seed=0)
        orders = cat.orders(200, seed=1)
        self.assertEqual(orders.n_orders, 200)
        self.assertEqual(len(orders.sk), len(orders.oid))
        self.assertAlmostEqual(float(orders.f.sum()), float(len(orders.sk)))
        np.testing.assert_allclose(orders.A, orders.A.T)
        np.testing.assert_allclose(np.diag(orders.A), 0.0)
        self.assertTrue((orders.A >= 0).all())

    def test_exact_comb_travel_formula(self):
        # 2 aisles x 3 depths, pitch 2. Slots: aisle0 = 0,1,2; aisle1 = 3,4,5.
        wh = Warehouse(2, 3, pitch=2.0)
        from algorithms.core import OrderSet

        # One order picks SKU0 (slot 2 = aisle0 depth3) and SKU2 (slot 4 = aisle1 depth2).
        # Route = 2*(3 + 2) + 2*pitch*far_aisle(1) = 10 + 4 = 14.
        os_ = OrderSet([np.array([0, 2])], n_skus=3)
        loc = np.array([2, 0, 4])
        self.assertAlmostEqual(travel(wh, loc, os_), 14.0)

    def test_proxy_deltas_match_bruteforce(self):
        wh = Warehouse(6, 8)
        cat = Catalog(30, 4, seed=0)
        train = cat.orders(300, seed=1)
        loc0 = abc_snapshot(wh, train.f, seed=0)
        P = Problem(wh, train, loc0, K=10)
        st = _State(P, loc0)
        rng = np.random.default_rng(0)
        sheet = np.array([0, 0], dtype=float)
        sheet2 = np.array([0, 0], dtype=float)
        for _ in range(60):
            i, j = rng.integers(P.n, size=2)
            if i != j:
                d = st.d_swap(i, j)
                l2 = st.loc.copy()
                l2[i], l2[j] = l2[j], l2[i]
                sheet[0] = max(sheet[0], abs(d - (P.proxy(l2) - P.proxy(st.loc))))
            empt = np.where(wh.active & (st.occ == -1))[0]
            t = int(empt[rng.integers(len(empt))])
            i = int(rng.integers(P.n))
            d = st.d_reloc(i, t)
            l2 = st.loc.copy()
            l2[i] = t
            sheet2[0] = max(sheet2[0], abs(d - (P.proxy(l2) - P.proxy(st.loc))))
        self.assertLess(sheet[0], 1e-6)
        self.assertLess(sheet2[0], 1e-6)

    def test_reloc_and_swap_updates_state(self):
        wh = Warehouse(6, 8)
        cat = Catalog(30, 4, seed=0)
        train = cat.orders(300, seed=1)
        loc0 = abc_snapshot(wh, train.f, seed=0)
        P = Problem(wh, train, loc0, K=10)
        st = _State(P, loc0)
        rng = np.random.default_rng(1)

        empt = np.where(wh.active & (st.occ == -1))[0]
        t = int(empt[0])
        i = 0
        d = st.d_reloc(i, t)
        st.do_reloc(i, t, d)
        self.assertEqual(st.loc[i], t)
        self.assertEqual(st.occ[t], i)
        self.assertAlmostEqual(st.cost, P.proxy(st.loc))

        i, j = 0, 1
        d = st.d_swap(i, j)
        si, sj = st.loc[i], st.loc[j]
        st.do_swap(i, j, d)
        self.assertEqual(st.loc[i], sj)
        self.assertEqual(st.loc[j], si)
        self.assertAlmostEqual(st.cost, P.proxy(st.loc))


class TestSolvers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.wh = Warehouse(8, 10)
        cls.cat = Catalog(40, 4, seed=0)
        cls.train = cls.cat.orders(300, seed=1)
        cls.test = cls.cat.orders(300, seed=2)
        cls.loc0 = abc_snapshot(cls.wh, cls.train.f, seed=0)

    def test_vns_valid_cap_and_improves(self):
        P = Problem(self.wh, self.train, self.loc0, K=8)
        init = initial_layout(P)
        out, info = vns(P, init, time_limit=0.35, seed=0)
        self.assertTrue(valid(P, out))
        self.assertLessEqual(P.moves(out), P.K_eff)
        self.assertLessEqual(P.proxy(out), P.proxy(init) + 1e-6)
        self.assertIn("iters", info)
        # exact travel not worse than the snapshot on the same demand
        self.assertLessEqual(travel(self.wh, out, self.train), travel(self.wh, init, self.train))

    def test_alns_valid_cap_and_improves(self):
        P = Problem(self.wh, self.train, self.loc0, K=8)
        init = initial_layout(P)
        out, info = alns(P, init, time_limit=0.35, seed=0)
        self.assertTrue(valid(P, out))
        self.assertLessEqual(P.moves(out), P.K_eff)
        self.assertLessEqual(P.proxy(out), P.proxy(init) + 1e-6)
        self.assertIn("destroy_w", info)
        self.assertLessEqual(travel(self.wh, out, self.train), travel(self.wh, init, self.train))

    def test_capacity_down_forced_and_overflow(self):
        # 6 aisles x 10 slots = 60 slots for 40 SKUs; removing 2 aisles leaves 40 slots.
        wh6 = Warehouse(6, 10)
        loc6 = abc_snapshot(wh6, self.train.f, seed=0)
        wh_down = wh6.with_inactive(wh6.last_aisles_mask(2))
        P = Problem(wh_down, self.train, loc6, K=1)
        init = initial_layout(P)
        self.assertGreater(len(P.forced), 0)
        self.assertEqual(P.K_eff, len(P.forced))
        self.assertEqual(P.overflow, 0)
        self.assertIsNotNone(init)
        self.assertTrue(valid(P, init))

        # Remove enough aisles that 40 SKUs cannot fit in the remaining slots.
        wh_tiny = wh6.with_inactive(wh6.last_aisles_mask(4))
        P_tiny = Problem(wh_tiny, self.train, loc6, K=0)
        self.assertGreater(P_tiny.overflow, 0)
        self.assertIsNone(initial_layout(P_tiny))


if __name__ == "__main__":
    unittest.main()
