"""
alpha_blend_redispatch.py
=========================

Loss / gain (L, G) of the designs and their blends when the OPERATION follows the tariffs of every Monte-Carlo draw
(user decision 2026-12-17). Capacities stay fixed. No REHO run: only the stored re-dispatches of operation_grid.py
(fix_units runs on the RT x FI nodes) are used. Existing modules are imported, not changed.

    L = P97.5 - median (possible loss), G = median - P2.5 (possible gain) of the TOTEX over the draws [CHF/m2/yr]

TOTEX of design d at draw r, always with the same sampled CAPEX (TOTEX_b = MC pipeline, baseline dispatch):

    baseline   TOTEX_b[d, r]
    envelope   TOTEX_b[d, r] + min_k (OPEX_k(r) - OPEX_b(r)) / ERA      k = every stored dispatch of d (nodes + 3 contexts)
    grid       TOTEX_b[d, r] + sum_g w_rg (OPEX_g(r) - OPEX_b(r)) / ERA  operation_grid.mc_case (Delaunay blend of 3 nodes)
    chord      lower bound: linear interpolation of the optimal OPEX of the nodes, each at its OWN tariffs

Why the envelope is the main case: every stored dispatch is feasible for the fixed design at any tariff, so the cheapest
one at the drawn tariffs is a real operation and an UPPER bound of the true re-dispatch cost. It switches regime instead
of averaging two regimes (the Delaunay blend smears the rSOC on / off step near FI / RT = 0.5). The optimal OPEX is
concave in the tariffs, so the chord is a LOWER bound inside the node hull (up to the solver noise of max_iter 2).
Node g02 (FI > RT, arbitrage) is never used. Comfort penalty left out as in the MC pipeline (<= 0.07 CHF/m2/yr).
"""

import contextlib
import io
import os
import pickle
import sys

import numpy as np
import pandas as pd

import alpha_blend_unlimited as abu
import operation_grid as og

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS_DIR = os.path.abspath(os.path.join(HERE, '..', '..'))
# results folder (relative to this file): 'results' = the original runs; notebooks 01-03 set GENGFU_RESULTS_ROOT
# before importing, e.g. 'results_repro' for a run from scratch
RESULTS_ROOT = os.environ.get('GENGFU_RESULTS_ROOT', 'results')
CASES = {'storage': f'{RESULTS_ROOT}/LowRise10_unc_storage', 'PVHP': f'{RESULTS_ROOT}/LowRise10_unc_PVHP_g4fix'}
ANCHOR = 'G0-01'
ALIASES = {'normal': 'normal', 'log-normal': 'lognormal', 'lognormal': 'lognormal', 'log normal': 'lognormal',
           'uniform': 'uniform', 'triangular': 'triangular'}


def load_grid(case):
    f = os.path.join(HERE, CASES[case], 'operation_grid', f'operation_grid_n1000_s42_{case}_refined_all.pickle')
    with open(f, 'rb') as fh:
        return pickle.load(fh)


# ---------------------------------------------------------------------------------------------------------------------
# draws and TOTEX
# ---------------------------------------------------------------------------------------------------------------------
def baseline_totex(case, n_runs, seed):
    """(draws, TOTEX [design x draw]) of the MC pipeline with baseline dispatch; same steps as challenge_operation_blend."""
    sys.path[:0] = [p for p in (SCRIPTS_DIR, os.path.join(SCRIPTS_DIR, 'uncertainty')) if p not in sys.path]
    import challenge_operation_blend as cob
    import energy_storage_distributions as esd
    import generate_config as gc
    import uncertainty_bpvhp as ub
    import uncertainty_postprocess as up
    folder = os.path.join(HERE, CASES[case])
    with contextlib.redirect_stdout(io.StringIO()):
        dists = esd.build_distribution_dict(esd.load_parameters(
            os.path.join(SCRIPTS_DIR, 'uncertainty', 'energy_storage_parameters.xlsx'), ALIASES), percentiles=(0.025, 0.975))
        cfg = ub.add_pv_hp_columns(pd.read_pickle(os.path.join(folder, 'summary_df.pickle')), folder)
        reg = cob._registry_for(ub.mc_registry(up.DEFAULT_TECH_REGISTRY, gc.BATTERY_DAILY_REGISTRY_ENTRY), dists, cfg)
        cfg = cob._complete_designs(cfg, 'baseline')[0].xs('baseline', level='context', drop_level=False)
        params = og.load_blend(folder, case)['settings']['uncertain_params']
        draws = up.sample_uncertainty_draws(dists, N_runs=n_runs, random_seed=seed, corr_factor=cob.DEFAULT_CORR_FACTOR,
                                            sweep_params=params)
        mc = up.normalize_uncertainty_results(up.compute_uncertain_economics(cfg.reset_index(), draws, tech_registry=reg),
                                              tech_registry=reg, normalize_by_ERA=True)
    designs = list(cfg.index.get_level_values('design'))
    return draws, pd.DataFrame(mc['TOTEX_perturbed'].to_numpy().reshape(len(designs), n_runs), index=designs)


def totex_cases(M, draws, base):
    """{'baseline', 'envelope', 'grid', 'chord'} TOTEX tables and the dispatch chosen by the envelope."""
    rt, fi = draws['electricity_retail'].to_numpy(), draws['electricity_feed_in'].to_numpy()
    era, levels, rec = M['settings']['era'], M['settings']['levels'], M['records']
    out = {k: {} for k in ('baseline', 'envelope', 'grid', 'chord')}
    chosen = {}
    for d in base.index:
        r = rec.loc[d]
        b, g = r.loc[('context', 'baseline')], r.loc['grid']
        refined = og.node_points(levels, refine=True)                       # refined nodes whenever they were run
        nodes = refined if refined.index.isin(g.index).all() else og.node_points(levels)
        g = g.loc[nodes.index]
        D = pd.concat([r.loc['context'], g])
        ob = og.opex_at(b, rt, fi)
        dO = np.array([og.opex_at(x, rt, fi) - ob for _, x in D.iterrows()]) / era
        W = og.tri_weights(rt, fi, nodes)[0]
        x = base.loc[d].to_numpy()
        out['baseline'][d] = x
        out['envelope'][d] = x + dO.min(axis=0)
        out['grid'][d] = x + (W * dO[3:].T).sum(axis=1)
        out['chord'][d] = x + (W @ g['Costs_op'].to_numpy(float) - ob) / era
        chosen[d] = pd.Series(D.index[dO.argmin(axis=0)]).value_counts(normalize=True)
    return {k: pd.DataFrame(v).T for k, v in out.items()}, pd.DataFrame(chosen).T.fillna(0)


def check_direct(M):
    """Envelope, grid and chord against direct REHO re-dispatches at 5 draws (kind 'validation', not in the envelope)."""
    era, rows = M['settings']['era'], []
    for d in M['records'].index.get_level_values('design').unique():
        r = M['records'].loc[d]
        if 'validation' not in r.index.get_level_values('kind'):
            continue
        for p, v in r.loc['validation'].iterrows():
            dr = pd.DataFrame({'electricity_retail': [v['RT_run']], 'electricity_feed_in': [v['FI_run']]})
            T, _ = totex_cases(M, dr, pd.DataFrame([[0.0]], index=[d]))
            t = (og.opex_at(v, v['RT_run'], v['FI_run'])
                 - og.opex_at(r.loc[('context', 'baseline')], v['RT_run'], v['FI_run'])) / era
            rows.append({'design': d, 'point': p, 'direct_minus_baseline': t,
                         **{f'{k}_minus_direct': T[k].iloc[0, 0] - t for k in ('envelope', 'grid', 'chord')}})
    return pd.DataFrame(rows).set_index(['design', 'point'])


# ---------------------------------------------------------------------------------------------------------------------
# analysis
# ---------------------------------------------------------------------------------------------------------------------
def kpi_table(X):
    return pd.DataFrame(abu.kpis(np.eye(len(X)), X.to_numpy()), index=X.index, columns=abu.COLS)


def both_tails(search, anchor):
    """Blend with the smallest max(P2.5 - P2.5(anchor), P97.5 - P97.5(anchor)); < 0 = both tails below the anchor.
    The anchor itself gives 0, so the blend must hold at most 90 % of it to count as another solution."""
    i = search.names.index(anchor)
    k0 = abu.kpis(np.eye(search.n)[i], search.X, search.tail)[0]
    lo, hi = abu.COLS.index('TOTEX_lo'), abu.COLS.index('TOTEX_hi')
    fun = lambda K: np.maximum(K[:, lo] - k0[lo], K[:, hi] - k0[hi])
    free = search.solve(fun, [(1, 0, 1), (0, 1, 1), (.5, .5, 1)])
    P = search.P[search.P[:, i] <= 0.9]
    v = fun(abu.kpis(P, search.X, search.tail))
    return {'best': search.row(free[0]), 'value': free[1], 'best_max90': search.row(P[v.argmin()]), 'value_max90': v.min()}


def analyse(cost, anchor=ANCHOR, passes=2, front=True):
    """Both alpha sweeps, front, quadrant and the two-tail check for one TOTEX table."""
    s = abu.Search(cost)
    for _ in range(passes):
        out = {'quadrant': abu.quadrant(s, anchor)}
        if front:
            out.update(sweep=abu.unlimited_LG_sweep(s), front=abu.lg_front(s, anchor))
    out['tails'] = both_tails(s, anchor)
    return {'anchor': anchor, 'designs': kpi_table(cost), **out}


def holdout(w, X, anchor=ANCHOR, n_boot=1000, seed=3):
    """KPIs of fixed blends (rows of w, columns = designs) on draws they were not fitted to, with the difference to the
    anchor and its 95 % paired-bootstrap interval."""
    P = np.vstack([np.eye(len(X))[list(X.index).index(anchor)], w[list(X.index)].to_numpy(float)])
    K = abu.kpis(P, X.to_numpy())
    Y, rng = P @ X.to_numpy(), np.random.default_rng(seed)
    cols = ['L', 'G', 'TOTEX_lo', 'TOTEX_hi']
    j = [abu.COLS.index(c) for c in cols]
    B = []
    for _ in range(n_boot):
        k = abu.kpis(np.eye(len(Y)), Y[:, rng.integers(0, Y.shape[1], Y.shape[1])])[:, j]
        B.append(k[1:] - k[0])
    q = np.quantile(B, [0.025, 0.975], axis=0)
    t = pd.DataFrame(K[1:], index=w.index, columns=abu.COLS)
    for c, i, n in zip(cols, j, range(4)):
        t[f'd{c}'], t[f'd{c}_lo'], t[f'd{c}_hi'] = K[1:, i] - K[0, i], q[0][:, n], q[1][:, n]
    t['inside_quadrant'] = (t['dL'] < 0) & (t['dG'] > 0)
    t['significant'] = (t['dL_hi'] < 0) & (t['dG_lo'] > 0)
    return t


# ---------------------------------------------------------------------------------------------------------------------
# figure
# ---------------------------------------------------------------------------------------------------------------------
LABEL_AT = {('storage', 'G0-01'): (8, -5), ('storage', 'G5-05'): (-13, 14), ('storage', 'G2-02'): (4, -12),
            ('storage', 'G7-03'): (-8, -26), ('storage', 'G2-08'): (-34, 2), ('storage', 'G3-02'): (7, -6),
            ('PVHP', 'G0-01'): (-14, 12), ('PVHP', 'G3-01'): (-10, -24), ('PVHP', 'G2-05'): (-34, 9), ('PVHP', 'G2-02'): (6, -11),
            ('PVHP', 'G2-08'): (7, 0), ('PVHP', 'G0-02'): (7, -5), ('PVHP', 'G2-09'): (7, -9)}


def figure(results, titles, note=''):
    """One panel per pool: every design from baseline dispatch (hollow) to re-dispatch (filled), and the two fronts."""
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    from plot_results import NAVY, RED, STYLE, TEAL
    gold = '#E69F00'
    with plt.rc_context(STYLE):
        fig, axes = plt.subplots(1, len(results), figsize=(6.4 * len(results), 6.4), sharex=True, sharey=True, squeeze=False)
        for ax, (c, r) in zip(axes.flat, results.items()):
            b, e = r['baseline']['designs'], r['envelope']['designs']
            L0, G0 = e.loc[ANCHOR, ['L', 'G']]
            ax.fill_between([0, L0], G0, 12, color=gold, alpha=0.10, lw=0, zorder=0)
            ax.axline((0, 0), slope=1, color='0.8', ls=':', lw=1, zorder=0)
            for k, col in (('baseline', '0.55'), ('envelope', TEAL)):
                f = r[k]['front'].sort_values('L')
                ax.plot(f['L'], f['G'], color=col, lw=2, zorder=2)
            for d in e.index:
                a = d == ANCHOR
                if np.hypot(*(e.loc[d, ['L', 'G']] - b.loc[d, ['L', 'G']])) > 0.15:          # shorter: hidden by the marker
                    ax.annotate('', xy=e.loc[d, ['L', 'G']], xytext=b.loc[d, ['L', 'G']], zorder=4,
                                arrowprops=dict(arrowstyle='-|>', color=RED if a else NAVY, lw=1.2, shrinkA=0, shrinkB=2,
                                                mutation_scale=9))
                ax.scatter(*b.loc[d, ['L', 'G']], s=26, facecolor='white', edgecolor=RED if a else '0.55', zorder=3)
                ax.scatter(*e.loc[d, ['L', 'G']], s=60 if a else 30, color=RED if a else NAVY, zorder=5)
                ax.annotate(d, e.loc[d, ['L', 'G']], xytext=LABEL_AT.get((c, d), (6, -9)), textcoords='offset points', fontsize=8,
                            color=RED if a else '0.3', fontweight='bold' if a else 'normal')
            ax.set_title(titles[c], loc='left', fontweight='bold')
            ax.set_xlabel('L = P97.5 − median, possible loss [CHF/m²/yr]')
            ax.grid(alpha=0.3, lw=0.5)
        axes.flat[0].set_ylabel('G = median − P2.5, possible gain [CHF/m²/yr]')
        axes.flat[0].set_xlim(2, 18.5)
        axes.flat[0].set_ylim(2.5, 10.5)
        h = [Line2D([], [], marker='o', ls='', mfc='white', mec='0.55', label='design, baseline dispatch'),
             Line2D([], [], marker='o', ls='', color=NAVY, label='design, re-dispatch per draw'),
             Line2D([], [], marker='o', ls='', color=RED, ms=8, label=f'{ANCHOR} (TOTEX optimum)'),
             Line2D([], [], color='0.55', lw=2, label='blend front, baseline dispatch'),
             Line2D([], [], color=TEAL, lw=2, label='blend front, re-dispatch'),
             plt.Rectangle((0, 0), 1, 1, color=gold, alpha=0.2, label=f'smaller L AND larger G than re-dispatched {ANCHOR}')]
        fig.suptitle('LowRise: loss and gain with baseline dispatch and with re-dispatch at the drawn tariffs', x=0.01,
                     ha='left', fontsize=13, fontweight='bold', color=NAVY)
        fig.tight_layout(rect=(0, 0.12, 1, 0.98))
        fig.legend(handles=h, loc='lower left', bbox_to_anchor=(0.03, 0.02), ncol=3, frameon=False, fontsize=10)
        fig.text(0.99, 0.003, note, ha='right', va='bottom', fontsize=8, style='italic', color='0.45')
        return fig


# ---------------------------------------------------------------------------------------------------------------------
# complete run
# ---------------------------------------------------------------------------------------------------------------------
def solution_rows(res, anchor=ANCHOR):
    """Weights of every solution worth a holdout test: single designs, quadrant, front inside L <= L0, sweeps, tails."""
    names = list(res['designs'].index)
    out = {f'single {d}': pd.Series(np.eye(len(names))[i], index=names) for i, d in enumerate(names) if d != anchor}
    out.update({f'quadrant {k}': r[names] for k, r in res['quadrant'].iterrows() if k != 'anchor'})
    if 'front' in res:
        out.update({f'front L<={c:.2f}': r[names] for c, r in res['front'].iterrows()})
        out.update({f'sweep {k} a={a:.2f}': r[names] for k, t in res['sweep'].items() for a, r in t.iterrows()})
    out['both tails'] = pd.Series(res['tails']['best'])[names]
    out['both tails, G0-01 <= 90 %'] = pd.Series(res['tails']['best_max90'])[names]
    return pd.DataFrame(out).T.astype(float)


def run_one(case, kind, n_fit=1000, seed_fit=42, n_hold=10000, seed_hold=20261217, front=True):
    """Fit on one set of draws, test on fresh draws of the same xlsx distributions."""
    M = load_grid(case)
    fit, hold = (totex_cases(M, *baseline_totex(case, n, s))[0][kind] for n, s in ((n_fit, seed_fit), (n_hold, seed_hold)))
    res = analyse(fit, front=front)
    res['holdout_designs'] = kpi_table(hold)
    res['holdout'] = holdout(solution_rows(res), hold)
    res['settings'] = dict(case=case, kind=kind, n_fit=n_fit, seed_fit=seed_fit, n_hold=n_hold, seed_hold=seed_hold)
    return res


if __name__ == '__main__':                                                  # python alpha_blend_redispatch.py <out.pickle>
    from concurrent.futures import ProcessPoolExecutor
    target = sys.argv[1]
    if os.path.exists(target):
        raise FileExistsError(target)
    with ProcessPoolExecutor(8) as ex:
        jobs = {(c, k, 'fit1000'): ex.submit(run_one, c, k) for c in CASES for k in ('baseline', 'envelope', 'grid')}
        jobs.update({(c, k, 'fit10000'): ex.submit(run_one, c, k, 10000, 777, front=False)
                     for c in CASES for k in ('baseline', 'envelope')})
        RES = {k: f.result() for k, f in jobs.items()}
    with open(target, 'xb') as fh:
        pickle.dump(RES, fh)
    print('saved', target)
