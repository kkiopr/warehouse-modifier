"""Shared optimization service used by both the HTTP API and the terminal dashboard."""
from __future__ import annotations

import time
from typing import Any

import numpy as np

from algorithms import (
    Problem,
    abc_snapshot,
    alns,
    initial_layout,
    travel,
    travel_per_order,
    vns,
)
from algorithms.solver import _State
from backend.app.schemas import (
    AccuracyInfo,
    LayoutMetrics,
    MathInfo,
    MoveDetail,
    OptimizeRequest,
    OptimizeResponse,
    SolverResult,
    WarehouseLayout,
)
from backend.app.services.layout import warehouse_from_layout
from backend.app.services.routes import routes_for_order_set
from backend.app.services.scenario import ScenarioError, build_scenario_data


class OptimizationError(ValueError):
    """Raised when an optimization request cannot be run."""


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _proxy_terms(P: Problem, loc: np.ndarray) -> tuple[float, float]:
    depot = float(2.0 * (P.f * P.d0[loc]).sum())
    Dl = P.D[np.ix_(loc, loc)]
    copick = float(P.lam * 0.5 * (P.A * Dl).sum())
    return depot, copick


def _structurally_valid(wh, loc: np.ndarray, n_skus: int) -> bool:
    return len(set(loc.tolist())) == n_skus and bool(wh.active[loc].all())


def _layout_metrics(
    P: Problem,
    wh,
    test,
    loc: np.ndarray,
    label: str,
    ref_travel: float | None,
    start_proxy: float,
) -> LayoutMetrics:
    n = P.n
    unique = len(set(loc.tolist())) == n
    active = len(loc) == n and bool(wh.active[loc].all())
    feasible = unique and active
    moves = int((loc != P.loc0).sum())
    if not feasible:
        return LayoutMetrics(
            label=label,
            feasible=False,
            valid=False,
            moves=moves,
            loc=[int(x) for x in loc],
        )
    depot, copick = _proxy_terms(P, loc)
    proxy = depot + copick
    tr = travel(wh, loc, test)
    per_order = travel_per_order(wh, loc, test)
    return LayoutMetrics(
        label=label,
        feasible=True,
        valid=moves <= P.K_eff,
        moves=moves,
        proxy=proxy,
        depot_term=depot,
        copick_term=copick,
        proxy_improvement_pct=float(100.0 * (proxy / start_proxy - 1.0)) if start_proxy else None,
        travel=tr,
        travel_vs_reference_pct=(
            float(100.0 * (tr / ref_travel - 1.0)) if ref_travel else None
        ),
        avg_travel_per_order=float(per_order.mean()) if len(per_order) else 0.0,
        loc=[int(x) for x in loc],
    )


def _delta_accuracy(P: Problem, init: np.ndarray, seed: int, n_checks: int = 100) -> float:
    st = _State(P, init)
    rng = np.random.default_rng(seed)
    max_err = 0.0
    for _ in range(n_checks):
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
    return float(max_err)


def _proxy_exact_correlation(
    wh,
    P: Problem,
    train,
    test,
    layouts: list[np.ndarray],
) -> tuple[float | None, int]:
    proxies: list[float] = []
    exacts: list[float] = []
    active_count = int(wh.active.sum())
    # Add perturbed snapshots to give a wider range of layouts for the correlation.
    if P.n <= active_count:
        for s in range(16):
            layouts.append(abc_snapshot(wh, train.f, seed=100 + s, noise=0.05 + 0.01 * s))
    for lay in layouts:
        if lay is None or not _structurally_valid(wh, lay, P.n):
            continue
        proxies.append(P.proxy(lay))
        exacts.append(travel(wh, lay, test))
    if len(proxies) < 2:
        return None, len(proxies)
    px = np.asarray(proxies, dtype=float)
    tx = np.asarray(exacts, dtype=float)
    if np.std(px) == 0 or np.std(tx) == 0:
        return None, len(proxies)
    return float(np.corrcoef(px, tx)[0, 1]), len(proxies)


def _move_details(
    layout: WarehouseLayout,
    wh,
    P: Problem,
    best_loc: np.ndarray,
    frequencies: np.ndarray,
) -> list[MoveDetail]:
    moved = np.where(best_loc != P.loc0)[0]
    moved = moved[np.argsort(-frequencies[moved], kind="stable")]
    details: list[MoveDetail] = []
    for idx in moved:
        i = int(idx)
        old = int(P.loc0[i])
        new = int(best_loc[i])
        sku = layout.sku_catalog[i]
        from_active = bool(wh.active[old])
        details.append(
            MoveDetail(
                sku_id=i,
                sku_name=sku.name,
                sku_category=sku.category,
                frequency=float(frequencies[i]),
                from_slot=old,
                to_slot=new,
                from_aisle=int(wh.aisle[old]) if from_active else None,
                from_depth=int(wh.y[old]) if from_active else None,
                to_aisle=int(wh.aisle[new]),
                to_depth=int(wh.y[new]),
                from_active=from_active,
                d0_change=float(P.d0[new] - P.d0[old]),
                forced=not from_active,
            )
        )
    return details


def run_experiment(req: OptimizeRequest) -> OptimizeResponse:
    layout = req.warehouse
    try:
        scenario_data = build_scenario_data(layout, req.scenario)
    except ScenarioError as exc:
        raise OptimizationError(str(exc)) from exc

    wh = warehouse_from_layout(layout)
    train = scenario_data.train
    test = scenario_data.test
    loc0 = np.asarray(layout.loc0, dtype=int)
    P = Problem(wh, train, loc0, K=req.K, lam=req.lam)
    init = initial_layout(P)
    if init is None:
        raise OptimizationError(
            f"infeasible: {P.overflow} SKUs cannot fit into {int(wh.active.sum())} active slots"
        )

    snapshot_ok = _structurally_valid(wh, loc0, P.n)
    start_proxy = P.proxy(init)
    init_metrics = _layout_metrics(P, wh, test, init, "forced_init", None, start_proxy)
    assert init_metrics.travel is not None
    ref_travel = init_metrics.travel
    if snapshot_ok:
        snap_metrics_proxy = _layout_metrics(P, wh, test, loc0, "snapshot", None, start_proxy)
        if snap_metrics_proxy.travel is not None:
            ref_travel = snap_metrics_proxy.travel

    baselines: dict[str, LayoutMetrics] = {}
    baselines["snapshot"] = _layout_metrics(
        P, wh, test, loc0, "snapshot", ref_travel, start_proxy
    )
    baselines["forced_init"] = _layout_metrics(
        P, wh, test, init, "forced_init", ref_travel, start_proxy
    )

    full_abc: np.ndarray | None = None
    if P.n <= int(wh.active.sum()):
        full_abc = abc_snapshot(wh, train.f, seed=0, noise=0.0)
        baselines["full_abc"] = _layout_metrics(
            P, wh, test, full_abc, "full_abc", ref_travel, start_proxy
        )

    solver_fns = {"vns": vns, "alns": alns}
    results: list[SolverResult] = []
    for solver_name in req.solvers:
        fn = solver_fns[solver_name]
        t0 = time.perf_counter()
        out, info = fn(P, init, time_limit=req.time_limit, seed=req.seed)
        elapsed = time.perf_counter() - t0
        out = np.asarray(out, dtype=int)
        if not _structurally_valid(wh, out, P.n) or P.moves(out) > P.K_eff:
            raise OptimizationError(f"solver {solver_name!r} returned an invalid layout")
        metrics = _layout_metrics(
            P, wh, test, out, solver_name, ref_travel, start_proxy
        )
        results.append(
            SolverResult(
                **metrics.model_dump(),
                solver=solver_name,
                k_eff=P.K_eff,
                iterations=int(info.get("iters", 0)),
                elapsed_seconds=float(elapsed),
                extra=_jsonable(info),
            )
        )

    best = min(results, key=lambda r: r.travel if r.travel is not None else float("inf"))
    assert best.loc is not None
    best_loc = np.asarray(best.loc, dtype=int)

    frequencies = train.f
    moved = _move_details(layout, wh, P, best_loc, frequencies)

    sample_routes = []
    if req.sample_routes > 0:
        sample_routes = routes_for_order_set(
            wh,
            best_loc,
            test,
            sku_names=[s.name for s in layout.sku_catalog],
            max_orders=req.sample_routes,
        )

    layouts_for_corr = [loc0 if snapshot_ok else None, init, full_abc]
    layouts_for_corr.extend(np.asarray(r.loc, dtype=int) for r in results if r.loc is not None)
    corr, n_corr = _proxy_exact_correlation(
        wh, P, train, test, [x for x in layouts_for_corr if x is not None]
    )

    test_seed = req.scenario.test_seed if req.scenario.test_seed is not None else req.scenario.seed + 1
    scenario_summary = {
        "resolved_deltas": scenario_data.resolved_deltas,
        "sku_multipliers": [float(x) for x in scenario_data.sku_multipliers],
        "train_orders": train.n_orders,
        "test_orders": test.n_orders,
        "train_seed": req.scenario.seed,
        "test_seed": test_seed,
        "mean_size": req.scenario.mean_size,
        "p_cat": req.scenario.p_cat,
        "text": req.scenario.text,
    }

    math_info = MathInfo(
        pitch=wh.pitch,
        lam=P.lam,
        k=P.K,
        forced_count=len(P.forced),
        k_eff=P.K_eff,
        active_slots=int(wh.active.sum()),
        total_slots=wh.n_slots,
        n_skus=P.n,
        train_orders=train.n_orders,
        test_orders=test.n_orders,
    )

    return OptimizeResponse(
        warehouse=layout,
        scenario=req.scenario,
        scenario_summary=scenario_summary,
        math=math_info,
        sku_frequencies=[float(x) for x in frequencies],
        baselines=baselines,
        results=results,
        best_solver=best.solver,
        best_loc=[int(x) for x in best_loc],
        moved_skus=moved,
        accuracy=AccuracyInfo(
            delta_max_abs_error=_delta_accuracy(P, init, req.seed),
            proxy_exact_pearson_r=corr,
            proxy_layouts_evaluated=n_corr,
        ),
        sample_routes=sample_routes,
    )
