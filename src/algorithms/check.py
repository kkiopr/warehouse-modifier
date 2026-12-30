import numpy as np
from scipy.stats import pearsonr
try:
    from .core import Warehouse, Catalog, abc_snapshot, travel
    from .solver import Problem, _State, initial_layout, vns, alns
except ImportError:  # direct script execution from src/algorithms
    from core import Warehouse, Catalog, abc_snapshot, travel
    from solver import Problem, _State, initial_layout, vns, alns


def valid(P, loc):
    ok_unique = len(set(loc.tolist())) == P.n
    ok_active = bool(P.wh.active[loc].all())
    ok_cap = P.moves(loc) <= P.K_eff
    return ok_unique and ok_active and ok_cap


wh = Warehouse(16, 25)
cat = Catalog(300, 8, seed=0)
train = cat.orders(3000, seed=1)
loc0 = abc_snapshot(wh, train.f, seed=0)
P = Problem(wh, train, loc0, K=60)
rng = np.random.default_rng(0)

# 1) incremental deltas == brute force
st = _State(P, loc0)
errs = []
for _ in range(200):
    i, j = rng.integers(P.n, size=2)
    if i != j:
        d = st.d_swap(i, j)
        l2 = st.loc.copy(); l2[i], l2[j] = l2[j], l2[i]
        errs.append(abs(d - (P.proxy(l2) - P.proxy(st.loc))))
    empt = np.where(wh.active & (st.occ == -1))[0]
    t = int(empt[rng.integers(len(empt))]); i = int(rng.integers(P.n))
    d = st.d_reloc(i, t)
    l2 = st.loc.copy(); l2[i] = t
    errs.append(abs(d - (P.proxy(l2) - P.proxy(st.loc))))
print(f"[1] max |delta - brute force| over 400 moves: {max(errs):.2e}")

# 2) proxy vs exact route cost across random perturbations of the snapshot
test = cat.orders(3000, seed=2)
px, tr = [], []
for s in range(40):
    l = abc_snapshot(wh, train.f, seed=s, noise=0.05 + 0.02 * s)
    px.append(P.proxy(l)); tr.append(travel(wh, l, test))
print(f"[2] proxy vs exact-travel Pearson r over 40 layouts: {pearsonr(px, tr)[0]:.3f}")

# 3) solver outputs are valid, and never worse than the start on the proxy
for K in (10, 60):
    P = Problem(wh, train, loc0, K=K)
    init = initial_layout(P)
    for name, fn in (("vns", vns), ("alns", alns)):
        out, info = fn(P, init, time_limit=3, seed=0)
        print(f"[3] K={K:<3} {name:<4} valid={valid(P, out)} moves={P.moves(out):<3} "
              f"proxy {P.proxy(init):.0f} -> {P.proxy(out):.0f}  iters={info['iters']}")

# 4) capacity-down: forced moves, and overflow detection
wh2 = wh.with_inactive(wh.last_aisles_mask(3))
P2 = Problem(wh2, train, loc0, K=5)
init2 = initial_layout(P2)
print(f"[4] capacity -3 aisles: forced={len(P2.forced)} K_eff={P2.K_eff} "
      f"init valid={valid(P2, init2)} moves={P2.moves(init2)}")
wh3 = wh.with_inactive(wh.last_aisles_mask(8))
P3 = Problem(wh3, train, loc0, K=50)
print(f"[4] capacity -8 aisles: overflow={P3.overflow} SKUs (should be >0) -> initial_layout={initial_layout(P3)}")
