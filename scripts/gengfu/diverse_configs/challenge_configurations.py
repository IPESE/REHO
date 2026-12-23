"""
challenge_configurations_under_uncertainty()
============================================

Second function of the workflow (after generate_config):

    Inputs   uncertainty distributions            {id: {'rv', 'p_lower', 'p_upper'}}  (supervisor's xlsx)
             configuration dataframe              summary_df of generate_config(), index (design, context):
                                                  N designs x 3 operations (one per economic context)
    Outputs  1. CAPEX vs TOTEX and CAPEX vs SS plots: median and 95 % interval per design, Monte-Carlo clouds, and
                clouds per (design, context operation)
             2. probabilistic ranking of the designs on TOTEX, SS and GU (shown separately); the design is chosen on
                TOTEX only (SS and GU serve to generate diverse configurations, not to choose)
             3. low-regret decisions: regret, adaptability and lock-in of every design

Method (paired Monte Carlo, supervisor's scripts/uncertainty_postprocess.py, steps 2-4)
    The same R draws of the uncertain parameters are applied to every (design, operation) row, which gives
    TOTEX[d, o, r] in CHF/m2/yr. Per draw r:

        initial[d, r] = TOTEX[d, initial_operation, r]     operation planned at the reference context
        best[d, r]    = min_o TOTEX[d, o, r]               best of the available operations
        cost[d, r]    = TOTEX of the operation used in the draw: by default always the baseline one
                        (operation='baseline'); 'best' = cheapest, 'blend' = mean; SS and GU of the same operation
        optimum[r]    = min_d best[d, r]                   cheapest design with its cheapest operation

        adaptability[d, r] = initial - best      what re-optimising the operation recovers (>= 0)
        lock_in[d, r]      = best - optimum      what stays lost even with the best operation (>= 0)
        regret[d, r]       = cost - optimum

    KPIs are never combined (user 2026-12-01): TOTEX, SS and GU are ranked separately, for information.
    Ranking, per KPI k (TOTEX and GU: lower is better, SS: higher is better): in each draw the designs are ranked on
             k (ties share the rank) -> P(best on k) (a tie for the best splits the draw equally), expected rank on k.
    Choice: on TOTEX only -> the design with the highest P(best TOTEX); the lowest mean / 95th-percentile TOTEX
             regret are reported next to it. No blend of designs.
"""

import copy
import os
import sys

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from scipy.spatial import ConvexHull

from generate_config import BATTERY_DAILY_REGISTRY_ENTRY, TECH_COLOR   # daily battery registry entry, class colours

DEFAULT_CORR_FACTOR = {'rsoc_lifetime': 1000 / 8760}          # kh of operation -> years (supervisor's convention)
LAYOUT = dict(template='simple_white', font=dict(family='Arial'))


def challenge_configurations_under_uncertainty(uncertainty_distributions, configurations, *, n_runs=1000, seed=42,
                                               operation='baseline', initial_operation='baseline', kpi_weights=None,
                                               tech_registry=None, corr_factor=None, out_dir=None,
                                               postprocess_dir=None):
    """
    Parameters
    ----------
    uncertainty_distributions : dict
        {parameter id: {'rv': scipy frozen distribution, 'p_lower': float, 'p_upper': float}}.
    configurations : DataFrame
        summary_df of generate_config(): one row per (design, context), index levels 'design' and 'context'.
    n_runs, seed : Monte-Carlo size and seed (same draws for every design).
    operation : a context name (default 'baseline'), 'best' or 'blend'
        How the operations of one design are used in each draw: always the operation of that context (default: every
        design always runs with its baseline-context dispatch, same operating rule for all designs, user decision
        2026-12-02), the cheapest one in the draw ('best'), or their mean ('blend').
    initial_operation : str
        Context whose operation is the planned one (reference for adaptability).
    kpi_weights : removed (the KPIs are no longer combined into one score); passing it raises an error.
    tech_registry, corr_factor : passed to the supervisor's pipeline (defaults: registry + daily battery,
        rSOC lifetime kh -> yr).
    out_dir : folder for the figures (HTML) and the summary table (pickle); None = nothing written.
    postprocess_dir : folder of uncertainty_postprocess.py if it is not on sys.path.

    Returns
    -------
    dict with
        'summary'           one row per design: CAPEX / TOTEX / SS median and 95 % interval, P(best) and expected rank
                            on TOTEX, SS, GU, regret, adaptability, lock-in (mean and 95th percentile)
        'rank_probability'  design x rank table, P(design has this TOTEX rank)
        'p_best', 'expected_rank'  design x KPI (TOTEX, SS, GU) tables, each KPI ranked on its own
        'choice'            the design chosen on TOTEX (highest P(best TOTEX)), its P(best TOTEX), and the designs with
                            the lowest mean and 95th-percentile TOTEX regret
        'per_draw'          design x draw tables: cost (TOTEX), SS, GU, regret, adaptability, lock_in, capex
        'draws'             the sampled uncertain parameters
        'figures'           {'capex_totex', 'capex_ss', 'capex_totex_cloud', 'capex_ss_cloud',
                             'capex_totex_cloud_contexts', 'capex_ss_cloud_contexts', 'ranking', 'regret'}
    """
    if kpi_weights is not None:
        raise ValueError('kpi_weights was removed: TOTEX, SS and GU are ranked separately, never combined')
    if postprocess_dir:
        sys.path.insert(0, postprocess_dir)
    from uncertainty_postprocess import (DEFAULT_TECH_REGISTRY, compute_uncertain_economics,
                                         normalize_uncertainty_results, sample_uncertainty_draws)
    registry = tech_registry or {**copy.deepcopy(DEFAULT_TECH_REGISTRY), 'battery_daily': BATTERY_DAILY_REGISTRY_ENTRY}

    # ---- 1. Monte Carlo: TOTEX[d, o, r] and CAPEX[d, r], per m2 ERA ------------------------------------------------
    cfg, designs, operations = _complete_designs(configurations, initial_operation)
    draws = sample_uncertainty_draws(uncertainty_distributions, N_runs=n_runs, random_seed=seed,
                                     corr_factor=DEFAULT_CORR_FACTOR if corr_factor is None else corr_factor)
    mc = compute_uncertain_economics(cfg.reset_index(), draws, tech_registry=registry)
    mc = normalize_uncertainty_results(mc, tech_registry=registry, normalize_by_ERA=True)
    shape = (len(designs), len(operations), n_runs)           # mc rows follow cfg rows, n_runs each
    totex = mc['TOTEX_perturbed'].to_numpy().reshape(shape)
    capex = mc['CAPEX_perturbed'].to_numpy().reshape(shape)[:, operations.index(initial_operation)]

    # ---- 2. operation used in each draw: the cheapest (TOTEX) or the mean; SS and GU are those of that operation ---
    ss_do, gu_do = (np.repeat(cfg[f'{k}_kpi'].to_numpy().reshape(shape[:2])[:, :, None], n_runs, axis=2)
                    for k in ('SS', 'GU'))
    if operation == 'best':
        op = totex.argmin(axis=1)[:, None]
        cost, ss, gu = (np.take_along_axis(a, op, axis=1)[:, 0] for a in (totex, ss_do, gu_do))
    elif operation == 'blend':
        cost, ss, gu = totex.mean(axis=1), ss_do.mean(axis=1), gu_do.mean(axis=1)
    elif operation in operations:                                        # always the operation of one context
        i = operations.index(operation)
        cost, ss, gu = totex[:, i], ss_do[:, i], gu_do[:, i]
    else:
        raise ValueError(f"operation must be 'best', 'blend' or one of {operations}")

    # ---- 3. cost-based regret, adaptability and lock-in ------------------------------------------------------------
    initial = totex[:, operations.index(initial_operation)]
    best = totex.min(axis=1)
    optimum = best.min(axis=0)
    regret, adaptability, lock_in = cost - optimum, initial - best, best - optimum

    # ---- 4. probabilistic ranking per KPI (never combined); choice on TOTEX only -----------------------------------
    kpi_arrays = {'TOTEX': (cost, True), 'SS': (ss, False), 'GU': (gu, True)}     # (values, lower is better)
    p_best, exp_rank = {}, {}
    for k, (v, low) in kpi_arrays.items():
        p_best[k], exp_rank[k] = _p_best(v, low)
    p_best = pd.DataFrame(p_best, index=pd.Index(designs, name='design'))
    exp_rank = pd.DataFrame(exp_rank, index=pd.Index(designs, name='design'))
    rank = np.round(pd.DataFrame(cost).rank(axis=0, method='min').to_numpy() - 1).astype(int)   # TOTEX rank, 0 = best
    rank_probability = pd.DataFrame((rank[:, None, :] == np.arange(len(designs))[None, :, None]).mean(axis=2),
                                    index=designs, columns=pd.RangeIndex(1, len(designs) + 1, name='rank (TOTEX)'))

    # ---- 5. summary table, decisions, figures ----------------------------------------------------------------------
    q = lambda a, p: np.quantile(a, p, axis=1)
    summary = pd.DataFrame({
        'tech_set': cfg.xs(initial_operation, level='context')['tech_set'].reindex(designs).to_numpy(),
        'CAPEX_median': np.median(capex, axis=1), 'CAPEX_lo95': q(capex, .025), 'CAPEX_hi95': q(capex, .975),
        'TOTEX_median': np.median(cost, axis=1), 'TOTEX_lo95': q(cost, .025), 'TOTEX_hi95': q(cost, .975),
        'SS_median': np.median(ss, axis=1), 'SS_lo95': q(ss, .025), 'SS_hi95': q(ss, .975),
        'GU_median': np.median(gu, axis=1),
        'P_best_TOTEX': p_best['TOTEX'].to_numpy(), 'P_best_SS': p_best['SS'].to_numpy(),
        'P_best_GU': p_best['GU'].to_numpy(),
        'expected_rank_TOTEX': exp_rank['TOTEX'].to_numpy(), 'expected_rank_SS': exp_rank['SS'].to_numpy(),
        'expected_rank_GU': exp_rank['GU'].to_numpy(),
        'regret_mean': regret.mean(axis=1), 'regret_p95': q(regret, .95),
        'adaptability_mean': adaptability.mean(axis=1), 'adaptability_p95': q(adaptability, .95),
        'lock_in_mean': lock_in.mean(axis=1), 'lock_in_p95': q(lock_in, .95),
    }, index=pd.Index(designs, name='design')).sort_values('expected_rank_TOTEX')
    choice = {'chosen_on_TOTEX': p_best['TOTEX'].idxmax(), 'P_best_TOTEX': float(p_best['TOTEX'].max()),
              'lowest_mean_regret': summary['regret_mean'].idxmin(),
              'lowest_p95_regret': summary['regret_p95'].idxmin()}

    frame = lambda a: pd.DataFrame(a, index=pd.Index(designs, name='design'), columns=draws['run_id'])
    per_draw = {k: frame(v) for k, v in (('cost', cost), ('SS', ss), ('GU', gu), ('regret', regret),
                                          ('adaptability', adaptability), ('lock_in', lock_in), ('capex', capex))}
    # every operation (context run) of every design in every draw: TOTEX per draw, SS fixed by the operation
    per_draw['totex_by_operation'] = {o: frame(totex[:, i]) for i, o in enumerate(operations)}
    per_draw['ss_by_operation'] = {o: pd.Series(ss_do[:, i, 0], index=pd.Index(designs, name='design'))
                                   for i, o in enumerate(operations)}
    out = {'summary': summary, 'rank_probability': rank_probability, 'p_best': p_best, 'expected_rank': exp_rank,
           'choice': choice, 'per_draw': per_draw, 'draws': draws,
           'figures': _figures(summary, per_draw, operation, initial_operation, n_runs)}
    if out_dir:
        os.makedirs(os.path.join(out_dir, 'figures'), exist_ok=True)
        summary.to_pickle(os.path.join(out_dir, f'challenge_summary_{operation}.pickle'))
        for name, fig in out['figures'].items():
            fig.write_html(os.path.join(out_dir, 'figures', f'challenge_{name}_{operation}.html'))
    return out


def _complete_designs(configurations, initial_operation):
    """Rows ordered design -> operation, keeping only the designs that have every operation."""
    idx = configurations.index
    designs, operations = (list(dict.fromkeys(idx.get_level_values(n))) for n in ('design', 'context'))
    if initial_operation not in operations:
        raise ValueError(f'initial_operation {initial_operation!r} is not one of {operations}')
    full = [d for d in designs if all((d, o) in idx for o in operations)]
    if len(full) < len(designs):
        print('WARNING: designs without all operations are left out:', sorted(set(designs) - set(full)))
    return configurations.loc[pd.MultiIndex.from_product([full, operations], names=['design', 'context'])], full, operations


def _p_best(v, low_is_best):
    """v: design x draw. P(best): share of the draws in which a design is the best on this KPI, a tie for the best
    splitting the draw equally (shares sum to 1). Expected rank: mean rank, ties sharing the average rank (1 = best)."""
    x = v if low_is_best else -v
    best = np.isclose(x, x.min(axis=0), rtol=0, atol=1e-9)
    p = (best / best.sum(axis=0)).mean(axis=1)
    r = pd.DataFrame(x).rank(axis=0, method='average').to_numpy().mean(axis=1)
    return p, r


def _scale(v, low_is_best):
    """Per draw (column), scale over the designs to 0 = best .. 1 = worst; 0 when all designs are equal."""
    lo, hi = v.min(axis=0), v.max(axis=0)
    span = np.where(hi - lo > 1e-12, hi - lo, np.inf)
    return (v - lo) / span if low_is_best else (hi - v) / span


def _cvar(x, alpha):
    """Mean of the worst (1 - alpha) share of x."""
    return np.sort(x)[int(np.floor(alpha * len(x))):].mean()


def _region95(x, y):
    """Outline of the 95 % of the draws closest to the median (Mahalanobis distance): convex hull, or a
    segment when the draws lie on a line (e.g. CAPEX fixed for designs without uncertain technologies)."""
    P = np.c_[x, y]
    D = P - np.median(P, axis=0)
    d2 = np.einsum('ij,jk,ik->i', D, np.linalg.pinv(np.cov(P.T)), D)
    K = P[d2 <= np.quantile(d2, 0.95)]
    try:
        h = ConvexHull(K)
        v = np.r_[h.vertices, h.vertices[:1]]
        return K[v, 0], K[v, 1]
    except Exception:                                       # degenerate (collinear) cloud
        i = np.argsort(K[:, 1])
        return K[i[[0, -1]], 0], K[i[[0, -1]], 1]


CTX_DASH = {'attractive': 'dash', 'baseline': 'solid', 'harsh': 'dot'}


def _cloud_by_context(s, per_draw, kpi, n_runs):
    """CAPEX vs TOTEX (or SS): every design operated as REHO found for each economic context, re-priced in every draw.
    Colour = technology class, marker shape = context (○ baseline, △ attractive, ▽ harsh); small dots = draws,
    larger markers = median. SS is fixed by the operation, so its cloud is a horizontal segment."""
    from generate_config import context_styles
    ops = list(per_draw['totex_by_operation'])
    sym, _ = context_styles(ops)
    classes = list(dict.fromkeys(s['tech_set']))
    capex = per_draw['capex']
    fig = go.Figure()
    for o in ops:                                                       # draws
        for d, row in s.iterrows():
            x = capex.loc[d].to_numpy()
            y = (per_draw['totex_by_operation'][o].loc[d].to_numpy() if kpi == 'TOTEX'
                 else np.full(len(x), per_draw['ss_by_operation'][o].loc[d]))
            fig.add_trace(go.Scattergl(x=x, y=y, mode='markers', showlegend=False, hoverinfo='skip',
                                       marker=dict(size=3, color=TECH_COLOR.get(row['tech_set'], '#444'),
                                                   opacity=0.12, symbol=sym[o])))
    for o in ops:                                                       # medians
        for ts, g in s.groupby('tech_set', sort=False):
            xm = capex.loc[g.index].median(axis=1)
            ym = (per_draw['totex_by_operation'][o].loc[g.index].median(axis=1) if kpi == 'TOTEX'
                  else per_draw['ss_by_operation'][o].loc[g.index])
            fig.add_trace(go.Scatter(x=xm, y=ym, mode='markers+text' if o == 'baseline' else 'markers',
                                     text=g.index if o == 'baseline' else None, textposition='middle left',
                                     textfont=dict(size=10), showlegend=False, customdata=list(g.index),
                                     marker=dict(size=8, symbol=sym[o], color=TECH_COLOR.get(ts, '#444'),
                                                 line=dict(color='black', width=0.8)),
                                     hovertemplate=f'%{{customdata}} ({ts}, {o} operation)<br>CAPEX %{{x:.2f}}'
                                                   f'<br>{kpi} %{{y:.2f}}<extra>median</extra>'))
    for ts in classes:                                                  # legend: colour = technology class
        fig.add_trace(go.Scatter(x=[None], y=[None], mode='markers', name=ts, legendgroup='cls',
                                 legendgrouptitle_text='colour: technology class',
                                 marker=dict(size=10, symbol='square', color=TECH_COLOR.get(ts, '#444'))))
    for o in ops:                                                       # legend: shape = context
        fig.add_trace(go.Scatter(x=[None], y=[None], mode='markers', name=f'{o} operation', legendgroup='ctx',
                                 legendgrouptitle_text='shape: context',
                                 marker=dict(size=10, symbol=sym[o], color='white',
                                             line=dict(color='black', width=1.2))))
    ylab = 'TOTEX [CHF/m²/yr]' if kpi == 'TOTEX' else 'Self-sufficiency [%]'
    fig.update_layout(**LAYOUT, width=1250, height=720, xaxis_title='CAPEX [CHF/m²/yr]', yaxis_title=ylab,
                      legend=dict(groupclick='toggleitem'), margin=dict(t=140),
                      title=f'CAPEX vs {kpi} under uncertainty, every design operated as in each economic context '
                            f'({n_runs} draws)<br><sub>capacities fixed; the three shapes use the SAME drawn prices '
                            f'and costs and differ only by the operation (dispatch) REHO found for that context;'
                            f'<br>small dots = draws, larger markers = median (○ baseline, △ attractive, ▽ harsh)</sub>')
    return fig


def _cloud(s, capex_frame, y_frame, ylab, title, shade=True):
    """Every draw as a point, the region holding 95 % of the draws (shaded) and the median, per design."""
    fig = go.Figure()
    for d, row in s.iterrows():
        c = TECH_COLOR.get(row['tech_set'], '#444')
        x, y = capex_frame.loc[d].to_numpy(), y_frame.loc[d].to_numpy()
        fig.add_trace(go.Scattergl(x=x, y=y, mode='markers', marker=dict(size=3, color=c, opacity=0.15),
                                   legendgroup=row['tech_set'], showlegend=False, hoverinfo='skip'))
        if shade:
            hx, hy = _region95(x, y)
            fig.add_trace(go.Scatter(x=hx, y=hy, mode='lines', fill='toself', fillcolor=c, opacity=0.25,
                                     line=dict(color=c, width=1), legendgroup=row['tech_set'], showlegend=False,
                                     hoverinfo='skip'))
    for ts, g in s.groupby('tech_set', sort=False):
        fig.add_trace(go.Scatter(x=capex_frame.loc[g.index].median(axis=1), y=y_frame.loc[g.index].median(axis=1),
                                 mode='markers+text', text=g.index, textposition='top right', name=ts, legendgroup=ts,
                                 marker=dict(size=10, color=TECH_COLOR.get(ts, '#444'), line=dict(color='black', width=1)),
                                 hovertemplate='%{text}<br>CAPEX %{x:.2f}<br>%{y:.2f}<extra>median</extra>'))
    fig.update_layout(**LAYOUT, width=1000, height=650, xaxis_title='CAPEX [CHF/m²/yr]', yaxis_title=ylab, title=title)
    return fig


def _figures(summary, per_draw, operation, initial_operation, n_runs):
    s = summary
    kpi_frames = {'TOTEX': per_draw['cost'], 'SS': per_draw['SS'], 'GU': per_draw['GU']}
    capex_frame = per_draw['capex']
    op_text = {'best': 'cheapest of the 3 context operations in each draw',
               'blend': 'mean of the 3 context operations'}.get(operation, f'operation of the {operation} context')
    figs = {}

    def class_traces(fig, x, y, err_x, err_y):
        for ts, g in s.groupby('tech_set', sort=False):
            fig.add_trace(go.Scatter(
                x=g[x], y=g[y], mode='markers+text', text=g.index, textposition='top right', name=ts, legendgroup=ts,
                marker=dict(size=10, color=TECH_COLOR.get(ts, '#444'), line=dict(color='black', width=0.5)),
                error_x=dict(type='data', symmetric=False, array=g[err_x[1]] - g[x], arrayminus=g[x] - g[err_x[0]],
                             thickness=1),
                error_y=dict(type='data', symmetric=False, array=g[err_y[1]] - g[y], arrayminus=g[y] - g[err_y[0]],
                             thickness=1),
                hovertemplate='%{text}<br>x %{x:.2f}<br>y %{y:.2f}<extra></extra>'))

    # 1a. CAPEX vs TOTEX: median and 95 % interval of each axis
    fig = go.Figure()
    class_traces(fig, 'CAPEX_median', 'TOTEX_median', ('CAPEX_lo95', 'CAPEX_hi95'), ('TOTEX_lo95', 'TOTEX_hi95'))
    fig.update_layout(**LAYOUT, width=1000, height=650, xaxis_title='CAPEX [CHF/m²/yr]', yaxis_title='TOTEX [CHF/m²/yr]',
                      title=f'CAPEX vs TOTEX under uncertainty: median and 95 % interval<br><sub>{n_runs} draws, {op_text}</sub>')
    figs['capex_totex'] = fig

    # 1a'. CAPEX vs SS: median and 95 % interval (SS changes with the operation used in each draw)
    fig = go.Figure()
    class_traces(fig, 'CAPEX_median', 'SS_median', ('CAPEX_lo95', 'CAPEX_hi95'), ('SS_lo95', 'SS_hi95'))
    fig.update_layout(**LAYOUT, width=1000, height=650, xaxis_title='CAPEX [CHF/m²/yr]', yaxis_title='Self-sufficiency [%]',
                      title=f'CAPEX vs SS under uncertainty: median and 95 % interval<br><sub>{n_runs} draws, {op_text}</sub>')
    figs['capex_ss'] = fig

    # 1b. CAPEX vs TOTEX (and SS): every draw as a point, the region holding 95 % of the draws, and the median
    sub = (f'<br><sub>dots = draws, shaded = convex hull of the 95 % of draws closest to the median, '
           f'large marker = median</sub>')
    fig = _cloud(s, capex_frame, kpi_frames['TOTEX'], 'TOTEX [CHF/m²/yr]',
                 f'CAPEX vs TOTEX under uncertainty{sub[:-6]};<br>{n_runs} draws, {op_text}</sub>')
    # SS only takes the values of the operations a design uses -> no 95 % region (it would join separate levels)
    figs['capex_ss_cloud'] = _cloud(s, capex_frame, kpi_frames['SS'], 'Self-sufficiency [%]',
                                    f'CAPEX vs SS under uncertainty<br><sub>{n_runs} draws, {op_text};<br>dots = draws, '
                                    f'large marker = median; a design with two levels switches between two operations'
                                    f'</sub>', shade=False)
    figs['capex_totex_cloud'] = fig

    # 1c. same cloud, one per (design, context): the design operated as in each economic context
    figs['capex_totex_cloud_contexts'] = _cloud_by_context(s, per_draw, 'TOTEX', n_runs)
    figs['capex_ss_cloud_contexts'] = _cloud_by_context(s, per_draw, 'SS', n_runs)

    # 2. probabilistic ranking, one KPI at a time: P(best TOTEX), P(best SS), P(best GU) | TOTEX, SS, GU of every design,
    #    one row per design sorted by expected TOTEX rank (the choice is made on TOTEX only)
    order = list(s.index)
    rows = order                                                      # top to bottom
    units = {'TOTEX': 'TOTEX [CHF/m²/yr]', 'SS': 'SS [%]', 'GU': 'GU [-]'}
    fig = make_subplots(rows=1, cols=4, column_widths=[0.16, 0.3, 0.27, 0.27], shared_yaxes=True,
                        horizontal_spacing=0.025,
                        subplot_titles=['P(best) on each KPI', units['TOTEX'] + ' (box)',
                                        units['SS'] + ' (dot area = share of draws)',
                                        units['GU'] + ' (dot area = share of draws)'])
    for k, c in (('TOTEX', '#1f4e9c'), ('SS', '#2ca02c'), ('GU', '#ff7f0e')):          # one bar per KPI, not mixed
        fig.add_trace(go.Bar(y=order, x=s[f'P_best_{k}'], orientation='h', name=f'P(best {k})', marker_color=c,
                             legendgroup='pbest', hovertemplate=f'%{{y}}: P(best {k}) %{{x:.1%}}<extra></extra>'),
                      row=1, col=1)
    # TOTEX varies continuously over the draws -> box; SS and GU only take the values of the operations used ->
    # one dot per value, area = share of the draws
    series = lambda k: [(d, kpi_frames[k].loc[d].to_numpy(), TECH_COLOR.get(s.loc[d, 'tech_set'], '#444'))
                        for d in order]
    for d, v, c in series('TOTEX'):
        fig.add_trace(go.Box(x=v, y=[d] * len(v), orientation='h', name=d, showlegend=False, boxpoints=False,
                             marker_color=c, line=dict(width=1)), row=1, col=2)
    for j, (k, nd) in enumerate((('SS', 1), ('GU', 2)), start=3):
        for d, v, c in series(k):
            share = pd.Series(v.round(nd)).value_counts(normalize=True)
            fig.add_trace(go.Scatter(x=share.index, y=[d] * len(share), mode='markers', showlegend=False,
                                     marker=dict(size=4 + 18 * np.sqrt(share.to_numpy()), color=c, opacity=0.8,
                                                 line=dict(color='black', width=0.5)),
                                     customdata=share.to_numpy(),
                                     hovertemplate=f'{d}: %{{x}} in %{{customdata:.0%}} of the draws<extra></extra>'),
                          row=1, col=j)
    for ts in dict.fromkeys(s['tech_set']):                          # legend: technology classes
        fig.add_trace(go.Scatter(x=[None], y=[None], mode='markers', name=ts,
                                 marker=dict(size=10, symbol='square', color=TECH_COLOR.get(ts, '#444'))), row=1, col=1)
    fig.update_yaxes(categoryorder='array', categoryarray=rows[::-1])
    pmax = s[['P_best_TOTEX', 'P_best_SS', 'P_best_GU']].to_numpy().max()
    fig.update_xaxes(tickformat='.0%', range=[0, min(1, 1.2 * pmax)], row=1, col=1)
    fig.update_layout(**LAYOUT, width=1400, height=170 + 34 * len(rows), barmode='group',
                      legend=dict(orientation='h', x=0.5, y=-0.12),
                      title=f'Probabilistic ranking, each KPI on its own ({n_runs} Monte-Carlo draws, {op_text})'
                            f'<br><sub>P(best) per KPI (TOTEX, GU lower is better, SS higher is better; ties share the '
                            f'draw); designs sorted by expected TOTEX rank; chosen on TOTEX: '
                            f'{s["P_best_TOTEX"].idxmax()} (P(best TOTEX) {s["P_best_TOTEX"].max():.0%})</sub>',
                      margin=dict(t=120))
    figs['ranking'] = fig

    # 3. adaptability vs lock-in (mean, whisker to the 95th percentile)
    fig = go.Figure()
    class_traces(fig, 'adaptability_mean', 'lock_in_mean', ('adaptability_mean', 'adaptability_p95'),
                 ('lock_in_mean', 'lock_in_p95'))
    fig.update_layout(**LAYOUT, width=950, height=600,
                      xaxis_title=f'Adaptability: {initial_operation} operation − best operation [CHF/m²/yr]',
                      yaxis_title='Lock-in: best operation − best design [CHF/m²/yr]',
                      title='Adaptability vs lock-in of each design: mean, whisker to the 95th percentile')
    figs['regret'] = fig
    return figs
