"""Move-capped slotting solvers that start from the CURRENT snapshot.

Both solvers minimise a fast proxy objective (delta-evaluable):

    F(loc) = 2 * sum_i f_i * d0[loc_i]  +  lam * sum_{i<j} A_ij * D[loc_i, loc_j]

(trip-to-depot cost + co-pick distance), subject to a hard cap: at most K SKUs may
sit in a different slot than in the snapshot. Final layouts are judged with the exact
route evaluator on held-out orders (see bench.py), not with this proxy.
"""
from __future__ import annotations

import time
import numpy as np

try:
    from .core import Warehouse, OrderSet
except ImportError:  # direct script execution from src/algorithms
    from core import Warehouse, OrderSet


class Problem:
    def __init__(self, wh: Warehouse, train: OrderSet, loc0: np.ndarray, K: int, lam: float = 0.3):
        self.wh, self.f, self.A = wh, train.f, train.A
        self.loc0 = loc0.copy()
        self.n = len(loc0)
        self.K = K
        self.lam = lam
        self.D, self.d0 = wh.D, wh.d0
        self.forced = np.where(~wh.active[loc0])[0]  # SKUs sitting in removed slots
        self.K_eff = max(K, len(self.forced))  # cap can't be below the forced moves
        self.overflow = max(0, self.n - int(wh.active.sum()))  # SKUs that cannot fit at all
        cdf = np.cumsum(self.f + 1e-9)
        self.f_cdf = cdf / cdf[-1]

    def proxy(self, loc: np.ndarray) -> float:
        Dl = self.D[np.ix_(loc, loc)]
        return float(2 * (self.f * self.d0[loc]).sum() + self.lam * 0.5 * (self.A * Dl).sum())

    def contrib(self, loc: np.ndarray) -> np.ndarray:
        Dl = self.D[np.ix_(loc, loc)]
        return 2 * self.f * self.d0[loc] + self.lam * (self.A * Dl).sum(1)

    def moves(self, loc: np.ndarray) -> int:
        return int((loc != self.loc0).sum())


# ---------------------------------------------------------------- repair (greedy insertion)
def repair(P: Problem, loc: np.ndarray, removed, rng, mode="greedy"):
    """Re-insert `removed` SKUs (loc == -1) into free active slots, respecting the move cap.

    Returns a full layout, or None if the cap/capacity makes this attempt infeasible.
    """
    loc = loc.copy()
    placed_mask = loc >= 0
    free = P.wh.active.copy()
    free[loc[placed_mask]] = False
    budget = P.K_eff - int(((loc != P.loc0) & placed_mask).sum())
    pending = list(removed)
    if mode == "random":
        rng.shuffle(pending)
    else:
        pending.sort(key=lambda i: -P.f[i])
    placed_idx = np.where(placed_mask)[0]
    placed_loc = loc[placed_idx]
    for i in pending:
        free_slots = np.where(free)[0]
        if len(free_slots) == 0:
            return None
        if budget <= 0:  # no moves left: SKU must return to its snapshot slot
            o = P.loc0[i]
            if not free[o]:
                return None
            slot = o
        else:
            c = 2 * P.f[i] * P.d0[free_slots]
            if len(placed_idx):
                c = c + P.lam * (P.D[np.ix_(free_slots, placed_loc)] @ P.A[i, placed_idx])
            if mode == "noisy":
                c = c * (1 + rng.uniform(-0.25, 0.25, len(c)))
            slot = int(free_slots[np.argmin(c)])
        if slot != P.loc0[i]:
            budget -= 1
        loc[i] = slot
        free[slot] = False
        placed_idx = np.append(placed_idx, i)
        placed_loc = np.append(placed_loc, slot)
    return loc


def initial_layout(P: Problem, seed=0):
    """Snapshot with forced moves applied (SKUs in removed slots re-homed greedily)."""
    if P.overflow > 0:
        return None
    loc = P.loc0.copy()
    if len(P.forced) == 0:
        return loc
    loc[P.forced] = -1
    return repair(P, loc, P.forced, np.random.default_rng(seed), "greedy")


# ---------------------------------------------------------------- VNS
class _State:
    def __init__(self, P: Problem, loc: np.ndarray):
        self.P = P
        self.loc = loc.copy()
        self.occ = np.full(P.wh.n_slots, -1, dtype=int)
        self.occ[self.loc] = np.arange(P.n)
        self.moved = int((self.loc != P.loc0).sum())
        self.cost = P.proxy(self.loc)

    def copy(self):
        s = object.__new__(_State)
        s.P, s.loc, s.occ, s.moved, s.cost = self.P, self.loc.copy(), self.occ.copy(), self.moved, self.cost
        return s

    # relocate SKU i to empty slot t
    def d_reloc(self, i, t):
        P, loc = self.P, self.loc
        s = loc[i]
        return 2 * P.f[i] * (P.d0[t] - P.d0[s]) + P.lam * (P.A[i] @ (P.D[t, loc] - P.D[s, loc]))

    def m_reloc(self, i, t):
        l0 = self.P.loc0[i]
        return self.moved - (self.loc[i] != l0) + (t != l0)

    def do_reloc(self, i, t, d):
        s = self.loc[i]
        self.moved = self.m_reloc(i, t)
        self.occ[s], self.occ[t], self.loc[i] = -1, i, t
        self.cost += d

    # swap SKUs i and j
    def d_swap(self, i, j):
        P, loc = self.P, self.loc
        si, sj = loc[i], loc[j]
        diff = P.D[sj, loc] - P.D[si, loc]
        d = 2 * P.f[i] * (P.d0[sj] - P.d0[si]) + 2 * P.f[j] * (P.d0[si] - P.d0[sj])
        d += P.lam * (P.A[i] @ diff - P.A[j] @ diff + 2 * P.A[i, j] * P.D[si, sj])
        return d

    def m_swap(self, i, j):
        l0 = self.P.loc0
        si, sj = self.loc[i], self.loc[j]
        return self.moved - (si != l0[i]) - (sj != l0[j]) + (sj != l0[i]) + (si != l0[j])

    def do_swap(self, i, j, d):
        si, sj = self.loc[i], self.loc[j]
        self.moved = self.m_swap(i, j)
        self.loc[i], self.loc[j] = sj, si
        self.occ[si], self.occ[sj] = j, i
        self.cost += d


def _pick_sku(P: Problem, rng):
    """Half uniform, half frequency-biased: high-volume SKUs matter most under a tight cap."""
    if rng.random() < 0.5:
        return int(rng.integers(P.n))
    return min(int(np.searchsorted(P.f_cdf, rng.random())), P.n - 1)


def _local_search(st: _State, rng, samples, deadline):
    P = st.P
    improved = True
    while improved and time.time() < deadline:
        improved = False
        empties = np.where(P.wh.active & (st.occ == -1))[0]
        for _ in range(samples):
            if len(empties) == 0:
                break
            i = _pick_sku(P, rng)
            t = int(empties[rng.integers(len(empties))])
            if st.m_reloc(i, t) > P.K_eff:
                continue
            d = st.d_reloc(i, t)
            if d < -1e-9:
                st.do_reloc(i, t, d)
                empties = np.where(P.wh.active & (st.occ == -1))[0]
                improved = True
        for _ in range(samples):
            i, j = _pick_sku(P, rng), _pick_sku(P, rng)
            if i == j or st.m_swap(i, j) > P.K_eff:
                continue
            d = st.d_swap(i, j)
            if d < -1e-9:
                st.do_swap(i, j, d)
                improved = True


def _shake(st: _State, rng, k):
    P = st.P
    done, tries = 0, 0
    while done < 2 * k and tries < 200:
        tries += 1
        if rng.random() < 0.5:
            empties = np.where(P.wh.active & (st.occ == -1))[0]
            if len(empties) == 0:
                continue
            i, t = int(rng.integers(P.n)), int(empties[rng.integers(len(empties))])
            if st.m_reloc(i, t) <= P.K_eff:
                st.do_reloc(i, t, st.d_reloc(i, t))
                done += 1
        else:
            i, j = rng.integers(P.n, size=2)
            if i != j and st.m_swap(i, j) <= P.K_eff:
                st.do_swap(i, j, st.d_swap(i, j))
                done += 1


def vns(P: Problem, init: np.ndarray, time_limit=10.0, seed=0, kmax=4, samples=300):
    rng = np.random.default_rng(seed)
    deadline = time.time() + time_limit
    cur = _State(P, init)
    _local_search(cur, rng, samples, deadline)
    best = cur.copy()
    it, k = 0, 1
    while time.time() < deadline:
        it += 1
        cand = cur.copy()
        _shake(cand, rng, k)
        _local_search(cand, rng, samples, deadline)
        if cand.cost < cur.cost - 1e-9:
            cur, k = cand, 1
            if cur.cost < best.cost - 1e-9:
                best = cur.copy()
        else:
            k = 1 if k >= kmax else k + 1
    return best.loc.copy(), {"iters": it, "proxy": P.proxy(best.loc)}


# ---------------------------------------------------------------- Adaptive LNS
def alns(P: Problem, init: np.ndarray, time_limit=10.0, seed=0, q_frac=(0.02, 0.10)):
    rng = np.random.default_rng(seed)
    deadline = time.time() + time_limit
    cur = init.copy()
    cur_cost = P.proxy(cur)
    best, best_cost = cur.copy(), cur_cost
    destroy_ops = ["random", "worst", "related", "misplaced"]
    repair_ops = ["greedy", "random", "noisy"]
    wd, wr = np.ones(4), np.ones(3)
    sd, sr = np.zeros(4), np.zeros(3)
    ud, ur = np.zeros(4), np.zeros(3)
    T0 = 3e-4 * cur_cost
    start = time.time()
    it = rejects = 0
    while time.time() < deadline:
        it += 1
        frac = (time.time() - start) / max(time_limit, 1e-9)
        T = T0 * (1 - frac) + 1e-12
        q = int(rng.integers(max(2, int(q_frac[0] * P.n)), max(3, int(q_frac[1] * P.n)) + 1))
        di = rng.choice(4, p=wd / wd.sum())
        ri = rng.choice(3, p=wr / wr.sum())
        if destroy_ops[di] == "random":
            removed = rng.choice(P.n, q, replace=False)
        elif destroy_ops[di] == "worst":
            c = P.contrib(cur) + 1e-9
            removed = rng.choice(P.n, q, replace=False, p=c / c.sum())
        elif destroy_ops[di] == "related":
            seed_sku = int(rng.integers(P.n))
            removed = np.argsort(P.D[cur[seed_sku], cur], kind="stable")[:q]
        else:  # misplaced: SKUs too far for their frequency AND SKUs squatting on near slots
            s_rank = np.argsort(np.argsort(P.d0[cur], kind="stable"))
            r_rank = np.argsort(np.argsort(-P.f, kind="stable"))
            mis = (s_rank - r_rank) + rng.normal(0, 0.05 * P.n, P.n)
            order = np.argsort(mis)
            h = q // 2
            removed = np.concatenate([order[-h:], order[: q - h]])
        partial = cur.copy()
        partial[removed] = -1
        new = repair(P, partial, removed, rng, repair_ops[ri])
        ud[di] += 1
        ur[ri] += 1
        if new is None:
            rejects += 1
            continue
        new_cost = P.proxy(new)
        delta = new_cost - cur_cost
        score = 0
        if new_cost < best_cost - 1e-9:
            best, best_cost, score = new.copy(), new_cost, 5
            cur, cur_cost = new, new_cost
        elif delta < -1e-9:
            cur, cur_cost, score = new, new_cost, 3
        elif delta > 0 and rng.random() < np.exp(-delta / T):
            cur, cur_cost, score = new, new_cost, 1
        elif delta <= 0:
            cur, cur_cost = new, new_cost
        sd[di] += score
        sr[ri] += score
        if it % 50 == 0:  # adaptive operator weights (a simple bandit-style update)
            wd = 0.8 * wd + 0.2 * (sd / np.maximum(ud, 1) + 0.1)
            wr = 0.8 * wr + 0.2 * (sr / np.maximum(ur, 1) + 0.1)
            sd[:], sr[:], ud[:], ur[:] = 0, 0, 0, 0
    return best, {"iters": it, "rejects": rejects, "proxy": best_cost,
                  "destroy_w": dict(zip(destroy_ops, np.round(wd / wd.sum(), 2))),
                  "repair_w": dict(zip(repair_ops, np.round(wr / wr.sum(), 2)))}
