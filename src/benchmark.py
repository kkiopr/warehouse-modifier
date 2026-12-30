import sys
import numpy as np
try:
    from algorithms import Warehouse, Catalog, abc_snapshot, travel, Problem, initial_layout, vns, alns
except ImportError:  # run from inside src/algorithms
    from core import Warehouse, Catalog, abc_snapshot, travel
    from solver import Problem, initial_layout, vns, alns

TL = float(sys.argv[1]) if len(sys.argv) > 1 else 5.0
SEEDS = [0, 1]

wh = Warehouse(16, 25)  # 400 slots
cat = Catalog(300, 8, seed=0)  # 300 SKUs -> 75% full
base = cat.orders(4000, seed=1)
loc0 = abc_snapshot(wh, base.f, seed=0)  # snapshot = ABC-ish layout for BASELINE demand

# Scenario: demand shifts toward categories 0 and 1 (x3). Train/test orders are independent draws.
mult = {0: 3.0, 1: 3.0}
train = cat.orders(4000, cat_mult=mult, seed=10)
test = cat.orders(4000, cat_mult=mult, seed=11)


def run(title, wh_s, Ks):
    print(f"\n=== {title} ===")
    snap_t = travel(wh_s, loc0, test) if wh_s.active[loc0].all() else float("nan")
    full = abc_snapshot(wh_s, train.f, seed=0, noise=0.0)  # unconstrained full ABC re-slot
    print(f"snapshot travel (held-out): {snap_t:,.0f}" if snap_t == snap_t else "snapshot infeasible (SKUs in removed slots)")
    print(f"full ABC re-slot (ignores cap): travel {travel(wh_s, full, test):,.0f}, moves {int((full != loc0).sum())}")
    print(f"{'K':>5} {'algo':>5} {'moves':>6} {'travel':>10} {'vs snap':>8} {'iters':>6}")
    ref = snap_t if snap_t == snap_t else None
    for K in Ks:
        P = Problem(wh_s, train, loc0, K=K)
        init = initial_layout(P)
        if init is None:
            print(f"{K:>5} infeasible: {P.overflow} SKUs cannot fit")
            continue
        if ref is None:
            ref = travel(wh_s, init, test)
            print(f"(forced-moves-only layout travel: {ref:,.0f}, forced={len(P.forced)})")
        for name, fn in (("vns", vns), ("alns", alns)):
            ts, ms, its = [], [], []
            for s in SEEDS:
                out, info = fn(P, init, time_limit=TL, seed=s)
                assert len(set(out.tolist())) == P.n and wh_s.active[out].all() and P.moves(out) <= P.K_eff
                ts.append(travel(wh_s, out, test)); ms.append(P.moves(out)); its.append(info["iters"])
            print(f"{K:>5} {name:>5} {np.mean(ms):>6.0f} {np.mean(ts):>10,.0f} {100*(np.mean(ts)/ref-1):>7.1f}% {np.mean(its):>6.0f}")


run("Demand shift (cats 0,1 x3), full capacity", wh, [10, 30, 60, 150])

wh_down = wh.with_inactive(wh.last_aisles_mask(3))  # ~19% of slots removed
P_ = Problem(wh_down, train, loc0, K=0)
run(f"Capacity -3 aisles + same demand shift ({len(P_.forced)} forced moves)", wh_down,
    [len(P_.forced), len(P_.forced) + 20, len(P_.forced) + 60])
