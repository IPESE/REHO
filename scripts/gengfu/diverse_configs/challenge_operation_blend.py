"""
challenge_operation_blend.py
============================

Monte Carlo with operation blending (supervisor 2026-12-04). New module: challenge_configurations.py and
price_robust_blend.py are NOT changed; their helpers are imported.

    Inputs   uncertainty distributions   {id: {'rv', 'p_lower', 'p_upper', ...}} (energy_storage_parameters.xlsx)
             configurations              summary_df of generate_config(), index (design, context): N designs x 3
                                         context runs (capacities fixed, dispatch re-optimised per context by REHO)
    Outputs  1. per design and MC point: the TOTEX-min operation state among the 3 context dispatches and their
                discrete blends, and which state was chosen
             2. chosen-state shares per design (operation diversity)
             3. TOTEX distribution with the chosen states vs always the baseline dispatch: median, 95 % interval,
                lower / upper tail, skewness (asymmetry)
             4. fixed design x 3 contexts table: CAPEX (fixed), OPEX, TOTEX, import, export, SS
             5. figures: CAPEX-TOTEX cloud of the chosen points + median line, chosen-state shares, TOTEX
                distribution (chosen vs baseline), context table

Method
    TOTEX[d, o, r]: design d, context dispatch o (attractive / baseline / harsh), MC point r, re-priced at the drawn
    parameters by the supervisor's pipeline (compute_uncertain_economics), CHF/m2/yr.
    Operation states s = simplex lattice over the context dispatches with step 1/k (k = 3 -> 10 states:
    3 pure, 6 two-dispatch mixes 2/3-1/3, 1 equal mix). Blend weights w[s, o] >= 0, sum_o w = 1.
        TOTEX[d, s, r] = sum_o w[s, o] TOTEX[d, o, r]
    (exact: at fixed prices OPEX is linear in import / export and CAPEX does not depend on the dispatch).
    Per (d, r): chosen state = argmin_s TOTEX[d, s, r]; ties within tie_tol go to the first state in the preference
    order (pure states first, initial_operation first). Because TOTEX of a blend is a weighted mean of the pure
    states, a blend can only tie with the best pure state, never beat it: the chosen state is always pure up to ties.
    This is reported (share of points where a blend ties the optimum) rather than hidden.
    Control 2026-12-04 (redispatch_control.ipynb): best-of-3 vs a per-point fix_units re-dispatch differs by
    <= 0.14 CHF/m2/yr on LowRise10 (within decomposition noise at max_iter 2).
    SS of a blend = weighted mean of the SS of its dispatches (approximation: the demand also changes slightly).

No REHO call: 1000 points x ~12 designs x 10 states is a few numpy operations.
"""

import copy
import itertools
import os
import pickle
import sys
from fractions import Fraction

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from scipy.stats import skew

from generate_config import BATTERY_DAILY_REGISTRY_ENTRY, TECH_COLOR
from challenge_configurations import DEFAULT_CORR_FACTOR, LAYOUT, _complete_designs

OP_COLOR = {'attractive': '#2ca02c', 'baseline': '#1f4e9c', 'harsh': '#d62728'}
CONTEXT_COLUMNS = {'CAPEX_kpi': 'CAPEX [CHF/m2/yr]', 'OPEX_kpi': 'OPEX [CHF/m2/yr]', 'TOTEX_kpi': 'TOTEX [CHF/m2/yr]',
                   'el_import_kpi': 'Import [kWh/m2/yr]', 'el_export_kpi': 'Export [kWh/m2/yr]', 'SS_kpi': 'SS [%]'}


def operation_states(operations, k=3, initial_operation='baseline'):
    """Simplex lattice with step 1/k over the operations. Returns (W [S x O], names), pure states first
    (initial_operation first), then two-dispatch mixes, then mixes of more dispatches."""
    O = len(operations)
    W = [np.array(c) / k for c in itertools.product(range(k + 1), repeat=O) if sum(c) == k]
    first = operations.index(initial_operation)
    W.sort(key=lambda w: ((w > 0).sum(), 0 if w[first] == 1 else 1, -w[first], tuple(-w)))
    names = []
    for w in W:
        if (w > 0).sum() == 1:
            names.append(operations[int(np.argmax(w))])
        elif np.allclose(w[w > 0], w[w > 0][0]):
            names.append('equal ' + '+'.join(o for o, x in zip(operations, w) if x > 0))
        else:
            names.append(' + '.join(f'{Fraction(x).limit_denominator(k)} {o}' for o, x in zip(operations, w) if x > 0))
    return np.array(W), names


def challenge_operation_blend(uncertainty_distributions, configurations, *, uncertain_params=None, n_runs=1000,
                              seed=42, k=3, tie_tol=1e-6, initial_operation='baseline', tech_registry=None,
                              corr_factor=None, out_dir=None, tag='', postprocess_dir=None):
    """
    Parameters
    ----------
    uncertainty_distributions : dict, see module docstring.
    configurations : summary_df of generate_config() (index levels 'design', 'context').
    uncertain_params : list of parameter ids that are sampled; the others are frozen at their median.
        None -> the parameters whose 'active' flag is True (uncertainty_bpvhp.load_distributions), or all if there
        is no flag.
    n_runs, seed : MC size and seed (same draws for every design and state).
    k : blend step 1/k (k = 3 -> 10 states for 3 contexts). k = 1 -> pure states only.
    tie_tol : CHF/m2/yr; states within tie_tol of the minimum count as tied (preference order decides).
    tech_registry : registry of the supervisor's pipeline (default: DEFAULT_TECH_REGISTRY + daily battery). For PV /
        HP cost uncertainty pass uncertainty_bpvhp.mc_registry(...) and a summary_df with its PV / HP columns.
    out_dir : folder for operation_blend_n<n_runs>_s<seed><tag>.pickle and figures; an existing pickle is never
        overwritten (change tag).

    Returns
    -------
    dict with 'states' (weights per state), 'chosen_share' (design x state), 'chosen_pure_share' (design x context,
    mean blend weight of each dispatch), 'ties' (per design: share of points where >1 state is within tie_tol, and
    where a blend ties the optimum), 'distribution' (TOTEX stats, chosen vs baseline-only), 'context_table',
    'per_draw' (cost, cost_baseline, chosen state index, SS, CAPEX), 'draws', 'settings', 'figures'.
    """
    if postprocess_dir:
        sys.path.insert(0, postprocess_dir)
    from uncertainty_postprocess import (DEFAULT_TECH_REGISTRY, compute_uncertain_economics,
                                         normalize_uncertainty_results, sample_uncertainty_draws)
    registry = tech_registry or {**copy.deepcopy(DEFAULT_TECH_REGISTRY), 'battery_daily': BATTERY_DAILY_REGISTRY_ENTRY}
    registry = _registry_for(registry, uncertainty_distributions, configurations)
    if uncertain_params is None:
        uncertain_params = [p for p, d in uncertainty_distributions.items() if d.get('active', True)]
    missing = [p for p in uncertain_params if p not in uncertainty_distributions]
    if missing:
        raise ValueError(f'uncertain_params not in uncertainty_distributions: {missing}')
    pkl = None
    if out_dir:
        os.makedirs(os.path.join(out_dir, 'figures'), exist_ok=True)
        pkl = os.path.join(out_dir, f'operation_blend_n{n_runs}_s{seed}{tag}.pickle')
        if os.path.exists(pkl):
            raise FileExistsError(f'{pkl} exists; load it, or pass another tag to keep both runs')

    # ---- 1. MC: TOTEX[d, o, r] of every context dispatch, CAPEX[d, r] ---------------------------------------------
    cfg, designs, operations = _complete_designs(configurations, initial_operation)
    draws = sample_uncertainty_draws(uncertainty_distributions, N_runs=n_runs, random_seed=seed,
                                     corr_factor=DEFAULT_CORR_FACTOR if corr_factor is None else corr_factor,
                                     sweep_params=list(uncertain_params))
    mc = compute_uncertain_economics(cfg.reset_index(), draws, tech_registry=registry)
    mc = normalize_uncertainty_results(mc, tech_registry=registry, normalize_by_ERA=True)
    D, O, R = len(designs), len(operations), n_runs
    totex = mc['TOTEX_perturbed'].to_numpy().reshape(D, O, R)
    capex = mc['CAPEX_perturbed'].to_numpy().reshape(D, O, R)[:, operations.index(initial_operation)]
    ss_do = cfg['SS_kpi'].to_numpy().reshape(D, O)

    # ---- 2. operation states and the TOTEX-min state per (design, point) -------------------------------------------
    W, names = operation_states(operations, k, initial_operation)
    t_state = np.einsum('so,dor->dsr', W, totex)                        # D x S x R
    tmin = t_state.min(axis=1, keepdims=True)
    within = t_state <= tmin + tie_tol                                   # tied states
    chosen = within.argmax(axis=1)                                       # first tied state in preference order
    cost = np.take_along_axis(t_state, chosen[:, None, :], axis=1)[:, 0]
    w_chosen = W[chosen]                                                 # D x R x O
    ss = np.einsum('dro,do->dr', w_chosen, ss_do)
    cost_base = totex[:, operations.index(initial_operation)]
    pure = (W > 0).sum(axis=1) == 1
    n_tied = within.sum(axis=1)

    idx = pd.Index(designs, name='design')
    chosen_share = pd.DataFrame([[np.mean(chosen[d] == s) for s in range(len(names))] for d in range(D)],
                                index=idx, columns=names)
    chosen_share = chosen_share.loc[:, (chosen_share > 0).any()]
    chosen_pure_share = pd.DataFrame(w_chosen.mean(axis=1), index=idx, columns=operations)
    ties = pd.DataFrame({'share_points_tied': (n_tied > 1).mean(axis=1),
                         'share_blend_ties_optimum': within[:, ~pure, :].any(axis=1).mean(axis=1),
                         'share_all_pure_tied': within[:, pure, :].all(axis=1).mean(axis=1)}, index=idx)

    # ---- 3. TOTEX distribution: chosen states vs always the baseline dispatch -------------------------------------
    def stats(x):
        q = np.quantile(x, [0.025, 0.5, 0.975], axis=1)
        return {'median': q[1], 'lo95': q[0], 'hi95': q[2], 'lower_tail': q[1] - q[0], 'upper_tail': q[2] - q[1],
                'tail_ratio': (q[2] - q[1]) / np.where(q[1] - q[0] > 1e-12, q[1] - q[0], np.nan),
                'skew': skew(x, axis=1), 'mean': x.mean(axis=1)}
    st_c, st_b = stats(cost), stats(cost_base)
    tech = cfg.xs(initial_operation, level='context')['tech_set'].reindex(designs).to_numpy()
    distribution = pd.concat({'chosen': pd.DataFrame(st_c, index=idx), 'baseline_only': pd.DataFrame(st_b, index=idx)},
                             axis=1)
    distribution[('saving', 'mean')] = (cost_base - cost).mean(axis=1)            # value of operational flexibility
    distribution[('saving', 'p95')] = np.quantile(cost_base - cost, 0.95, axis=1)
    distribution[('design', 'tech_set')] = tech
    distribution[('design', 'CAPEX_median')] = np.median(capex, axis=1)

    # ---- 4. fixed design x 3 contexts (deterministic REHO fix_units runs) ------------------------------------------
    cols = [c for c in CONTEXT_COLUMNS if c in cfg.columns]
    context_table = cfg[['tech_set'] + cols].rename(columns=CONTEXT_COLUMNS)

    frame = lambda a: pd.DataFrame(a, index=idx, columns=draws['run_id'])
    per_draw = {'cost': frame(cost), 'cost_baseline': frame(cost_base), 'chosen_state': frame(chosen),
                'SS': frame(ss), 'capex': frame(capex),
                'totex_by_operation': {o: frame(totex[:, i]) for i, o in enumerate(operations)}}
    out = {'states': pd.DataFrame(W, index=names, columns=operations), 'chosen_share': chosen_share,
           'chosen_pure_share': chosen_pure_share, 'ties': ties, 'distribution': distribution,
           'context_table': context_table, 'per_draw': per_draw, 'draws': draws,
           'settings': dict(uncertain_params=list(uncertain_params), n_runs=n_runs, seed=seed, k=k, tie_tol=tie_tol,
                            initial_operation=initial_operation, operations=operations)}
    out['figures'] = _figures(out, designs, names, operations)
    if pkl:
        with open(pkl, 'wb') as fh:
            pickle.dump({k_: v for k_, v in out.items() if k_ != 'figures'}, fh)
        for name, fig in out['figures'].items():
            fig.write_html(os.path.join(out_dir, 'figures', f'operation_blend_{name}_n{n_runs}_s{seed}{tag}.html'))
    return out


def _registry_for(registry, dists, configurations):
    """Drop registry technologies whose cost / lifetime parameter has no distribution. Refuse if such a technology is installed in a design."""
    keep = {}
    for tech, spec in registry.items():
        params = [spec.get('cinv2_role')] + ([spec['lifetime']] if isinstance(spec.get('lifetime'), str) else [])
        missing = [q for q in params if q and q not in dists]
        if not missing:
            keep[tech] = spec
            continue
        col = spec.get('size_metric')
        size = configurations[col].abs().max() if col in configurations.columns else 0.0
        if size > 1e-6:
            raise ValueError(f'{tech} is installed (max {col} = {size:.3g}) but {missing} has no distribution')
        print(f'registry: {tech} left out (no distribution for {missing}; not installed in any design)')
    return keep


# =====================================================================================================================
# Figures
# =====================================================================================================================

def _state_colors(names, operations):
    """Pure states: context colour; blends: grey shades."""
    greys = iter(['#7f7f7f', '#999999', '#b3b3b3', '#5f5f5f', '#c7c7c7', '#4d4d4d', '#a0a0a0', '#8c8c8c'] * 4)
    return {n: OP_COLOR.get(n, next(greys)) for n in names}


def _figures(out, designs, names, operations):
    pdw, dist = out['per_draw'], out['distribution']
    n_runs = out['settings']['n_runs']
    scol = _state_colors(names, operations)
    figs = {}
    order = list(dist.sort_values(('design', 'CAPEX_median')).index)

    # 1. CAPEX vs TOTEX: every point with its chosen state (colour), median per design joined by a line,
    #    baseline-only median as a dashed line for comparison
    fig = go.Figure()
    for s_i, s in enumerate(names):
        xs, ys, hs = [], [], []
        for d in designs:
            m = pdw['chosen_state'].loc[d].to_numpy() == s_i
            if m.any():
                xs += list(pdw['capex'].loc[d].to_numpy()[m])
                ys += list(pdw['cost'].loc[d].to_numpy()[m])
                hs += [d] * int(m.sum())
        if xs:
            fig.add_trace(go.Scattergl(x=xs, y=ys, mode='markers', name=f'chosen: {s}', text=hs,
                                       marker=dict(size=4, color=scol[s], opacity=0.35),
                                       hovertemplate='%{text}<br>CAPEX %{x:.2f}<br>TOTEX %{y:.2f}<extra>' + s + '</extra>'))
    fig.add_trace(go.Scatter(x=dist.loc[order, ('design', 'CAPEX_median')], y=dist.loc[order, ('chosen', 'median')],
                             mode='lines+markers+text', text=order, textposition='top center', name='median (chosen)',
                             line=dict(color='black', width=2), marker=dict(size=8, color='black')))
    fig.add_trace(go.Scatter(x=dist.loc[order, ('design', 'CAPEX_median')],
                             y=dist.loc[order, ('baseline_only', 'median')], mode='lines',
                             name='median (always baseline dispatch)', line=dict(color='black', width=1, dash='dash')))
    fig.update_layout(**LAYOUT, width=1100, height=680, xaxis_title='CAPEX [CHF/m²/yr]', yaxis_title='TOTEX [CHF/m²/yr]',
                      title=f'CAPEX vs TOTEX, each Monte-Carlo point with its TOTEX-min operation state ({n_runs} points)'
                            f'<br><sub>capacities fixed; states = 3 context dispatches and their blends; '
                            f'colour = chosen state</sub>')
    figs['capex_totex_chosen'] = fig

    # 2. chosen-state share per design (stacked)
    cs = out['chosen_share'].reindex(order)
    fig = go.Figure()
    for s in cs.columns:
        fig.add_trace(go.Bar(y=cs.index, x=cs[s], orientation='h', name=s, marker_color=scol[s],
                             hovertemplate='%{y}: %{x:.0%}<extra>' + s + '</extra>'))
    fig.update_layout(**LAYOUT, barmode='stack', width=950, height=180 + 32 * len(order),
                      xaxis=dict(tickformat='.0%', title='share of Monte-Carlo points'),
                      title='Operation state chosen (TOTEX-min) per design<br><sub>designs sorted by CAPEX</sub>')
    figs['chosen_share'] = fig

    # 3. TOTEX distribution: chosen vs baseline-only (box per design)
    fig = go.Figure()
    for lab, key, c in (('always baseline dispatch', 'cost_baseline', '#9e9e9e'), ('chosen state', 'cost', '#1f4e9c')):
        y, x = [], []
        for d in order:
            v = pdw[key].loc[d].to_numpy()
            y += [d] * len(v)
            x += list(v)
        fig.add_trace(go.Box(x=x, y=y, orientation='h', name=lab, marker_color=c, boxpoints=False))
    fig.update_layout(**LAYOUT, boxmode='group', width=1000, height=200 + 45 * len(order),
                      xaxis_title='TOTEX [CHF/m²/yr]',
                      title='TOTEX distribution: chosen operation state vs always the baseline dispatch'
                            '<br><sub>whiskers 1.5 IQR; asymmetry = upper tail vs lower tail of the 95 % interval</sub>')
    figs['totex_distribution'] = fig

    # 4. fixed design x 3 contexts
    ct = out['context_table']
    kpis = [c for c in ct.columns if c != 'tech_set']
    fig = make_subplots(rows=1, cols=len(kpis), shared_yaxes=True, subplot_titles=kpis, horizontal_spacing=0.02)
    for j, kpi in enumerate(kpis, start=1):
        for o in operations:
            v = ct.xs(o, level='context')[kpi].reindex(order)
            fig.add_trace(go.Bar(y=order, x=v, orientation='h', name=o, marker_color=OP_COLOR.get(o, '#444'),
                                 showlegend=j == 1, legendgroup=o), row=1, col=j)
    fig.update_layout(**LAYOUT, barmode='group', width=1500, height=220 + 40 * len(order),
                      title='Fixed designs operated in the three economic contexts (REHO fix_units runs)'
                            '<br><sub>CAPEX identical by construction; OPEX, import, export and SS show how the '
                            'dispatch changes</sub>')
    figs['context_table'] = fig
    return figs
