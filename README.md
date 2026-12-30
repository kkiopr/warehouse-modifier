# Warehouse Modifier

Move-capped warehouse slotting optimization: reposition at most `K` SKUs to reduce
pick travel after demand shifts, using VNS and ALNS over a fast proxy objective
and an exact comb-layout route evaluator.

## Requirements

- Python 3.10+
- `pip install -r requirements.txt`

## Run

From `warehouse-modifier/`:

```bash
# Unit tests
python -m unittest discover -s tests -v

# Correctness / sanity checks
python src/algorithms/check.py

# Terminal dashboard (warehouse map, metrics, math)
python src/terminal_dashboard.py --time-limit 2 --K 60
python src/terminal_dashboard.py --capacity-down 3 --K 40 --no-color

# Benchmark (time limit per solver in seconds)
python src/benchmark.py 2
```

## Layout

- `src/algorithms/core.py` — warehouse geometry, synthetic demand, exact travel evaluator
- `src/algorithms/solver.py` — proxy objective, incremental state, repair, VNS, ALNS
- `src/algorithms/check.py` — validation script
- `src/terminal_dashboard.py` — terminal visualization and diagnostics
- `src/benchmark.py` — benchmark runner
- `tests/test_algorithms.py` — unit tests
