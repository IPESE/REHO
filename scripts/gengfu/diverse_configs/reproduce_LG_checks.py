"""
reproduce_LG_checks.py
======================

Recomputes every loss / gain (L, G) number reported on 2026-12-16 and 2026-12-17, also the negative results, and
compares it with the saved pickles. No REHO. Nothing is overwritten. Used by 03_reproduce_LG_checks.ipynb.

    compute_pool(key)       one pool: draws, sweep with at most 3 designs, unlimited search (stage 1 + stage 2), searches on
                            10000 draws, test on fresh draws, single designs, "both tails lower" search
    compute_redispatch(j)   one job of alpha_blend_redispatch.py (same call as its __main__)
    compute_diagnostics(c)  re-dispatch numbers that were only printed: mean effect, direct REHO check, import of G0-01
    compute_all()           all of the above in parallel processes
    diff(a, b)              largest numeric difference and all non-numeric mismatches of two nested results
    reported_tables(R)      the tables of the two reports, recomputed, next to the numbers as they were reported
    manifest()              seeds, sha256 of inputs and code, versions

The chain of alpha_LG_unlimited_20.pickle was run from scripts outside the project. It has two stages and the second one
starts from the solutions of the first, so both are needed to get the same weights:

    stage 1   Search(draws seed 42) -> sweep, front, quadrant, DE check; quadrant on 10000 draws (seed 4242)
    max3      alpha_blend.alpha_LG_sweep on the same 1000 draws
    stage 2   alpha_blend_unlimited.run(start = max3) -> saved; quadrant on 10000 draws started from stages 1 and 2 -> saved
    fresh     saved blends on 10000 other draws (seed 777) + 200 paired bootstrap samples (seed 0)

python reproduce_LG_checks.py <new reference.pickle>      (about 20 min; refuses to overwrite)
"""

import contextlib
import hashlib
import io
import json
import os
import pickle
import platform
import sys
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.abspath(os.path.join(HERE, '..', '..'))
sys.path[:0] = [p for p in (HERE, SCRIPTS_DIR, os.path.join(SCRIPTS_DIR, 'uncertainty')) if p not in sys.path]

import numpy as np
import pandas as pd

import alpha_blend as ab
import alpha_blend_redispatch as abr
import alpha_blend_unlimited as abu
import challenge_configurations as cc
import energy_storage_distributions as esd

XLSX = os.path.join(SCRIPTS_DIR, 'uncertainty', 'energy_storage_parameters.xlsx')
FIG_DIR = os.path.join(HERE, '..', 'talk_2026-12', 'figures_LG')                       # originals, only read
DISTRICTS = ['Urban', 'HighRise', 'LowRise', 'Countryside']
ROOT = abr.RESULTS_ROOT                                                                   # env GENGFU_RESULTS_ROOT
POOLS = {**{(d, 'QUICK'): f'{ROOT}/{d}10_quick_cp0.01' for d in DISTRICTS}, ('LowRise', 'FULL'): f'{ROOT}/LowRise10_unc_storage'}
REDISPATCH_PICKLE = f'{ROOT}/LowRise10_unc_storage/operation_grid/alpha_LG_redispatch_LowRise.pickle'
REFERENCE_RUN = f'{ROOT}/LG_reproducibility/LG_checks_reference.pickle'                    # written by write_outputs
REFERENCE_VALUES = 'results/LG_reproducibility/LG_reference_values.json'                  # in git: numbers of 2026-12-17
TOL_SAME = 1e-9                     # same machine, same versions: identical
TOL_OTHER = {'L': 0.05, 'G': 0.05, 'TOTEX_mean': 0.05, 'TOTEX_median': 0.05, 'TOTEX_lo': 0.05, 'TOTEX_hi': 0.05}   # CHF/m2/yr
REDISPATCH_JOBS = [(c, k, 'fit1000') for c in abr.CASES for k in ('baseline', 'envelope', 'grid')] + \
                  [(c, k, 'fit10000') for c in abr.CASES for k in ('baseline', 'envelope')]
SEEDS = {'draws_fit': (42, 1000), 'draws_search_10000': (4242, 10000), 'draws_fresh': (777, 10000),
         'search': 0, 'differential_evolution': 1, 'bootstrap_fresh': (0, 200),
         'redispatch_fit1000': (42, 1000), 'redispatch_fit10000': (777, 10000), 'redispatch_holdout': (20261217, 10000),
         'redispatch_bootstrap': (3, 1000)}
NOTE_FRONT = 'Preliminary: QUICK pools (10–11 designs), 1000 draws'
NOTE_REDISPATCH = ('1000 draws, fixed capacities; re-dispatch = cheapest stored REHO dispatch at the drawn tariffs. '
                   'Solver noise (max_iter 2) about 0.1–0.3 CHF/m²/yr.')
TITLES_REDISPATCH = {'storage': 'Storage costs + tariffs uncertain (14 designs)', 'PVHP': 'PV / HP costs + tariffs uncertain (16 designs)'}
DELTA = ['TOTEX_mean', 'TOTEX_lo', 'TOTEX_hi', 'L', 'G']


def path(f):
    return os.path.join(HERE, f)


# ---------------------------------------------------------------------------------------------------------------------
# calculations
# ---------------------------------------------------------------------------------------------------------------------
def distributions():
    with contextlib.redirect_stdout(io.StringIO()):
        return esd.build_distribution_dict(esd.load_parameters(XLSX, abr.ALIASES), percentiles=(0.025, 0.975))


def pool_draws(key):
    """{(seed, n): {'cost', 'capex'}} = TOTEX and CAPEX of every design and draw with baseline dispatch, and the anchor."""
    df, D, out = pd.read_pickle(path(POOLS[key] + '/summary_df.pickle')), distributions(), {}
    for s in ('draws_fit', 'draws_search_10000', 'draws_fresh'):
        seed, n = SEEDS[s]
        with contextlib.redirect_stdout(io.StringIO()):
            ch = cc.challenge_configurations_under_uncertainty(D, df, n_runs=n, seed=seed, operation='baseline',
                                                               initial_operation='baseline', postprocess_dir=SCRIPTS_DIR)
        out[s] = {k: ch['per_draw'][k] for k in ('cost', 'capex')}
    return out, df.xs('baseline', level='context')['TOTEX_kpi'].idxmin()


def fresh_test(table, cost):
    """Fixed blends (rows of table, first row = anchor) on fresh draws: KPIs, difference to the anchor, bootstrap shares."""
    names = list(cost.index)
    W = table[names].to_numpy(float)
    W, X = W / W.sum(axis=1, keepdims=True), cost.to_numpy()
    t = pd.DataFrame(abu.kpis(W, X), index=table.index, columns=abu.COLS)
    for c in DELTA:
        t[f'd{c}'] = t[c] - t[c].iloc[0]
    seed, n = SEEDS['bootstrap_fresh']
    g, B = np.random.default_rng(seed), []
    for _ in range(n):
        y = abu.kpis(W, X[:, g.integers(0, X.shape[1], X.shape[1])])
        B.append((y[:, abu.L_] - y[0, abu.L_], y[:, abu.G_] - y[0, abu.G_]))
    B = np.array(B)
    t['sd_dL'], t['sd_dG'] = B[:, 0].std(axis=0), B[:, 1].std(axis=0)
    t['share_both_better'] = ((B[:, 0] < 0) & (B[:, 1] > 0)).mean(axis=0)
    return t


def single_designs(draws, anchor):
    """Every single design minus the anchor, on the three sets of draws."""
    t = {}
    for s, d in draws.items():
        k = abr.kpi_table(d['cost'])
        t[s] = (k - k.loc[anchor])[DELTA].assign(inside_quadrant=lambda x: (x['L'] < 0) & (x['G'] > 0))
    return pd.concat(t, names=['draws', 'design'])


def both_tails(draws, anchor):
    """Blend with the smallest max(change of P2.5, change of P97.5) against the anchor; value 0 = only the anchor itself."""
    s = abu.Search(draws['draws_fit']['cost'], n_random=9000, n_starts=6)
    e = np.eye(s.n)[s.names.index(anchor)]
    lo, hi = abu.COLS.index('TOTEX_lo'), abu.COLS.index('TOTEX_hi')
    k0, X3 = abu.kpis(e, s.X)[0], draws['draws_fresh']['cost'].loc[s.names].to_numpy()
    p, v, hits = s.solve(lambda K: np.maximum(K[:, hi] - k0[hi], K[:, lo] - k0[lo]), [(1, 0, 1), (0, 1, 1), (0, 0, 1), (.5, .5, 1)])
    return {'value': v, 'starts_same_value': hits, 'row': s.row(p),
            'd_fit': dict(zip(abu.COLS, abu.kpis(p, s.X)[0] - k0)),
            'd_fresh': dict(zip(abu.COLS, abu.kpis(p, X3)[0] - abu.kpis(e, X3)[0]))}


def compute_pool(key):
    """Everything for one pool. 'saved' has the content of alpha_LG_unlimited_20.pickle (without the run time)."""
    draws, a = pool_draws(key)
    cost, cost10 = draws['draws_fit']['cost'], draws['draws_search_10000']['cost']
    # sweep with at most 3 designs = alpha_LG_sweep_20.pickle
    lg = ab.alpha_LG_sweep({'per_draw': draws['draws_fit']}, None, anchor=a, district=key[0])
    max3 = {k: v for k, v in lg.items() if k != 'figures'}
    # stage 1
    s = abu.Search(cost)
    one = {'sweep': abu.unlimited_LG_sweep(s), 'front': abu.lg_front(s, a), 'quadrant': abu.quadrant(s, a)}
    L0, G0 = abr.kpi_table(cost).loc[a, ['L', 'G']]
    L, G = abu.L_, abu.G_
    de = {'min_L': abu.de_check(s, lambda K: K[:, L]), 'max_G': -abu.de_check(s, lambda K: -K[:, G]),
          'max_G_capL0': -abu.de_check(s, lambda K: -K[:, G] + 20 * np.maximum(K[:, L] - L0, 0)),
          't': -abu.de_check(s, lambda K: np.maximum(K[:, L] / L0 - 1, 1 - K[:, G] / G0))}
    one['quadrant_10000'] = abu.quadrant(abu.Search(cost10, n_random=6000, n_starts=5), a)
    # stage 2
    saved = {**abu.run(cost, a, max3=max3['sweep']), 'max3': max3['sweep'], 'de': de}
    s2 = abu.Search(cost10, n_random=6000, n_starts=6)
    abu.add_starts(s2, one['quadrant'], one['quadrant_10000'], saved['quadrant'], saved['front'])
    abu.quadrant(s2, a)                                                     # first pass; the second starts from it
    saved['quadrant_10000'] = abu.quadrant(s2, a)
    # tests that were only printed
    fresh = draws['draws_fresh']['cost']
    names = list(saved['designs'].index)
    return {'anchor': a, 'draws': draws, 'max3': max3, 'stage1': one, 'saved': saved,
            'fresh': {q: fresh_test(saved[q], fresh) for q in ('quadrant', 'quadrant_10000')},
            'single_designs': single_designs(draws, a), 'both_tails': both_tails(draws, a),
            'corr': pd.DataFrame(np.corrcoef(cost), index=names, columns=names)}


def compute_redispatch(job):
    case, kind, fit = job
    return abr.run_one(case, kind) if fit == 'fit1000' else abr.run_one(case, kind, 10000, 777, front=False)


def compute_diagnostics(case):
    """Draws and TOTEX tables of the re-dispatch, and the checks that were only printed."""
    M, draws, totex = abr.load_grid(case), {}, {}
    for s in ('redispatch_fit1000', 'redispatch_fit10000', 'redispatch_holdout'):
        seed, n = SEEDS[s]
        draws[s], base = abr.baseline_totex(case, n, seed)
        totex[s], chosen = abr.totex_cases(M, draws[s], base)
        if s == 'redispatch_fit1000':
            out = {'mean_effect': pd.DataFrame({k: (v - totex[s]['baseline']).mean(axis=1) for k, v in totex[s].items()}),
                   'dispatch_shares': chosen, 'kpis': pd.concat({k: abr.kpi_table(v) for k, v in totex[s].items()})}
            ref = M['totex']['baseline_only'].loc[base.index].to_numpy()
            out['max_diff_to_operation_grid'] = float(np.abs(base.to_numpy() - ref).max())
    g = M['records'].loc[abr.ANCHOR].loc['grid'][['RT_run', 'FI_run', 'import', 'export']]
    return {**out, 'draws': draws, 'totex': totex, 'direct_check': abr.check_direct(M), 'anchor_import_kWh_m2': g}


def _run(threads, n_workers, fun, jobs):
    """One process per job with a fixed number of BLAS threads (read by numpy when the child process imports it)."""
    names = ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS')
    old = {k: os.environ.get(k) for k in names}
    os.environ.update({k: str(threads) for k in names})
    try:
        with ProcessPoolExecutor(n_workers) as ex:
            return dict(zip(jobs, ex.map(fun, jobs)))
    finally:
        for k, v in old.items():
            os.environ.pop(k) if v is None else os.environ.update({k: v})


def compute_all(threads=(3, 2), workers=None):
    """threads = BLAS threads per process for (pools, re-dispatch), as in the original runs. workers = processes at the
    same time (default 5 and 8 as in the original runs, or env LG_WORKERS); fewer only saves memory, every job is
    independent, so the results do not depend on it."""
    w = workers or int(os.environ.get('LG_WORKERS', 0)) or None
    return {'pools': _run(threads[0], w or 5, compute_pool, list(POOLS)),
            'redispatch': _run(threads[1], w or 8, compute_redispatch, REDISPATCH_JOBS),
            'diagnostics': _run(threads[1], min(w or 2, 2), compute_diagnostics, list(abr.CASES))}


# ---------------------------------------------------------------------------------------------------------------------
# comparison
# ---------------------------------------------------------------------------------------------------------------------
def diff(a, b, where=''):
    """{'max': largest absolute numeric difference, 'n': compared numbers, 'other': list of non-numeric mismatches}."""
    out = {'max': 0.0, 'n': 0, 'other': []}

    def num(x, y, w):
        x, y = np.asarray(x, float), np.asarray(y, float)
        if x.shape != y.shape:
            out['other'].append(f'{w}: shape {x.shape} / {y.shape}')
            return
        if not np.array_equal(np.isnan(x), np.isnan(y)):
            out['other'].append(f'{w}: NaN pattern')
        d = np.where(x == y, 0.0, np.abs(x - y))
        out['n'] += x.size
        if x.size:
            out['max'] = max(out['max'], float(np.nanmax(np.r_[0.0, d.ravel()])))

    def walk(x, y, w):
        if isinstance(x, dict):
            if not isinstance(y, dict) or set(x) != set(y):
                out['other'].append(f'{w}: keys differ')
                return
            for k in x:
                walk(x[k], y[k], f'{w}/{k}')
        elif isinstance(x, pd.DataFrame):
            if not isinstance(y, pd.DataFrame) or list(x.columns) != list(y.columns) or len(x) != len(y):
                out['other'].append(f'{w}: table layout differs')
                return
            walk(list(x.index), list(y.index), f'{w}/index')
            for c in x.columns:
                walk(x[c].tolist(), y[c].tolist(), f'{w}/{c}')
        elif isinstance(x, pd.Series):
            walk(x.to_dict(), y.to_dict(), w)
        elif isinstance(x, (list, tuple, np.ndarray)):
            x, y = list(x), list(y)
            if len(x) != len(y):
                out['other'].append(f'{w}: length differs')
            elif all(isinstance(v, (int, float, np.number, np.bool_)) for v in x + y):
                num(x, y, w)
            else:
                for i, (u, v) in enumerate(zip(x, y)):
                    walk(u, v, f'{w}[{i}]')
        elif isinstance(x, (int, float, np.number, np.bool_)) and isinstance(y, (int, float, np.number, np.bool_)):
            num(x, y, w)
        elif x != y:
            out['other'].append(f'{w}: {x!r} / {y!r}')

    walk(a, b, where)
    return out


def compare_saved(R):
    """Recomputed results against the pickles of the original runs (one row per pickle)."""
    rows = {}
    for key, f in POOLS.items():
        r, name = R['pools'][key], ' '.join(key)
        p = path(f + '/alpha_LG_sweep_20.pickle')
        if os.path.exists(p):
            rows[f'{name}: alpha_LG_sweep_20'] = diff(pd.read_pickle(p), r['max3'])
        old = pd.read_pickle(path(f + '/alpha_LG_unlimited_20.pickle'))
        rows[f'{name}: alpha_LG_unlimited_20'] = diff({k: v for k, v in old.items() if k != 'time'}, r['saved'])
    old = pd.read_pickle(path(REDISPATCH_PICKLE))
    for j in REDISPATCH_JOBS:
        rows['re-dispatch ' + ' '.join(j)] = diff(old[j], R['redispatch'][j])
    t = pd.DataFrame(rows).T
    t['identical'] = [m == 0 and not o for m, o in zip(t['max'], t['other'])]
    return t


def image_diff(a, b):
    """Largest pixel difference of two PNG files (0-255), or a text if the size differs."""
    from matplotlib.image import imread
    x, y = imread(a), imread(b)
    return float(np.abs(x - y).max() * 255) if x.shape == y.shape else f'size {x.shape[:2]} / {y.shape[:2]}'


# ---------------------------------------------------------------------------------------------------------------------
# numbers as they were reported (posts of 2026-12-17), never computed here
# ---------------------------------------------------------------------------------------------------------------------
KEYS = list(POOLS)
REPORTED_QUADRANT = pd.DataFrame(
    [[-0.25, 0.14, 6.6, -0.07, 0.04], [-0.37, 0.19, 2.2, -0.03, 0.02], [-0.20, 0.16, 1.6, -0.03, 0.03],
     [-0.04, 0.04, 1.9, -0.09, 0.10], [-0.24, 0.19, 2.1, -0.03, 0.03]],
    index=KEYS, columns=['dL_1000', 'dG_1000', 'd_mean', 'dL_10000', 'dG_10000'])
REPORTED_FRESH = pd.DataFrame(
    [[-0.07, 0.04, -0.17, 0.09, 6.6, 96], [-0.03, 0.02, -0.05, 0.06, 1.6, 94], [-0.03, 0.03, -0.01, 0.03, 1.2, 50],
     [-0.09, 0.10, -0.11, 0.05, 1.2, 97], [-0.03, 0.03, -0.01, 0.05, 1.3, 47]],
    index=KEYS, columns=['dL_search', 'dG_search', 'dL_fresh', 'dG_fresh', 'd_mean', 'share_both_better_%'])
REPORTED_SINGLE = {(('LowRise', 'QUICK'), 'G5-01'): -0.03, (('LowRise', 'FULL'), 'G5-05'): -0.14}        # dL, 1000 draws
REPORTED_REDISPATCH = pd.DataFrame(
    [[20.87, 14.92, 27.48, 6.74, 5.83] + [np.nan] * 6,
     [25.36, 19.40, 31.91, 6.67, 5.84, -0.06, -0.23, 0.11, 0.02, -0.14, 0.15],
     [20.89, 14.29, 27.96, 7.20, 6.48] + [np.nan] * 6,
     [22.99, 16.29, 30.06, 7.18, 6.59, -0.01, -0.06, 0.08, 0.11, 0.03, 0.13],
     [23.24, 16.62, 30.20, 7.05, 6.53, -0.15, -0.22, -0.08, 0.05, -0.05, 0.09]],
    index=['storage G0-01', 'storage A (balanced)', 'PVHP G0-01', 'PVHP B (max_G)', 'PVHP C (balanced)'],
    columns=['TOTEX_mean', 'TOTEX_lo', 'TOTEX_hi', 'L', 'G', 'dL', 'dL_lo', 'dL_hi', 'dG', 'dG_lo', 'dG_hi'])
REPORTED_ANCHOR = pd.DataFrame([[6.85, 6.82, 5.55, 5.60], [7.43, 7.40, 6.17, 6.21]], index=['storage', 'PVHP'],
                               columns=['L_baseline', 'L_redispatch', 'G_baseline', 'G_redispatch'])
REPORTED_WEIGHTS = {
    'quadrant': {('Urban', 'QUICK'): '61 G2-05, 37 G2-04, 1 G2-03',
                 ('HighRise', 'QUICK'): '26 G2-05, 24 G2-01, 23 G2-02, 20 G5-03, 6 G4-01, 1 G3-01',
                 ('LowRise', 'QUICK'): '49 G5-01, 22 G2-02, 19 G0-01, 10 G4-01',
                 ('Countryside', 'QUICK'): '74 G5-01, 18 G2-02, 8 G4-01',
                 ('LowRise', 'FULL'): '58 G2-02, 23 G5-08, 19 G7-04'},
    'quadrant_10000': {('Urban', 'QUICK'): '62 G2-05, 36 G2-04, 2 G5-03', ('HighRise', 'QUICK'): '94 G5-02, 4 G2-04',
                       ('Countryside', 'QUICK'): '77 G2-02, 16 G4-01, 4 G5-01, 3 G1-01'}}
REPORTED_WEIGHTS_REDISPATCH = {('storage', 'balanced'): '80.7 G5-08, 11.0 G2-08, 5.1 G2-09, 1.5 G1-02',
                               ('PVHP', 'max_G'): '38.1 G2-05, 29.4 G7-06, 24.6 G3-01, 6.3 G2-02',
                               ('PVHP', 'balanced'): '59.2 G2-05, 21.5 G7-06, 15.8 G2-02, 2.0 G2-04, 1.5 G1-02'}


def _weights(row, names, decimals, least):
    w = sorted(((100 * float(row[n]), n) for n in names), reverse=True)
    return ', '.join(f'{v:.{decimals}f} {n}' for v, n in w if v >= least)


def reported_tables(R):
    """{name: (recomputed, reported)} for the numeric tables and a table of the blend weights."""
    P, b, out = R['pools'], 'balanced', {}
    q = {k: (P[k]['saved']['quadrant'].loc[b], P[k]['saved']['quadrant_10000'].loc[b], P[k]['fresh']['quadrant_10000'].loc[b]) for k in KEYS}
    out['best compromise, 1000 and 10000 draws'] = (pd.DataFrame(
        [[x['dL'], x['dG'], x['d_mean'], y['dL'], y['dG']] for x, y, _ in q.values()], index=KEYS,
        columns=REPORTED_QUADRANT.columns).astype(float), REPORTED_QUADRANT)
    out['blends of the 10000-draw search on fresh draws'] = (pd.DataFrame(
        [[y['dL'], y['dG'], z['dL'], z['dG'], y['d_mean'], 100 * z['share_both_better']] for _, y, z in q.values()], index=KEYS,
        columns=REPORTED_FRESH.columns).astype(float), REPORTED_FRESH)
    s = {k: P[k[0]]['single_designs'].loc[('draws_fit', k[1]), 'L'] for k in REPORTED_SINGLE}
    out['single designs that pass on 1000 draws, dL'] = (pd.DataFrame({'dL': s}).astype(float), pd.DataFrame({'dL': REPORTED_SINGLE}))
    rows = {}
    for n in REPORTED_REDISPATCH.index:
        r = R['redispatch'][n.split()[0], 'envelope', 'fit1000']
        rows[n] = r['holdout_designs'].loc['G0-01'] if 'G0-01' in n else \
            r['holdout'].loc['quadrant ' + n[n.index('(') + 1:-1]]
    out['re-dispatch, blends on fresh draws'] = (pd.DataFrame(rows).T.reindex(columns=REPORTED_REDISPATCH.columns).astype(float),
                                                 REPORTED_REDISPATCH)
    a = {c: {f'{k}_{n}': R['redispatch'][c, kind, 'fit1000']['designs'].at['G0-01', k] for k in 'LG'
             for n, kind in (('baseline', 'baseline'), ('redispatch', 'envelope'))} for c in abr.CASES}
    out['re-dispatch, G0-01 on 1000 draws'] = (pd.DataFrame(a).T[REPORTED_ANCHOR.columns].astype(float), REPORTED_ANCHOR)
    w = {}
    for q, t in REPORTED_WEIGHTS.items():
        for k, v in t.items():
            w[(q, ' '.join(k))] = (_weights(P[k]['saved'][q].loc[b], P[k]['saved']['designs'].index, 0, 1), v)
    for (c, k), v in REPORTED_WEIGHTS_REDISPATCH.items():
        r = R['redispatch'][c, 'envelope', 'fit1000']
        w[('re-dispatch', f'{c} {k}')] = (_weights(r['quadrant'].loc[k], r['designs'].index, 1, 1.45), v)
    return out, pd.DataFrame(w, index=['recomputed', 'reported']).T


def decimals(reported, c):
    """Number of decimals used in the report for column c."""
    return 0 if c.endswith('%') else 1 if c == 'd_mean' else 2


def check_reported(new, reported):
    """Table of True / False: does the recomputed number round to the reported one (half a unit of the last decimal)?"""
    return pd.DataFrame({c: [np.isnan(r) or abs(n - r) <= 0.5 * 10.0 ** -decimals(reported, c) + 1e-9
                             for n, r in zip(new[c], reported[c])] for c in reported}, index=reported.index)


def statements(R):
    """The sentences of the reports that are not in a table: name -> (recomputed, reported)."""
    P, D, E, t = R['pools'], R['diagnostics'], R['redispatch'], {}
    gain, curve = [], {}
    for k in KEYS:
        s = P[k]['saved']
        for d, sign in (('L', 1), ('G', -1)):
            o, n = s['max3'][d], s['sweep'][d]
            a = n.index.to_numpy()
            gain.append(float(((1 - a) * o['TOTEX_mean'] + sign * a * o[d] - n['objective']).max()))
            curve[k, d] = (n[['L', 'G', 'TOTEX_mean']] - o[['L', 'G', 'TOTEX_mean']]).abs().max().round(2).tolist()
    t['largest gain of the objective without the limit of 3 designs'] = (round(max(gain), 3), 0.012)
    t['largest change of the curves (LowRise, direction L): L, G, mean'] = (curve[('LowRise', 'QUICK'), 'L'], [0.13, 0.16, 0.21])
    t['designs in the blend at alpha = 1, direction L, at most'] = (max(int(P[k]['saved']['sweep']['L']['n_designs'].iloc[-1]) for k in KEYS), 3)
    hit = {(k, d) for k in KEYS for (_, d), v in P[k]['single_designs']['inside_quadrant'].items() if v}
    stable = {h for h in hit if P[h[0]]['single_designs'].xs(h[1], level='design')['inside_quadrant'].all()}
    t['single designs inside the quadrant in at least one set of draws'] = (
        sorted(f'{a} {b} {d}' for (a, b), d in hit), ['LowRise FULL G5-05', 'LowRise QUICK G5-01'])
    t['single designs inside the quadrant in all three sets'] = (len(stable), 0)
    t['blend with lower P2.5 AND lower P97.5 than G0-01 (5 pools)'] = (
        sorted({P[k]['both_tails']['row']['blend'] for k in KEYS}), ['100.0% G0-01'])
    c = P[('HighRise', 'QUICK')]['corr'].loc['G0-01'].min()
    t['HighRise: smallest correlation with G0-01'] = (round(float(c), 3), '>= 0.97')
    for k, v in zip(KEYS, (2.7, 1.2, 0.3, 0.0)):
        s = P[k]['saved']
        t[f'{k[0]}: largest reduction of P97.5 in direction L'] = (
            round(float(s['designs'].at['G0-01', 'TOTEX_hi'] - s['sweep']['L']['TOTEX_hi'].min()), 2), v)
    q = {k: (P[k]['saved']['quadrant'].loc['balanced'] - P[k]['saved']['quadrant'].loc['anchor', DELTA].reindex(
        P[k]['saved']['quadrant'].columns))[['TOTEX_lo', 'TOTEX_hi']].astype(float).round(2).tolist() for k in KEYS}
    t['best compromise (1000 draws): extra P2.5, P97.5 per pool'] = (list(q.values()), 'Urban about 6.6, others 1.5-2.2')
    sig = {j: int(E[j]['holdout']['significant'].sum()) for j in REDISPATCH_JOBS}
    t['re-dispatch: solutions better in L and G, both significant'] = (sum(sig.values()), 0)
    low = {j: int(((E[j]['holdout']['dTOTEX_lo'] < 0) & (E[j]['holdout']['dTOTEX_hi'] < 0)).sum()) for j in REDISPATCH_JOBS}
    t['re-dispatch: solutions with P2.5 and P97.5 below G0-01, fresh draws'] = (sum(low.values()), 0)
    inside = {d for j in REDISPATCH_JOBS if j[1] == 'envelope' for d in E[j]['holdout'].index[E[j]['holdout']['inside_quadrant']] if d.startswith('single')}
    t['re-dispatch: single designs inside the quadrant, fresh draws'] = (sorted(inside), [])
    k = D['storage']['kpis']['G']
    t['G7-03: G with baseline dispatch -> re-dispatch'] = ([round(float(k[x, 'G7-03']), 2) for x in ('baseline', 'envelope')], [3.25, 3.66])
    g = D['storage']['anchor_import_kWh_m2']
    g = g[g['RT_run'] >= 0.2]['import']
    t['G0-01: grid import at RT >= 0.2 [kWh/m2], min and max'] = ([round(float(g.min()), 1), round(float(g.max()), 1)], 'about 23')
    return pd.DataFrame(t, index=['recomputed', 'reported']).T


# ---------------------------------------------------------------------------------------------------------------------
# manifest
# ---------------------------------------------------------------------------------------------------------------------
def sha256(f):
    with open(f, 'rb') as fh:
        return hashlib.file_digest(fh, 'sha256').hexdigest()


def manifest():
    """Seeds, sha256 of every input file and project module that is used, versions."""
    files = [XLSX]
    for f in POOLS.values():
        files += [path(f + '/summary_df.pickle'), path(f + '/alpha_LG_sweep_20.pickle'), path(f + '/alpha_LG_unlimited_20.pickle')]
    for c, f in abr.CASES.items():
        df = pd.read_pickle(path(f + '/summary_df.pickle'))                  # PV / HP data are read from the REHO pickles
        files += [path(f + '/summary_df.pickle'), path(f'{f}/operation_blend/operation_blend_n1000_s42_{c}.pickle'),
                  path(f'{f}/operation_grid/operation_grid_n1000_s42_{c}_refined_all.pickle'),
                  *(path(f"{f}/{str(s).split('__')[0]}.pickle") for s in df['scenario'])]
    files += [path(REDISPATCH_PICKLE), os.path.join(FIG_DIR, 'response_table.pickle')]
    import challenge_operation_blend, plot_results, uncertainty_bpvhp, uncertainty_postprocess      # noqa: F401 (hashed below)
    code = [m.__file__ for m in list(sys.modules.values()) if (getattr(m, '__file__', None) or '').startswith(SCRIPTS_DIR)]
    rel = lambda f: os.path.relpath(f, SCRIPTS_DIR).replace(os.sep, '/')
    import matplotlib
    import scipy
    return {'seeds': SEEDS,
            'inputs_sha256': {rel(f): sha256(f) for f in dict.fromkeys(map(os.path.abspath, files)) if os.path.exists(f)},
            'code_sha256': {rel(f): sha256(f) for f in sorted(set(map(os.path.abspath, code)))},
            'versions': {'python': platform.python_version(), 'numpy': np.__version__, 'scipy': scipy.__version__,
                         'pandas': pd.__version__, 'matplotlib': matplotlib.__version__, 'platform': platform.platform()},
            'blas_threads_per_process': {'pools': 3, 'redispatch': 2}}


# ---------------------------------------------------------------------------------------------------------------------
# outputs of a run from scratch (notebook 01, step 5) and comparison with the numbers of 2026-12-17 (notebook 03)
# ---------------------------------------------------------------------------------------------------------------------
def write_outputs(R):
    """The pickles that notebook 02 reads, from compute_all(): alpha_LG_sweep_20 / alpha_LG_unlimited_20 per pool,
    the re-dispatch pickle and the reference run (draws and every number). Existing files are kept."""
    out = []
    for key, f in POOLS.items():
        for name, obj in (('alpha_LG_sweep_20', R['pools'][key]['max3']), ('alpha_LG_unlimited_20', R['pools'][key]['saved'])):
            p = path(f'{f}/{name}.pickle')
            if not os.path.exists(p):
                out.append(save_new(obj, p))
    for p, obj in ((path(REDISPATCH_PICKLE), R['redispatch']), (path(REFERENCE_RUN), {**R, 'manifest': manifest()})):
        if not os.path.exists(p):
            out.append(save_new(obj, p))
    return out


VALUE_COLUMNS = ['TOTEX_mean', 'TOTEX_median', 'TOTEX_lo', 'TOTEX_hi', 'L', 'G']


def reference_values(R):
    """Small, version-independent summary of a reference run: per pool and re-dispatch job the KPIs of every design
    and of the quadrant blends (with their weights). Saved as JSON in git (LG_reference_values.json)."""
    def tab(df, blend=False):
        cols = [c for c in VALUE_COLUMNS if c in df.columns] + (['blend'] if blend and 'blend' in df.columns else [])
        return {str(i): {c: (v if isinstance(v, str) else float(v)) for c, v in row.items()} for i, row in df[cols].iterrows()}
    out = {'pools': {}, 'redispatch': {}}
    for k in KEYS:
        s = R['pools'][k]['saved']
        out['pools'][' '.join(k)] = {'anchor': R['pools'][k]['anchor'], 'designs': tab(s['designs']),
                                     'quadrant': tab(s['quadrant'], blend=True)}
    for j in REDISPATCH_JOBS:
        r = R['redispatch'][j]
        out['redispatch'][' '.join(j)] = {'designs': tab(r['designs']), 'quadrant': tab(r['quadrant'], blend=True)}
    return out


def compare_reference_values(R, ref=None):
    """Recomputed run against LG_reference_values.json. One row per number: absolute difference and the tier it
    passes ('same machine' <= TOL_SAME, 'other machine' <= TOL_OTHER, else 'differs'); missing designs are listed
    (another machine can find other designs, so other G-codes)."""
    ref = ref or json.load(open(path(REFERENCE_VALUES), encoding='utf-8'))
    new = reference_values(R)
    rows = []
    for part in ('pools', 'redispatch'):
        for key, r in ref[part].items():
            n = new[part].get(key, {})
            for tbl in ('designs', 'quadrant'):
                for i, vals in r[tbl].items():
                    for c, v in vals.items():
                        x = n.get(tbl, {}).get(i, {}).get(c)
                        if isinstance(v, str):
                            d, tier = (None, 'same' if x == v else ('missing' if x is None else 'differs'))
                        elif x is None:
                            d, tier = None, 'missing'
                        else:
                            d = abs(x - v)
                            tier = 'same machine' if d <= TOL_SAME else 'other machine' if d <= TOL_OTHER.get(c, 0.05) else 'differs'
                        rows.append({'part': part, 'key': key, 'table': tbl, 'row': i, 'column': c, 'reference': v,
                                     'recomputed': x, 'abs_diff': d, 'tier': tier})
    return pd.DataFrame(rows)


def save_new(obj, f):
    """Pickle to a new file; never overwrites."""
    os.makedirs(os.path.dirname(os.path.abspath(f)), exist_ok=True)
    with open(f, 'xb') as fh:
        pickle.dump(obj, fh)
    return f


if __name__ == '__main__':
    target = os.path.abspath(sys.argv[1])
    if os.path.exists(target):
        raise FileExistsError(target)
    RES = compute_all()
    RES['manifest'] = manifest()
    print('saved', save_new(RES, target))
