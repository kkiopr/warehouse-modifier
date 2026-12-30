"""Terminal dashboard for warehouse slotting optimization.

Runs the VNS and ALNS solvers on a demand-shift scenario and prints:
  * a side-by-side ASCII map of the warehouse before/after (SKU popularity + moves),
  * move/deadline/move-cap metrics and held-out pick-travel costs,
  * the proxy objective math, exact comb-route cost, and solver accuracy checks.

Usage (from repo root):
    python src/terminal_dashboard.py
    python src/terminal_dashboard.py --time-limit 5 --K 60 --seed 0
    python src/terminal_dashboard.py --capacity-down 3 --K 40
    python src/terminal_dashboard.py --no-color
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

SRC = Path(__file__).resolve().parent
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
    travel_per_order,
    vns,
)
from algorithms.core import OrderSet  # noqa: E402
from algorithms.solver import _State  # noqa: E402

GLYPHS = ".:-=+oOX#@"  # 10 popularity buckets, low -> high
ANSI_256 = [240, 244, 250, 39, 45, 36, 42, 46, 208, 196]


def colorize(text: str, code: str | int, enabled: bool) -> str:
    if not enabled:
        return text
    return f"\x1b[38;5;{code}m{text}\x1b[0m"


def popularity_buckets(f: np.ndarray) -> np.ndarray:
    """Map each SKU to a 0..9 popularity bucket by frequency rank."""
    n = len(f)
    ranks = np.argsort(np.argsort(f, kind="stable"), kind="stable")
    return np.minimum(9, (ranks * 10) // max(n, 1))


def render_warehouse(
    wh: Warehouse,
    loc: np.ndarray,
    loc0: np.ndarray,
    buckets: np.ndarray,
    title: str,
    use_color: bool,
) -> list[str]:
    """Return the lines of one warehouse grid (aisles horizontal, depth vertical)."""
    n_skus = len(loc)
    occ = np.full(wh.n_slots, -1, dtype=int)
    occ[loc] = np.arange(n_skus)
    moved_sku = loc != loc0
    moved_slot = np.zeros(wh.n_slots, dtype=bool)
    moved_slot[loc[moved_sku]] = True

    width = wh.n_aisles * 2
    lines = [f"{title}".ljust(width)]
    lines.append("".join(f"{a % 10} " for a in range(wh.n_aisles)).rstrip())
    lines.append("".join(f"{a // 10} " for a in range(wh.n_aisles)).rstrip())

    for depth in range(wh.slots_per_aisle, 0, -1):
        cells = []
        for aisle in range(wh.n_aisles):
            slot = aisle * wh.slots_per_aisle + (depth - 1)
            if not wh.active[slot]:
                cells.append(colorize("xx", 240, use_color))
                continue
            sku = occ[slot]
            if sku < 0:
                cells.append("  ")
                continue
            b = int(buckets[sku])
            glyph = colorize(GLYPHS[b], ANSI_256[b], use_color)
            mark = colorize("*", 214, use_color) if moved_slot[slot] else " "
            cells.append(glyph + mark)
        lines.append(f"y={depth:>2} " + "".join(cells))
    return lines


def proxy_terms(P: Problem, loc: np.ndarray) -> tuple[float, float, float]:
    depot_term = float(2.0 * (P.f * P.d0[loc]).sum())
    Dl = P.D[np.ix_(loc, loc)]
    copick_term = float(P.lam * 0.5 * (P.A * Dl).sum())
    return depot_term, copick_term, depot_term + copick_term


def valid_layout(P: Problem, loc: np.ndarray) -> dict[str, bool]:
    if loc is None:
        return {"unique": False, "active": False, "cap": False}
    return {
        "unique": len(set(loc.tolist())) == P.n,
        "active": bool(P.wh.active[loc].all()),
        "cap": P.moves(loc) <= P.K_eff,
    }


def delta_accuracy(P: Problem, init: np.ndarray, seed: int) -> float:
    st = _State(P, init)
    rng = np.random.default_rng(seed)
    max_err = 0.0
    for _ in range(100):
        i, j = rng.integers(P.n, size=2)
        if i != j:
            d = st.d_swap(i, j)
            l2 = st.loc.copy()
            l2[i], l2[j] = l2[j], l2[i]
            max_err = max(max_err, abs(d - (P.proxy(l2) - P.proxy(st.loc))))
        empt = np.where(P.wh.active & (st.occ == -1))[0]
        if len(empt) == 0:
            continue
        t = int(empt[rng.integers(len(empt))])
        i = int(rng.integers(P.n))
        d = st.d_reloc(i, t)
        l2 = st.loc.copy()
        l2[i] = t
        max_err = max(max_err, abs(d - (P.proxy(l2) - P.proxy(st.loc))))
    return max_err


def proxy_exact_correlation(
    wh: Warehouse, P: Problem, train_os: OrderSet, test_os: OrderSet, layouts: list[np.ndarray]
) -> float:
    proxies, exacts = [], []
    for s in range(16):
        lay = abc_snapshot(wh, train_os.f, seed=100 + s, noise=0.05 + 0.01 * s)
        layouts.append(lay)
    for lay in layouts:
        if lay is None or len(set(lay.tolist())) != P.n or not wh.active[lay].all():
            continue
        proxies.append(P.proxy(lay))
        exacts.append(travel(wh, lay, test_os))
    if len(proxies) < 2 or np.std(proxies) == 0 or np.std(exacts) == 0:
        return float("nan")
    return float(np.corrcoef(proxies, exacts)[0, 1])


def slot_label(wh: Warehouse, slot: int) -> str:
    aisle = wh.aisle[slot]
    depth = int(wh.y[slot])
    return f"s{slot:03d} (a{aisle:02d}, d{depth:02d})"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Terminal dashboard for warehouse slotting")
    ap.add_argument("--time-limit", type=float, default=2.0, help="seconds per solver")
    ap.add_argument("--K", type=int, default=60, help="move cap: max SKUs changing slots")
    ap.add_argument("--seed", type=int, default=0, help="random seed")
    ap.add_argument("--orders", type=int, default=4000, help="train and test order count")
    ap.add_argument("--n-aisles", type=int, default=16)
    ap.add_argument("--slots-per-aisle", type=int, default=25)
    ap.add_argument("--n-skus", type=int, default=300)
    ap.add_argument("--capacity-down", type=int, default=0, metavar="AISLES",
                    help="remove the last N aisles of capacity")
    ap.add_argument("--no-color", action="store_true", help="disable ANSI colors")
    args = ap.parse_args(argv)

    use_color = (not args.no_color) and sys.stdout.isatty()

    # ------------------------------------------------------------- scenario setup
    wh_full = Warehouse(args.n_aisles, args.slots_per_aisle)
    cat = Catalog(args.n_skus, 8, seed=0)
    base = cat.orders(args.orders, seed=1)
    loc0 = abc_snapshot(wh_full, base.f, seed=0)

    if args.capacity_down > 0:
        wh = wh_full.with_inactive(wh_full.last_aisles_mask(args.capacity_down))
    else:
        wh = wh_full

    mult = {0: 3.0, 1: 3.0}  # demand shifts toward categories 0 and 1
    train = cat.orders(args.orders, cat_mult=mult, seed=10)
    test = cat.orders(args.orders, cat_mult=mult, seed=11)

    P = Problem(wh, train, loc0, K=args.K)
    init = initial_layout(P)

    print("=" * 100)
    print("WAREHOUSE SLOTTING TERMINAL DASHBOARD")
    print("=" * 100)
    print(
        f"warehouse: {wh.n_aisles} aisles x {wh.slots_per_aisle} slots "
        f"({int(wh.active.sum())}/{wh.n_slots} active slots), {args.n_skus} SKUs, "
        f"demand shift: categories 0 & 1 x3, {args.orders} train / {args.orders} test orders"
    )
    print(f"move cap: K={P.K}  forced={len(P.forced)}  K_eff={P.K_eff}  overflow={P.overflow}  "
          f"lambda={P.lam}  time_limit={args.time_limit}s/solver  seed={args.seed}")
    if init is None:
        print(f"INFEASIBLE: {P.overflow} SKUs cannot fit into the remaining active slots.")
        return 2

    # ------------------------------------------------------------- run solvers
    results: dict[str, dict] = {}
    start_proxy = P.proxy(init)
    print("\nRunning solvers on the training demand...")
    for name, fn in (("vns", vns), ("alns", alns)):
        print(f"  [{name}] optimizing for {args.time_limit:g}s ...", flush=True)
        t0 = time.perf_counter()
        out, info = fn(P, init, time_limit=args.time_limit, seed=args.seed)
        elapsed = time.perf_counter() - t0
        results[name] = {"loc": out, "info": info, "elapsed": elapsed}
        ok = valid_layout(P, out)
        if not all(ok.values()):
            print(f"  [{name}] WARNING invalid layout: {ok}")

    # ------------------------------------------------------------- reference layouts
    snap_feasible = bool(wh.active[loc0].all())
    snap_travel = travel(wh, loc0, test) if snap_feasible else float("nan")
    init_travel = travel(wh, init, test)
    ref_travel = snap_travel if snap_feasible else init_travel
    ref_label = "snapshot" if snap_feasible else "forced-only init"

    if args.n_skus <= int(wh.active.sum()):
        full_abc = abc_snapshot(wh, train.f, seed=0, noise=0.0)
        abc_travel = travel(wh, full_abc, test)
        abc_moves = int((full_abc != loc0).sum())
    else:
        full_abc = None
        abc_travel = float("nan")
        abc_moves = -1

    # ------------------------------------------------------------- metrics table
    print("\n" + "=" * 100)
    print("RESULTS (proxy is the optimization objective; travel is exact held-out route length)")
    print("=" * 100)
    header = (
        f"{'layout':<12} {'valid':>5} {'moves':>7} {'proxy':>12} {'proxy d%':>8} "
        f"{'held-out travel':>15} {'vs ' + ref_label:>12} {'iters':>6} {'time':>6}"
    )
    print(header)
    print("-" * len(header))

    def row(label: str, valid: bool, moves: int, proxy: float, tr: float, iters: str, tm: str) -> None:
        if np.isnan(tr):
            tr_str, vs_ref = "-", "-"
        else:
            tr_str = f"{tr:,.0f}"
            vs_ref = f"{100 * (tr / ref_travel - 1):+7.1f}%" if ref_travel else "n/a"
        if np.isnan(proxy):
            proxy_str, dp = "-", "-"
        else:
            proxy_str = f"{proxy:,.0f}"
            dp = "-" if label == "snapshot" else f"{100 * (proxy / start_proxy - 1):+7.1f}%"
        print(
            f"{label:<12} {str(valid):>5} {moves:>7d} {proxy_str:>12} {dp:>8} "
            f"{tr_str:>15} {vs_ref:>12} {iters:>6} {tm:>6}"
        )

    row("snapshot", snap_feasible, 0, P.proxy(loc0) if snap_feasible else float("nan"),
        snap_travel, "-", "-")
    if not snap_feasible:
        row("forced init", all(valid_layout(P, init).values()), P.moves(init), start_proxy,
            init_travel, "0", "-")
    row("full ABC", full_abc is not None, abc_moves,
        P.proxy(full_abc) if full_abc is not None else float("nan"), abc_travel, "-", "-")
    for name, r in results.items():
        out = r["loc"]
        row(name, all(valid_layout(P, out).values()), P.moves(out), P.proxy(out),
            travel(wh, out, test), str(r["info"]["iters"]), f"{r['elapsed']:.2f}s")

    # ------------------------------------------------------------- math breakdown
    print("\n" + "=" * 100)
    print("MATH")
    print("=" * 100)
    print("Proxy objective (delta-evaluable):")
    print("  F(loc) = 2 * sum_i f_i * d0[loc_i]  +  (lam/2) * sum_{i,j} A_ij * D[loc_i, loc_j]")
    print("Exact comb-layout route cost (held-out orders):")
    print("  T(loc) = 2 * sum_orders sum_aisles max_depth  +  2 * pitch * sum_orders far_aisle")
    print("Move constraint:")
    print("  moves(loc) = |{i : loc_i != loc0_i}| <= K_eff = max(K, forced_count)")
    print(f"  pitch={wh.pitch}, depot distance d0[slot] = x + y, lam={P.lam}")
    print()
    print(f"  {'layout':<12} {'depot term':>14} {'co-pick term':>14} {'F proxy':>14} "
          f"{'avg travel/order':>18} {'orders':>8}")
    for label, lay in [("snapshot", loc0 if snap_feasible else None), ("forced init", init),
                       ("full ABC", full_abc), ("vns", results["vns"]["loc"]),
                       ("alns", results["alns"]["loc"])]:
        if lay is None:
            continue
        depot_t, copick_t, total = proxy_terms(P, lay)
        per_order = travel_per_order(wh, lay, test)
        print(f"  {label:<12} {depot_t:>14,.0f} {copick_t:>14,.0f} {total:>14,.0f} "
              f"{per_order.mean():>18,.1f} {len(per_order):>8}")
    print()
    print("Incremental delta check (exact O(n) d_reloc/d_swap vs brute-force proxy recompute):")
    print(f"  max |delta - brute force| over 100 random moves: {delta_accuracy(P, init, args.seed):.2e}")
    corr = proxy_exact_correlation(wh, P, train, test,
                                   [loc0, init, full_abc, results["vns"]["loc"], results["alns"]["loc"]])
    print(f"Proxy vs exact held-out travel Pearson r across 20 layouts: {corr:.3f}")
    print("  (r near 1.0 means improving the proxy reliably improves true pick travel)")

    # ------------------------------------------------------------- moves detail
    best_name = min(results, key=lambda n: travel(wh, results[n]["loc"], test))
    best = results[best_name]["loc"]
    moved = np.where(best != loc0)[0]
    moved = moved[np.argsort(-P.f[moved], kind="stable")]
    print("\n" + "=" * 100)
    print(f"WAREHOUSE MAP - {best_name.upper()} vs SNAPSHOT  ({len(moved)} moved SKUs, cap {P.K_eff})")
    print("=" * 100)
    print("Legend: glyph shows SKU popularity ('.' low -> '@' high), '*' = moved from snapshot, "
          "'xx' = removed slot")
    print("        grid columns = aisle (0..15), rows = depth from front (y=1) to back")
    print()

    buckets = popularity_buckets(P.f)
    left_lines = render_warehouse(wh, loc0, loc0, buckets, "SNAPSHOT", use_color)
    right_lines = render_warehouse(wh, best, loc0, buckets, f"BEST ({best_name.upper()})", use_color)
    left_plain = render_warehouse(wh, loc0, loc0, buckets, "SNAPSHOT", False)
    grid_w = max(len(x) for x in left_plain) + 1
    for ln, rn, lp in zip(left_lines, right_lines, left_plain):
        # pad using visible (ANSI-free) length
        pad = " " * max(0, grid_w - len(lp))
        print(f"{ln}{pad}| {rn}")
    print(f"{' ' * grid_w}| depot (0,0) is at the front-left; cross aisle at y=0")
    print(f"Warehouse front / cross aisle {'=' * 31}")

    # ------------------------------------------------------------- move list
    print("\nTop moved SKUs (sorted by pick frequency):")
    print(f"  {'SKU':>4} {'freq':>6}  {'from slot':<20} -> {'to slot':<20} {'d0 change':>12}")
    for i in moved[:10]:
        old, new = int(loc0[i]), int(best[i])
        old_desc = slot_label(wh_full, old) if wh.active[old] else f"s{old:03d} (removed)"
        new_desc = slot_label(wh_full, new)
        d0_delta = P.d0[new] - P.d0[old]
        print(f"  {i:>4} {int(P.f[i]):>6}  {old_desc:<20} -> {new_desc:<20} {d0_delta:>+12.1f}")
    if len(moved) > 10:
        print(f"  ... and {len(moved) - 10} more moved SKUs")

    # ------------------------------------------------------------- ALNS operator stats
    info = results["alns"]["info"]
    print("\nALNS adaptive operator weights (final):")
    print("  destroy:", info["destroy_w"])
    print("  repair :", info["repair_w"])
    print(f"  rejected repairs: {info['rejects']}")

    print("\n" + "=" * 100)
    print(f"SUMMARY: best held-out layout = {best_name} | "
          f"travel {ref_travel:,.0f} -> {travel(wh, best, test):,.0f} "
          f"({100 * (travel(wh, best, test) / ref_travel - 1):+.1f}%) | "
          f"moves {P.moves(best)}/{P.K_eff}")
    print("=" * 100)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
