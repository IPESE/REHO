# Diverse configurations under uncertainty (branch `gengfu`)

Three generic functions on top of REHO:

| File | Function | What it does |
|---|---|---|
| `diverse_configs/generate_config.py` | `generate_config()` | Generates a pool of diverse district configurations at the **baseline** context (TOTEX optimum, SS maximum, MGA, SS targets, tariffs, technology sets, forced sizes), selects N diverse ones, then fixes their capacities (`fix_units`) and re-runs each under the 3 economic contexts (only the operation is re-optimised). Returns the dataframe for the Monte-Carlo pipeline + figures. |
| `diverse_configs/challenge_configurations.py` | `challenge_configurations_under_uncertainty()` | Paired Monte Carlo (all uncertain parameters) on that dataframe: CAPEX-TOTEX / CAPEX-SS (median, 95 % interval, clouds, clouds per context operation), probabilistic ranking of the designs on TOTEX, SS and GU separately (shown), choice on TOTEX only, regret, adaptability and lock-in. |
| `diverse_configs/price_robust_blend.py` | `blend_under_price_uncertainty()`, `reduce_price_band()` | Monte Carlo on the electricity prices only (RT, FI; other parameters at their median): TOTEX / SS band per design, blends of designs that trade mean TOTEX against the width ΔT of the 95 % TOTEX band, around A = TOTEX optimum. |

Notebooks in `diverse_configs/` (run in this order):
- `01_how_to_generate_configurations.ipynb`: every REHO result from scratch (4 QUICK district pools, LowRise pools for the storage and the PV/HP list, Monte Carlo, operation grid, L/G sweeps); `RUN = True` starts REHO (about 11–12 h), each step skips what exists.
- `02_results_plots_LG_4districts.ipynb`: figures and tables of the L/G analysis from the files of 01 (no REHO).
- `03_reproduce_LG_checks.ipynb`: verification only; recomputes everything without REHO and compares with the numbers of 2026-12-17 (`results/LG_reproducibility/LG_reference_values.json`).

## Settings that matter for the results

- **Economic contexts** (`DEFAULT_CONTEXTS`): attractive RT 0.20 / FI 0.15, baseline 0.30 / 0.10, harsh 0.40 / 0.02 CHF/kWh.
  (Before 2026-12-01 harsh was wrongly RT 0.04: context runs and summaries made before that date use the wrong harsh.)
- **Comfort penalty** (`comfort_penalty`, default 0.01 CHF per °C below comfort per hour per m² ERA, sent to REHO as
  `T_penality = 0.01 × ERA` of each building). REHO's own default is 3 CHF/°C/h per building, which lets buildings
  above ~15 000 m² ERA be under-heated in the optimum. Folders made with the REHO default need
  `reho_settings={'comfort_penalty': None}` to be reopened.
- **Operations**: capacities are fixed per design; in each context REHO re-optimises the dispatch (battery, rSOC,
  heat pump timing, export). In the Monte Carlo the three context operations of a design are re-priced at the same
  drawn prices; by default (`operation='baseline'`, decided 2026-12-02) every design always uses its baseline-context dispatch, so all designs follow the same operating rule; `'best'` (cheapest of them in each draw) is kept only as a sensitivity check, in both functions.
- **KPIs are never combined**: SS and GU only serve to generate diverse configurations. The final choice is on TOTEX
  (highest P(best TOTEX)); the rankings on TOTEX, SS and GU are shown separately. No blend of designs in
  `challenge_configurations`.
- **α** in `price_robust_blend`: objective (1 − α)·mean TOTEX + α·ΔT, α = weight of the robustness term (α = 0 → A).

## Known limitations

- `DW_params = {'max_iter': 2}`: the district decomposition is not checked for convergence (project rule: 4–6).
  A design optimised for a context was once found more expensive in that context than another design, which points
  to non-convergence. Check key results with `max_iter = 6`.
- QUICK lever set (16 pool designs) and 10-building subsets (representative of each district's roof/ERA and demand
  per m², egids fixed in the cases notebook).
- Mean TOTEX and ΔT of a blend are linear in the weights: with α the blend jumps between designs; `reduce_price_band`
  shows the intermediate blends.

## Setup

1. REHO of this branch = v2.2.0 + the `GWP_OP` objective (operational GWP only, used for the SS maximum).
   Install it from the repository root, and make sure no other `reho` is installed in the same environment:

   ```
   pip install --extra-index-url https://pypi.ampl.com -e .
   pip install seaborn            # needed by scripts/uncertainty_postprocess.py, not a REHO dependency
   ```

2. Solver: `generate_config()` uses Gurobi through AMPL by default (AMPL Gurobi module + licence).
   Without Gurobi, pass `reho_settings={'solver': 'highs'}` (much slower).

## Inputs used by the notebooks

- `results/district_candidates_qbuildings.pickle`: buildings of the candidate districts (no QBuildings database connection needed)
- `../uncertainty/energy_storage_parameters.xlsx` + `energy_storage_distributions.py`: uncertainty distributions
- `../uncertainty_postprocess.py`: Monte-Carlo pipeline (`get_results`, `sample_uncertainty_draws`, `compute_uncertain_economics`)

## Reproduce the results from scratch

Needed: Python 3.12; this REHO (`pip install -e .` from the repository root, see Setup); AMPL with the Gurobi module
(`ampl-module-gurobi` 20260908 = Gurobi 13.0.3) and a licence; pandas 3.0.5, numpy 2.1.3, scipy 1.18.1, matplotlib 3.11.1,
plotly 7.0.0, amplpy 0.15.2, jupyter. Nothing from `results/` is needed except the inputs listed above (in git).

1. `01_how_to_generate_configurations.ipynb`: set `RUN = True`, run all cells. Output folder `diverse_configs/results_repro/`.
2. `02_results_plots_LG_4districts.ipynb`: set `GENGFU_RESULTS_ROOT = 'results_repro'` in the first code cell, run all.
3. `03_reproduce_LG_checks.ipynb`: same root, `RUN = True`; it lists every number and the tolerance it meets.

What to expect:
- Same Gurobi version and the solver settings of `generate_config.DEFAULT_REHO` (threads 20, seed 0, MIP gap 1e-4; the
  settings of the original runs, made explicit) and the same CPU type: the same numbers (tier *same machine*, 1e-9).
  Two REHO runs with the same inputs on the reference PC give identical results (checked 2026-12-23).
- Another Gurobi version or CPU: costs within the MIP gap; a degenerate optimum can give another design or dispatch,
  and then the selection (G-codes) and blend weights can differ. The conclusions are compared at the reported precision.
- Every REHO input of a folder (buildings, weather, costs, decomposition, comfort penalty, solver settings) is stored in
  its `settings.pickle` with the package versions; a folder refuses to be reused with other inputs.

Results are not versioned (`scripts/` is ignored by git); add changes to the code with `git add -f`.
