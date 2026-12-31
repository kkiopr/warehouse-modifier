"""Terminal dashboard for warehouse slotting optimization.

Uses the same optimization service as the FastAPI backend (step 1/2 parity),
so every metric printed here matches the API response.

Usage (from repo root):
    python src/terminal_dashboard.py
    python src/terminal_dashboard.py --time-limit 5 --K 60 --seed 0
    python src/terminal_dashboard.py --capacity-down 3 --K 40
    python src/terminal_dashboard.py --no-color
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(REPO_ROOT), str(REPO_ROOT / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from algorithms import Warehouse  # noqa: E402
from backend.app.schemas import (  # noqa: E402
    DemandDelta,
    LayoutMetrics,
    OptimizeRequest,
    ScenarioSpec,
    SyntheticLayoutRequest,
)
from backend.app.services.layout import synthetic_layout, warehouse_from_layout  # noqa: E402
from backend.app.services.optimize import OptimizationError, run_experiment  # noqa: E402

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

    # ------------------------------------------------------------- shared service setup
    layout = synthetic_layout(
        SyntheticLayoutRequest(
            n_aisles=args.n_aisles,
            slots_per_aisle=args.slots_per_aisle,
            n_skus=args.n_skus,
            seed=0,
            base_orders=args.orders,
            capacity_down=args.capacity_down,
        )
    )
    scenario = ScenarioSpec(
        text="Demand shift: categories 0 & 1 x3",
        demand_deltas=[
            DemandDelta(target_type="category", target=0, multiplier=3.0),
            DemandDelta(target_type="category", target=1, multiplier=3.0),
        ],
        n_orders=args.orders,
        seed=10,
    )
    req = OptimizeRequest(
        warehouse=layout,
        scenario=scenario,
        K=args.K,
        time_limit=args.time_limit,
        seed=args.seed,
        solvers=["vns", "alns"],
        sample_routes=5,
    )

    print("=" * 100)
    print("WAREHOUSE SLOTTING TERMINAL DASHBOARD (shared optimization service)")
    print("=" * 100)
    wh = warehouse_from_layout(layout)
    loc0 = np.asarray(layout.loc0, dtype=int)
    print(
        f"warehouse: {layout.n_aisles} aisles x {layout.slots_per_aisle} slots "
        f"({int(wh.active.sum())}/{wh.n_slots} active slots), {layout.n_skus} SKUs, "
        f"demand shift: categories 0 & 1 x3, {args.orders} train / {args.orders} test orders"
    )
    print(f"time_limit={args.time_limit}s/solver  seed={args.seed}  layout_type={layout.layout_type}")
    print("\nRunning solvers on the training demand via backend service ...", flush=True)
    try:
        resp = run_experiment(req)
    except OptimizationError as exc:
        print(f"OPTIMIZATION ERROR: {exc}")
        return 2

    math = resp.math
    print(
        f"move cap: K={math.k}  forced={math.forced_count}  K_eff={math.k_eff}  "
        f"active={math.active_slots}/{math.total_slots}  lam={math.lam}"
    )
    for r in resp.results:
        print(f"  [{r.solver}] {r.iterations} iters, {r.elapsed_seconds:.2f}s")

    # ------------------------------------------------------------- metrics table
    baselines = resp.baselines
    snapshot = baselines["snapshot"]
    init_m = baselines["forced_init"]
    ref_travel = snapshot.travel if snapshot.feasible and snapshot.travel is not None else init_m.travel
    ref_label = "snapshot" if snapshot.feasible else "forced-only init"
    start_proxy = init_m.proxy

    print("\n" + "=" * 100)
    print("RESULTS (proxy is the optimization objective; travel is exact held-out route length)")
    print("=" * 100)
    header = (
        f"{'layout':<12} {'feasible':>8} {'valid':>5} {'moves':>7} {'proxy':>12} {'proxy d%':>8} "
        f"{'held-out travel':>15} {'vs ' + ref_label:>12} {'iters':>6} {'time':>6}"
    )
    print(header)
    print("-" * len(header))

    def row(label: str, m: LayoutMetrics, iters: str = "-", tm: str = "-") -> None:
        if m.feasible:
            proxy_str = f"{m.proxy:,.0f}" if m.proxy is not None else "-"
            dp = (
                "-"
                if label == "snapshot" or start_proxy is None or m.proxy is None
                else f"{100 * (m.proxy / start_proxy - 1):+7.1f}%"
            )
            tr_str = f"{m.travel:,.0f}" if m.travel is not None else "-"
            vs_ref = (
                f"{100 * (m.travel / ref_travel - 1):+7.1f}%"
                if m.travel is not None and ref_travel
                else "-"
            )
        else:
            proxy_str = dp = tr_str = vs_ref = "-"
        print(
            f"{label:<12} {str(m.feasible):>8} {str(m.valid):>5} {m.moves:>7d} {proxy_str:>12} "
            f"{dp:>8} {tr_str:>15} {vs_ref:>12} {iters:>6} {tm:>6}"
        )

    row("snapshot", snapshot)
    if not snapshot.feasible:
        row("forced init", init_m, "0")
    if "full_abc" in baselines:
        row("full ABC", baselines["full_abc"])
    for r in resp.results:
        row(r.solver, r, str(r.iterations), f"{r.elapsed_seconds:.2f}s")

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
    print(f"  pitch={wh.pitch}, depot distance d0[slot] = x + y, lam={math.lam}")
    print()
    print(f"  {'layout':<12} {'depot term':>14} {'co-pick term':>14} {'F proxy':>14} "
          f"{'avg travel/order':>18} {'orders':>8}")
    math_rows: list[tuple[str, LayoutMetrics]] = []
    if snapshot.feasible:
        math_rows.append(("snapshot", snapshot))
    math_rows.append(("forced init", init_m))
    if "full_abc" in baselines:
        math_rows.append(("full ABC", baselines["full_abc"]))
    for r in resp.results:
        math_rows.append((r.solver, r))
    for label, m in math_rows:
        print(
            f"  {label:<12} {m.depot_term:>14,.0f} {m.copick_term:>14,.0f} {m.proxy:>14,.0f} "
            f"{m.avg_travel_per_order:>18,.1f} {math.test_orders:>8}"
        )
    print()
    print("Incremental delta check (exact O(n) d_reloc/d_swap vs brute-force proxy recompute):")
    print(f"  max |delta - brute force| over 100 random moves: {resp.accuracy.delta_max_abs_error:.2e}")
    corr = resp.accuracy.proxy_exact_pearson_r
    corr_s = "n/a" if corr is None else f"{corr:.3f}"
    print(f"Proxy vs exact held-out travel Pearson r across {resp.accuracy.proxy_layouts_evaluated} layouts: {corr_s}")
    print("  (r near 1.0 means improving the proxy reliably improves true pick travel)")

    if resp.sample_routes:
        r0 = resp.sample_routes[0]
        print(
            f"\nSample route (order {r0.order_index}, {r0.strategy}): "
            f"{len(r0.stops)} picks, distance {r0.distance:.1f}, "
            f"path points {len(r0.path)}"
        )

    # ------------------------------------------------------------- map
    best_name = resp.best_solver
    best = np.asarray(resp.best_loc, dtype=int)
    moved = resp.moved_skus
    print("\n" + "=" * 100)
    print(f"WAREHOUSE MAP - {best_name.upper()} vs SNAPSHOT  ({len(moved)} moved SKUs, cap {math.k_eff})")
    print("=" * 100)
    print("Legend: glyph shows SKU popularity ('.' low -> '@' high), '*' = moved from snapshot, "
          "'xx' = removed slot")
    print("        grid columns = aisle, rows = depth from front (y=1) to back")
    print()

    buckets = popularity_buckets(np.asarray(resp.sku_frequencies, dtype=float))
    left_lines = render_warehouse(wh, loc0, loc0, buckets, "SNAPSHOT", use_color)
    right_lines = render_warehouse(wh, best, loc0, buckets, f"BEST ({best_name.upper()})", use_color)
    left_plain = render_warehouse(wh, loc0, loc0, buckets, "SNAPSHOT", False)
    grid_w = max(len(x) for x in left_plain) + 1
    for ln, rn, lp in zip(left_lines, right_lines, left_plain):
        pad = " " * max(0, grid_w - len(lp))
        print(f"{ln}{pad}| {rn}")
    print(f"{' ' * grid_w}| depot (0,0) is at the front-left; cross aisle at y=0")
    print(f"Warehouse front / cross aisle {'=' * 31}")

    # ------------------------------------------------------------- move list
    print("\nTop moved SKUs (sorted by pick frequency):")
    print(f"  {'SKU':>4} {'freq':>6}  {'from slot':<24} -> {'to slot':<20} {'d0 change':>12}")
    for mv in moved[:10]:
        old_desc = (
            slot_label(wh, mv.from_slot) if mv.from_active else f"s{mv.from_slot:03d} (removed)"
        )
        new_desc = slot_label(wh, mv.to_slot)
        name = f" {mv.sku_name}" if mv.sku_name else ""
        print(
            f"  {mv.sku_id:>4} {int(mv.frequency):>6}  {old_desc + name:<24} -> "
            f"{new_desc:<20} {mv.d0_change:>+12.1f}"
        )
    if len(moved) > 10:
        print(f"  ... and {len(moved) - 10} more moved SKUs")

    alns_res = next((r for r in resp.results if r.solver == "alns"), None)
    if alns_res is not None:
        print("\nALNS adaptive operator weights (final):")
        print("  destroy:", alns_res.extra.get("destroy_w"))
        print("  repair :", alns_res.extra.get("repair_w"))
        print(f"  rejected repairs: {alns_res.extra.get('rejects')}")

    best_res = next(r for r in resp.results if r.solver == best_name)
    print("\n" + "=" * 100)
    print(f"SUMMARY: best held-out layout = {best_name} | "
          f"travel {ref_travel:,.0f} -> {best_res.travel:,.0f} "
          f"({100 * (best_res.travel / ref_travel - 1):+.1f}%) | "
          f"moves {best_res.moves}/{math.k_eff}")
    print("=" * 100)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
