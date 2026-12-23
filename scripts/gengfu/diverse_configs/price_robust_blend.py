"""
price_robust_blend.py
=====================

``blend_under_price_uncertainty()``: same Monte-Carlo pipeline as ``challenge_configurations_under_uncertainty()``,
but only the electricity prices are uncertain (retail RT and feed-in FI); every other uncertain parameter is frozen
at the median of its distribution (``sample_uncertainty_draws(..., sweep_params=price_params)``). Capacities are fixed
by the design, so CAPEX is constant and the spread of TOTEX comes from the prices only.

    Inputs   uncertainty distributions   (supervisor's xlsx; only price_params are sampled)
             configurations              summary_df of generate_config(), index (design, context)
    Outputs  1. CAPEX - TOTEX band: median and 95 % interval of TOTEX per design (the "wave")
             2. blends of designs for a series of alpha: weight of every design (one colour per design)
             3. trade-off of the blends: mean TOTEX vs width of the 95 % TOTEX band

Method
    TOTEX[d, o, r]: design d, operation o (its context runs), price draw r, CHF/m2/yr.
    cost[d, r] = TOTEX of the operation used in draw r (capacities fixed; an "operation" is the dispatch REHO found
    for the design in one economic context, re-priced at the drawn RT, FI):
        operation=<context> always that context's operation (default 'baseline': same operating rule for all designs)
        operation='best'    cheapest of the design's context operations in that draw (min_o TOTEX)
        operation='blend'   mean of the operations
    Blend w (w >= 0, sum w = 1): TOTEX_blend[r] = sum_d w_d cost[d, r].
        objective(alpha) = (1 - alpha) * mean_r TOTEX_blend + alpha * dT_tail(TOTEX_blend)
        alpha = weight of the robustness term: alpha = 0 -> cheapest blend on average (A alone); alpha -> 1 ->
        narrowest TOTEX band.
        dT_tail = mean of the highest 2.5 % draws minus mean of the lowest 2.5 % (CVaR form of the 95 % interval:
             the quantile width is not convex in w, this one is, so every alpha is one linear program).
    Reported: 'dT' = plain 2.5-97.5 % quantile width (what the figures show as the 95 % interval) and 'dT_cvar' =
    dT_tail (what the optimisation uses). Both measure the same band and move together.
    Mean TOTEX and dT_tail of a blend are both linear in w, so as alpha grows the optimum jumps from one design (or
    pair) to the next; reduce_price_band() follows the same trade-off with the band width as the control, which shows
    the intermediate blends.
"""

import copy
import os
import sys

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.colors import qualitative
from scipy.optimize import linprog

from generate_config import BATTERY_DAILY_REGISTRY_ENTRY, TECH_COLOR
from challenge_configurations import DEFAULT_CORR_FACTOR, LAYOUT, _complete_designs

PRICE_PARAMS = ('electricity_retail', 'electricity_feed_in')


def blend_under_price_uncertainty(uncertainty_distributions, configurations, *, anchor=None,
                                  alphas=np.round(np.linspace(0, 1, 21), 2), price_params=PRICE_PARAMS,
                                  n_runs=1000, seed=42, operation='baseline', initial_operation='baseline', band=0.95,
                                  min_weight=0.01, robust_term='dT', tech_registry=None, corr_factor=None,
                                  out_dir=None, postprocess_dir=None):
    """
    robust_term : 'dT' (default) -> min (1 - alpha) * mean + alpha * dT_tail, a linear program.
        'variance' -> min (1 - alpha) * mean / mean_A + alpha * Var / Var_A (Markowitz, quadratic).
        Tables and figures report dT in both cases.

    Parameters
    ----------
    uncertainty_distributions : dict {id: {'rv', 'p_lower', 'p_upper'}}; only ``price_params`` are sampled.
    configurations : summary_df of generate_config(), index levels 'design' and 'context'.
    anchor : design code of scheme A; default = lowest TOTEX at ``initial_operation`` (the TOTEX optimum).
    alphas : weights of the robustness term (band width) in the objective; 1 - alpha on the mean TOTEX.
    price_params : uncertain parameters that are sampled (the others are frozen at their median).
    operation : 'best', 'blend' or a context name (see module docstring).
    band : central interval of TOTEX (0.95 -> 2.5 % tails).
    min_weight : weights below this are set to 0 (and the rest rescaled) in the reported blends.
    out_dir : folder for the figures (HTML) and the results (pickle); None = nothing written.

    Returns
    -------
    dict with
        'anchor'        design code of A
        'designs'       one row per design: tech_set, CAPEX, TOTEX median / lo / hi, dT (quantile and CVaR width)
        'blends'        one row per alpha (weight of the band width): weight of every design, CAPEX, TOTEX mean / median / lo / hi, dT, weight of A,
                        partners of A (designs with weight > 0 other than A)
        'per_draw'      design x draw TOTEX (operation applied), and the TOTEX of every blend per draw
        'draws'         the sampled prices (other parameters at their median)
        'context_points' deterministic TOTEX and SS of every design in every context (REHO fix_units runs)
        'figures'       {'capex_totex_band', 'capex_ss_band', 'blend_weights', 'blend_tradeoff', 'alpha_profile'}
    """
    if postprocess_dir:
        sys.path.insert(0, postprocess_dir)
    from uncertainty_postprocess import (DEFAULT_TECH_REGISTRY, compute_uncertain_economics,
                                         normalize_uncertainty_results, sample_uncertainty_draws)
    registry = tech_registry or {**copy.deepcopy(DEFAULT_TECH_REGISTRY), 'battery_daily': BATTERY_DAILY_REGISTRY_ENTRY}
    missing = [p for p in price_params if p not in uncertainty_distributions]
    if missing:
        raise ValueError(f'price_params not in uncertainty_distributions: {missing}')
    tail = (1 - band) / 2

    # ---- 1. Monte Carlo on the prices only: TOTEX[d, o, r], CAPEX[d], per m2 ERA ----------------------------------
    cfg, designs, operations = _complete_designs(configurations, initial_operation)
    draws = sample_uncertainty_draws(uncertainty_distributions, N_runs=n_runs, random_seed=seed,
                                     corr_factor=DEFAULT_CORR_FACTOR if corr_factor is None else corr_factor,
                                     sweep_params=list(price_params))
    mc = compute_uncertain_economics(cfg.reset_index(), draws, tech_registry=registry)
    mc = normalize_uncertainty_results(mc, tech_registry=registry, normalize_by_ERA=True)
    shape = (len(designs), len(operations), n_runs)
    totex = mc['TOTEX_perturbed'].to_numpy().reshape(shape)
    capex = mc['CAPEX_perturbed'].to_numpy().reshape(shape)[:, operations.index(initial_operation)].mean(axis=1)

    ss_do = np.repeat(cfg['SS_kpi'].to_numpy().reshape(shape[:2])[:, :, None], n_runs, axis=2)   # SS of each run
    if operation == 'best':
        op = totex.argmin(axis=1)[:, None]
        cost = totex.min(axis=1)
        ss = np.take_along_axis(ss_do, op, axis=1)[:, 0]              # SS of the operation used in each draw
    elif operation == 'blend':
        cost, ss = totex.mean(axis=1), ss_do.mean(axis=1)
    elif operation in operations:
        cost, ss = totex[:, operations.index(operation)], ss_do[:, operations.index(operation)]
    else:
        raise ValueError(f"operation must be 'best', 'blend' or one of {operations}")

    ref = cfg.xs(initial_operation, level='context').reindex(designs)
    anchor = anchor or ref['TOTEX_kpi'].idxmin()
    if anchor not in designs:
        raise ValueError(f'anchor {anchor!r} is not one of the designs {designs}')

    # ---- 2. TOTEX band of every design (the CAPEX - TOTEX "wave") -------------------------------------------------
    q = lambda a, p: np.quantile(a, p, axis=-1)
    d_tab = pd.DataFrame({
        'tech_set': ref['tech_set'].to_numpy(), 'CAPEX': capex,
        'TOTEX_mean': cost.mean(axis=1), 'TOTEX_median': np.median(cost, axis=1),
        'TOTEX_lo': q(cost, tail), 'TOTEX_hi': q(cost, 1 - tail),
        'SS_ref': ref['SS_kpi'].to_numpy(),
        'SS_median': np.median(ss, axis=1), 'SS_lo': q(ss, tail), 'SS_hi': q(ss, 1 - tail),
    }, index=pd.Index(designs, name='design'))
    d_tab['dT'] = d_tab['TOTEX_hi'] - d_tab['TOTEX_lo']
    d_tab['dT_cvar'] = [_tail_width(c, tail) for c in cost]
    d_tab = d_tab.sort_values('CAPEX')

    # ---- 3. blends: min (1 - alpha) * mean + alpha * dT_tail, one LP per alpha ----------------------------------
    rows, blend_draws = [], {}
    if robust_term not in ('dT', 'variance'):
        raise ValueError("robust_term must be 'dT' or 'variance'")
    for a in alphas:
        if robust_term == 'dT':
            w = _blend_lp(cost, 1 - float(a), tail, min_weight)          # _blend_lp takes the weight of the mean
        else:
            w = _blend_var(cost, 1 - float(a), designs.index(anchor), min_weight)
        x = w @ cost
        partners = {d: round(v, 3) for d, v in sorted(zip(designs, w), key=lambda t: -t[1]) if v > 0 and d != anchor}
        rows.append({'alpha': float(a), **dict(zip(designs, w)), 'CAPEX': float(w @ capex),
                     'TOTEX_mean': x.mean(), 'TOTEX_median': np.median(x), 'TOTEX_lo': np.quantile(x, tail),
                     'TOTEX_hi': np.quantile(x, 1 - tail), 'dT': np.quantile(x, 1 - tail) - np.quantile(x, tail),
                     'dT_cvar': _tail_width(x, tail), 'SS_ref': float(w @ ref['SS_kpi'].to_numpy()),
                     'weight_A': float(w[designs.index(anchor)]), 'partners_of_A': partners})
        blend_draws[float(a)] = x
    blends = pd.DataFrame(rows).set_index('alpha')

    per_draw = {'cost': pd.DataFrame(cost, index=pd.Index(designs, name='design'), columns=draws['run_id']),
                'blend': pd.DataFrame(blend_draws, index=draws['run_id'])}
    # deterministic result of every design in every context (fix_units runs of generate_config)
    # TOTEX without the comfort penalty, as in the Monte Carlo (get_results: CAPEX + OPEX)
    cp = cfg.assign(TOTEX=cfg['TOTEX_kpi'] - cfg['comfort_penalty_kpi'], SS=cfg['SS_kpi'])[['TOTEX', 'SS']].reset_index()
    cp['CAPEX'] = cp['design'].map(d_tab['CAPEX'])
    cp['tech_set'] = cp['design'].map(d_tab['tech_set'])
    out = {'anchor': anchor, 'designs': d_tab, 'blends': blends, 'per_draw': per_draw, 'context_points': cp,
           'draws': draws[['run_id', *price_params]],
           'settings': dict(price_params=list(price_params), n_runs=n_runs, seed=seed, operation=operation,
                            initial_operation=initial_operation, band=band, alphas=list(map(float, alphas)),
                            robust_term=robust_term)}
    out['figures'] = _figures(out, designs)
    if out_dir:
        os.makedirs(os.path.join(out_dir, 'figures'), exist_ok=True)
        with open(os.path.join(out_dir, f'price_robust_blend_{operation}.pickle'), 'wb') as fh:
            import pickle
            pickle.dump({k: v for k, v in out.items() if k != 'figures'}, fh)
        for name, fig in out['figures'].items():
            fig.write_html(os.path.join(out_dir, 'figures', f'price_blend_{name}_{operation}.html'))
    return out


def _tail_width(x, tail):
    """Mean of the highest `tail` share minus mean of the lowest `tail` share of x."""
    s = np.sort(x)
    k = max(1, int(round(tail * len(s))))
    return s[-k:].mean() - s[:k].mean()


def _blend_lp(cost, alpha, tail, min_weight):
    """Weights w minimising alpha * mean(w.cost) + (1 - alpha) * (CVaR_upper - CVaR_lower) of w.cost.

    Rockafellar-Uryasev form, beta = tail, R draws:
        CVaR_upper = t + sum(u) / (beta R),  u_r >= x_r - t, u >= 0
        CVaR_lower = s - sum(v) / (beta R),  v_r >= s - x_r, v >= 0      (mean of the lowest beta share)
    Variables [w (D), t, s, u (R), v (R)].
    """
    D, R = cost.shape
    k = 1 / (tail * R)
    b = 1 - alpha
    c = np.r_[alpha * cost.mean(axis=1), b, -b, np.full(R, b * k), np.full(R, b * k)]
    I, Z, one = np.eye(R), np.zeros((R, R)), np.ones((R, 1))
    A_ub = np.vstack([np.hstack([cost.T, -one, 0 * one, -I, Z]),          # x_r - t - u_r <= 0
                      np.hstack([-cost.T, 0 * one, one, Z, -I])])         # s - x_r - v_r <= 0
    A_eq = np.r_[np.ones(D), 0, 0, np.zeros(2 * R)][None, :]
    res = linprog(c, A_ub=A_ub, b_ub=np.zeros(2 * R), A_eq=A_eq, b_eq=[1],
                  bounds=[(0, None)] * D + [(None, None)] * 2 + [(0, None)] * (2 * R), method='highs')
    if not res.success:
        raise RuntimeError(f'blend LP failed (alpha {alpha}): {res.message}')
    w = np.clip(res.x[:D], 0, None)
    w[w < min_weight] = 0
    return w / w.sum()


def _blend_var(cost, alpha, ia, min_weight):
    """Weights minimising alpha * mean(w.cost) / mean_A + (1 - alpha) * Var(w.cost) / Var_A (w >= 0, sum 1)."""
    from scipy.optimize import minimize
    D = cost.shape[0]
    m, S = cost.mean(axis=1), np.cov(cost)
    mA, vA = m[ia], max(S[ia, ia], 1e-12)
    f = lambda w: alpha * (m @ w) / mA + (1 - alpha) * (w @ S @ w) / vA
    g = lambda w: alpha * m / mA + (1 - alpha) * 2 * (S @ w) / vA
    w0 = np.zeros(D)
    w0[ia] = 1
    res = minimize(f, w0, jac=g, bounds=[(0, 1)] * D, constraints=[{'type': 'eq', 'fun': lambda w: w.sum() - 1,
                                                                     'jac': lambda w: np.ones(D)}],
                   method='SLSQP', options={'ftol': 1e-12, 'maxiter': 500})
    if not res.success:
        raise RuntimeError(f'variance blend failed (alpha {alpha}): {res.message}')
    w = np.clip(res.x, 0, None)
    w[w < min_weight] = 0
    return w / w.sum()


def _design_colours(designs, anchor):
    pal = [c for c in qualitative.Dark24 + qualitative.Light24 if c.lower() != '#000000']
    col = {d: pal[i % len(pal)] for i, d in enumerate(d for d in designs if d != anchor)}
    col[anchor] = '#000000'                                                      # A in black
    return col


def _add_context_points(fig, cp, y):
    """The result of every design in every economic context (same CAPEX, one symbol per context), joined by a thin
    vertical line per design."""
    from generate_config import context_styles
    sym, _ = context_styles(list(dict.fromkeys(cp['context'])))
    for dsg, g in cp.groupby('design', sort=False):
        fig.add_trace(go.Scatter(x=[g['CAPEX'].iloc[0]] * 2, y=[g[y].min(), g[y].max()], mode='lines',
                                 line=dict(color='rgba(0,0,0,0.35)', width=1, dash='dot'), showlegend=False,
                                 hoverinfo='skip'))
    for c, g in cp.groupby('context', sort=False):
        fig.add_trace(go.Scatter(x=g['CAPEX'], y=g[y], mode='markers', name=f'{c} context', legendgroup='ctx',
                                 legendgrouptitle_text='deterministic result per context',
                                 marker=dict(symbol=sym[c], size=9, color='white', line=dict(color='black', width=1.2)),
                                 text=g['design'],
                                 hovertemplate=f'%{{text}} ({c})<br>CAPEX %{{x:.2f}}<br>{y} %{{y:.2f}}<extra></extra>'))


def _figures(out, designs):
    d, bl, A, st = out['designs'], out['blends'], out['anchor'], out['settings']
    col = _design_colours(designs, A)
    band_txt = f"{st['band']:.0%}"
    op_txt = {'best': 'cheapest of the 3 context operations in each draw',
              'blend': 'mean of the 3 context operations'}.get(st['operation'],
                                                               f"operation of the {st['operation']} context")
    figs = {}

    # 1. CAPEX - TOTEX band of the designs (the "wave"): every design = median + 95 % interval (error bar); the shaded
    #    envelope and the line only join neighbouring designs sorted by CAPEX (visual guide: no design lies between)
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=list(d['CAPEX']) + list(d['CAPEX'][::-1]), y=list(d['TOTEX_hi']) + list(d['TOTEX_lo'][::-1]),
                             fill='toself', fillcolor='rgba(31,119,180,0.15)', line=dict(width=0), hoverinfo='skip',
                             name=f'envelope of the {band_txt} intervals'))
    fig.add_trace(go.Scatter(x=d['CAPEX'], y=d['TOTEX_median'], mode='lines', line=dict(color='#1f77b4', width=1),
                             name='medians joined', hoverinfo='skip'))
    for ts, g in d.groupby('tech_set', sort=False):
        fig.add_trace(go.Scatter(
            x=g['CAPEX'], y=g['TOTEX_median'], mode='markers+text', text=g.index, textposition='top center',
            name=ts, marker=dict(size=9, color=TECH_COLOR.get(ts, '#444'), line=dict(color='black', width=0.5)),
            error_y=dict(type='data', symmetric=False, array=g['TOTEX_hi'] - g['TOTEX_median'],
                         arrayminus=g['TOTEX_median'] - g['TOTEX_lo'], thickness=1),
            customdata=np.c_[g['dT'], g['SS_ref']],
            hovertemplate='%{text}<br>CAPEX %{x:.2f}<br>TOTEX median %{y:.2f}<br>ΔT %{customdata[0]:.2f}'
                          '<br>SS %{customdata[1]:.0f} %<extra></extra>'))
    _add_context_points(fig, out['context_points'], 'TOTEX')
    fig.add_trace(go.Scatter(x=[d.loc[A, 'CAPEX']], y=[d.loc[A, 'TOTEX_median']], mode='markers', name=f'A = {A}',
                             marker=dict(size=16, symbol='star', color='gold', line=dict(color='black', width=1))))
    fig.update_layout(**LAYOUT, width=1000, height=620, xaxis_title='CAPEX [CHF/m²/yr]', yaxis_title='TOTEX [CHF/m²/yr]',
                      title=f"TOTEX under price uncertainty (RT, FI only; other parameters at their median), capacities "
                            f"fixed<br><sub>filled marker + bar: median and {band_txt} interval over {st['n_runs']} price "
                            f"draws ({op_txt});<br>open symbols: TOTEX at the prices of each context (○ baseline, "
                            f"△ attractive, ▽ harsh); shading joins neighbouring designs only</sub>")
    figs['capex_totex_band'] = fig

    # 1b. CAPEX - SS: SS of the operation used in each draw (it changes only when the cheapest operation changes)
    fig = go.Figure()
    for ts, g in d.groupby('tech_set', sort=False):
        fig.add_trace(go.Scatter(
            x=g['CAPEX'], y=g['SS_median'], mode='markers+text', text=g.index, textposition='top center', name=ts,
            marker=dict(size=9, color=TECH_COLOR.get(ts, '#444'), line=dict(color='black', width=0.5)),
            error_y=dict(type='data', symmetric=False, array=g['SS_hi'] - g['SS_median'],
                         arrayminus=g['SS_median'] - g['SS_lo'], thickness=1),
            hovertemplate='%{text}<br>CAPEX %{x:.2f}<br>SS median %{y:.1f} %<extra></extra>'))
    _add_context_points(fig, out['context_points'], 'SS')
    fig.add_trace(go.Scatter(x=[d.loc[A, 'CAPEX']], y=[d.loc[A, 'SS_median']], mode='markers', name=f'A = {A}',
                             marker=dict(size=16, symbol='star', color='gold', line=dict(color='black', width=1))))
    fig.update_layout(**LAYOUT, width=1000, height=620, xaxis_title='CAPEX [CHF/m²/yr]', yaxis_title='Self-sufficiency [%]',
                      title=f"SS under price uncertainty (RT, FI only), capacities fixed<br><sub>filled marker + bar: "
                            f"median and {band_txt} interval over {st['n_runs']} price draws ({op_txt});<br>SS only changes "
                            f"when another operation becomes the cheapest; open symbols: SS of each context's operation</sub>")
    figs['capex_ss_band'] = fig

    # 2. blend weights against alpha, one colour per design (A in black)
    used = [x for x in designs if (bl[x] > 0).any()]
    order = [A] + sorted([x for x in used if x != A], key=lambda x: -bl[x].sum()) if A in used else used
    fig = go.Figure()
    for x in order:
        lab = f"{x} ({d.loc[x, 'tech_set']})" + (' = A' if x == A else '')
        fig.add_trace(go.Bar(x=[f'{a:g}' for a in bl.index], y=bl[x], name=lab, marker_color=col[x],
                             hovertemplate=f'{x}: %{{y:.0%}} at α = %{{x}}<extra></extra>'))
    fig.update_layout(**LAYOUT, barmode='stack', width=1000, height=560, xaxis_title='α (weight of ΔT)',
                      yaxis=dict(title='blend weight', tickformat='.0%', range=[0, 1]),
                      title=f'Blend of A = {A} and its partners: min (1−α)·mean TOTEX + α·ΔT '
                            f'(ΔT = width of the {band_txt} TOTEX band, tail-mean form)')
    figs['blend_weights'] = fig

    # 3. trade-off: mean TOTEX vs band width of the blends (labelled by alpha), designs in the background
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=d['dT_cvar'], y=d['TOTEX_mean'], mode='markers+text', text=d.index,
                             textposition='top center', name='single designs',
                             marker=dict(size=8, color=[col.get(x, '#bbb') if x in used else '#bbb' for x in d.index]),
                             hovertemplate='%{text}<br>ΔT %{x:.2f}<br>mean TOTEX %{y:.2f}<extra></extra>'))
    fig.add_trace(go.Scatter(x=bl['dT_cvar'], y=bl['TOTEX_mean'], mode='lines+markers+text',
                             text=[f'α={a:g}' for a in bl.index], textposition='bottom right', name='blends',
                             line=dict(color='black'), marker=dict(size=7, color='black')))
    fig.update_layout(**LAYOUT, width=900, height=600, xaxis_title=f'ΔT, tail width of the {band_txt} band [CHF/m²/yr]',
                      yaxis_title='mean TOTEX [CHF/m²/yr]',
                      title='Cost - robustness trade-off of the blends (lower left is better)')
    figs['blend_tradeoff'] = fig

    # 4. share of A, mean TOTEX and dT against the weight of the robustness term (100 % - alpha): 0 = TOTEX only
    figs['alpha_profile'] = alpha_profile_figure(out)
    return figs


def alpha_profile_figure(out, title=None):
    """x: alpha in %, weight of the robustness term (0 = TOTEX only -> A).
    Left axes: share of A [%] and mean TOTEX of the blend; right axis: dT (95 % band width) of the blend."""
    bl, st = out['blends'], out['settings']
    x = np.round(100 * bl.index.to_numpy(dtype=float), 1)
    term = 'ΔT' if st.get('robust_term', 'dT') == 'dT' else 'variance'
    return _profile_figure(x, bl, out['anchor'], st['band'],
                           f'α: weight of the robustness term ({term}) in the objective [%]',
                           title or f'Blend composition, mean TOTEX and ΔT against α  —  min (1−α)·mean TOTEX + α·{term}'
                                    f'<br><sub>bars: blend composition (design code, generating method, technologies)</sub>', d_tab=out['designs'])


METHOD_SHORT = {'G0': 'anchor', 'G1': 'tariffs', 'G2': 'MGA', 'G3': 'SS target', 'G4': 'storage set',
                'G5': 'forced size / roof share'}


def _profile_figure(x, bl, A, band, xtitle, title, d_tab=None, top_alpha=None):
    """Blend composition against x [%]: touching stacked bars, one colour per design (left axis, share [%]);
    mean TOTEX (second left axis) and dT (right axis) of the blend as lines."""
    o = np.argsort(x)
    x, bl = np.asarray(x, dtype=float)[o], bl.iloc[o]
    edges = np.r_[x[0] - (x[1] - x[0]) / 2 if len(x) > 1 else x[0] - 2.5, (x[1:] + x[:-1]) / 2,
                  x[-1] + (x[-1] - x[-2]) / 2 if len(x) > 1 else x[-1] + 2.5]
    width = np.diff(edges)
    xc = (edges[1:] + edges[:-1]) / 2                                      # bar centres: bars touch without gaps
    designs = [c for c in (d_tab.index if d_tab is not None else bl.columns) if c in bl.columns and (bl[c] > 0).any()]
    designs = [A] + sorted([c for c in designs if c != A], key=lambda c: bl.columns.get_loc(c)) if A in designs         else designs
    pal = qualitative.Set2 + qualitative.Pastel1 + qualitative.Set3
    col = {d: pal[i % len(pal)] for i, d in enumerate(c for c in designs if c != A)}
    col[A] = '#9e9e9e'
    # first appearance along x -> stacking order follows the order in which the designs take over
    first = {d: int(np.argmax(bl[d].to_numpy() > 0)) for d in designs}
    fig = go.Figure()
    for d in sorted(designs, key=lambda d: (d != A, first[d])):
        lab = d if d_tab is None else f"{d} {METHOD_SHORT.get(d[:2], d[:2])} ({d_tab.loc[d, 'tech_set']})"
        fig.add_trace(go.Bar(x=xc, y=100 * bl[d], width=width, name=lab + (' = A' if d == A else ''),
                             marker=dict(color=col[d], line=dict(width=0)), legendgroup='designs',
                             legendgrouptitle_text='blend share [%]',
                             hovertemplate=f'{d}: %{{y:.0f}} %<br>x %{{x}}<extra></extra>'))
    fig.add_trace(go.Scatter(x=x, y=bl['TOTEX_mean'], mode='lines+markers', name='mean TOTEX [CHF/m²/yr]',
                             yaxis='y2', line=dict(color='#1f4e9c', width=2), legendgroup='lines',
                             legendgrouptitle_text='blend'))
    fig.add_trace(go.Scatter(x=x, y=bl['dT'], mode='lines+markers', name=f"ΔT, {band:.0%} interval width (2.5–97.5 %) [CHF/m²/yr]",
                             yaxis='y3', line=dict(color='#c0392b', width=2, dash='dash'), legendgroup='lines'))
    fig.update_layout(
        **LAYOUT, width=1150, height=600, barmode='stack', bargap=0,
        xaxis=dict(title=xtitle, domain=[0.1, 0.9], range=[edges[0], edges[-1]]),
        yaxis=dict(title='blend share [%]', range=[0, 100]),
        yaxis2=dict(title=dict(text='mean TOTEX [CHF/m²/yr]', font=dict(color='#1f4e9c')), overlaying='y', side='left',
                    anchor='free', position=0.0, tickfont=dict(color='#1f4e9c')),
        yaxis3=dict(title=dict(text='ΔT [CHF/m²/yr]', font=dict(color='#c0392b')), overlaying='y', side='right',
                    anchor='x', tickfont=dict(color='#c0392b')),
        legend=dict(x=1.08, y=1, groupclick='toggleitem'), title=title)
    if top_alpha is not None:                       # top axis: equivalent alpha of every bar (weight on dT, %)
        ta = np.asarray(top_alpha, dtype=float)[o]
        fig.add_trace(go.Scatter(x=x, y=[None] * len(x), xaxis='x2', showlegend=False, hoverinfo='skip'))
        fig.update_layout(xaxis2=dict(overlaying='x', side='top', range=[edges[0], edges[-1]], tickmode='array',
                                      tickvals=x, ticktext=[f'{100 * v:.0f}' if np.isfinite(v) else '' for v in ta],
                                      title=dict(text='equivalent α: weight of ΔT in (1−α)·mean TOTEX + α·ΔT [%]',
                                                 font=dict(size=12)), tickfont=dict(size=10)),
                          margin=dict(t=140))
    return fig


# =====================================================================================================================
# Band reduction around A: cheapest blend whose TOTEX band is r % narrower than A's (A's share is free unless
# anchor_min > 0)
# =====================================================================================================================

def reduce_price_band(uncertainty_distributions, configurations, *, anchor=None, anchor_min=0.0,
                      reductions=np.round(np.arange(0, 1.0001, 0.05), 2), district=None, out_dir=None, **mc_kwargs):
    """For every target reduction r of A's 95 % TOTEX band (price uncertainty only, same Monte Carlo as
    blend_under_price_uncertainty):

        min  mean_r TOTEX_blend    s.t.  dT(TOTEX_blend) <= (1 - r) * dT(A),   w_A >= anchor_min,  w >= 0, sum w = 1

    dT = upper 2.5 % tail mean - lower 2.5 % tail mean (linear program); the target r is on this width, the column
    'reduction_dT_%' gives the achieved reduction of the plain 2.5-97.5 % width. Targets beyond the largest reachable
    reduction are skipped; that largest reduction is added as the last row. weight_A shows where A leaves the blend.
    equivalent_alpha: the alpha of min (1 - alpha) mean + alpha dT_tail that gives the same blend (LP dual).

    Returns dict with 'anchor', 'designs' (band of every design), 'reductions' (one row per reached target: weights,
    weight of A, partners, CAPEX, TOTEX mean / lo / hi, dT, reduction of dT / of the upper end / of the lower end
    relative to A), 'per_draw', 'figures' {'capex_totex', 'weights', 'band'}.
    """
    base = blend_under_price_uncertainty(uncertainty_distributions, configurations, anchor=anchor, alphas=[0.0],
                                         **mc_kwargs)
    A, d_tab = base['anchor'], base['designs']
    C = base['per_draw']['cost']
    designs, cost = list(C.index), C.to_numpy()
    capex = d_tab['CAPEX'].reindex(designs).to_numpy()
    tail = (1 - base['settings']['band']) / 2
    ia = designs.index(A)
    dTA = _tail_width(cost[ia], tail)
    lo = lambda x: np.quantile(x, tail)
    hi = lambda x: np.quantile(x, 1 - tail)
    xa = cost[ia]

    w_min = _band_lp(cost, ia, anchor_min, tail, None)                   # narrowest band with w_A >= anchor_min
    r_max = 1 - _tail_width(w_min @ cost, tail) / dTA
    targets = [float(r) for r in reductions if r < r_max - 1e-6]
    r_end = float(np.floor(r_max * 1000) / 1000)
    if not targets or r_end > targets[-1] + 1e-6:
        targets.append(r_end)                                              # largest reachable reduction
    rows, draws_b = [], {}
    for r in targets:
        w = _band_lp(cost, ia, anchor_min, tail, (1 - r) * dTA)
        if w is None:
            continue
        x = w @ cost
        lam = _band_lp.last_dual                     # min mean + lam*dT  <=>  min (1-a) mean + a dT, a = lam/(1+lam)
        rows.append({'target_reduction': r, **dict(zip(designs, w)), 'weight_A': w[ia],
                     'price_of_robustness': lam, 'equivalent_alpha': lam / (1 + lam),
                     'partners_of_A': {d: round(v, 3) for d, v in sorted(zip(designs, w), key=lambda t: -t[1])
                                       if v > 0 and d != A},
                     'CAPEX': w @ capex, 'TOTEX_mean': x.mean(), 'TOTEX_lo': lo(x), 'TOTEX_hi': hi(x),
                     'dT': hi(x) - lo(x), 'dT_cvar': _tail_width(x, tail),
                     'reduction_dT_%': 100 * (1 - (hi(x) - lo(x)) / (hi(xa) - lo(xa))),
                     'upper_end_change': hi(x) - hi(xa), 'lower_end_change': lo(x) - lo(xa),
                     'mean_TOTEX_change': x.mean() - xa.mean()})
        draws_b[r] = x
    red = pd.DataFrame(rows).set_index('target_reduction')
    out = {'anchor': A, 'district': district, 'anchor_min': anchor_min, 'designs': d_tab, 'reductions': red,
           'per_draw': {'cost': C, 'blend': pd.DataFrame(draws_b, index=C.columns)}, 'settings': base['settings']}
    out['figures'] = _reduction_figures(out, designs)
    if out_dir:
        import pickle
        os.makedirs(os.path.join(out_dir, 'figures'), exist_ok=True)
        with open(os.path.join(out_dir, 'price_band_reduction.pickle'), 'wb') as fh:
            pickle.dump({k: v for k, v in out.items() if k != 'figures'}, fh)
        for name, fig in out['figures'].items():
            fig.write_html(os.path.join(out_dir, 'figures', f'price_band_reduction_{name}.html'))
    return out


def _band_lp(cost, ia, anchor_min, tail, dT_max):
    """dT_max None: min dT (CVaR width) s.t. w_A >= anchor_min. Else: min mean s.t. dT <= dT_max, w_A >= anchor_min.
    Variables [w (D), t, s, u (R), v (R)]; dT = t - s + k (sum u + sum v), k = 1 / (tail R). None if infeasible."""
    D, R = cost.shape
    k = 1 / (tail * R)
    I, Z, one = np.eye(R), np.zeros((R, R)), np.ones((R, 1))
    width = np.r_[np.zeros(D), 1, -1, np.full(2 * R, k)]
    A_ub = [np.hstack([cost.T, -one, 0 * one, -I, Z]), np.hstack([-cost.T, 0 * one, one, Z, -I])]
    b_ub = [np.zeros(2 * R)]
    if dT_max is None:
        c = width
    else:
        c = np.r_[cost.mean(axis=1), 0, 0, np.zeros(2 * R)]
        A_ub.append(width[None, :])
        b_ub.append([dT_max])
    bounds = [(anchor_min if i == ia else 0, None) for i in range(D)] + [(None, None)] * 2 + [(0, None)] * (2 * R)
    res = linprog(c, A_ub=np.vstack(A_ub), b_ub=np.concatenate(b_ub),
                  A_eq=np.r_[np.ones(D), 0, 0, np.zeros(2 * R)][None, :], b_eq=[1], bounds=bounds, method='highs')
    if not res.success:
        return None
    w = np.clip(res.x[:D], 0, None)
    w[(w < 1e-3) & (np.arange(D) != ia)] = 0
    w = w / w.sum()
    # price of robustness: extra mean TOTEX per CHF of band width removed (dual of the width constraint)
    _band_lp.last_dual = float(-res.ineqlin.marginals[-1]) if dT_max is not None else np.nan
    return w


def _reduction_figures(out, designs):
    from plotly.colors import sample_colorscale
    d, red, A = out['designs'], out['reductions'], out['anchor']
    name = f"{out['district']}: " if out['district'] else ''
    col = _design_colours(designs, A)
    figs = {}
    pct = lambda r: f'−{100 * r:.0f} %'

    # 1. CAPEX - TOTEX: band of every design (grey wave) + the blends (coloured by target reduction, 95 % interval)
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=list(d['CAPEX']) + list(d['CAPEX'][::-1]), y=list(d['TOTEX_hi']) + list(d['TOTEX_lo'][::-1]),
                             fill='toself', fillcolor='rgba(150,150,150,0.18)', line=dict(width=0), hoverinfo='skip',
                             name="envelope of the single designs' 95 % intervals"))
    fig.add_trace(go.Scatter(x=d['CAPEX'], y=d['TOTEX_median'], mode='markers+text', text=d.index,
                             textposition='top center', textfont=dict(size=9, color='#777'),
                             name='single designs (median, 95 %)', marker=dict(size=7, color='#999'),
                             error_y=dict(type='data', symmetric=False, array=d['TOTEX_hi'] - d['TOTEX_median'],
                                          arrayminus=d['TOTEX_median'] - d['TOTEX_lo'], thickness=1, color='#bbb')))
    cols = sample_colorscale('Viridis', list(np.linspace(0, 0.9, max(len(red), 2))))
    for (r, row), c in zip(red.iterrows(), cols):
        med = float(np.median(out['per_draw']['blend'][r]))
        fig.add_trace(go.Scatter(
            x=[row['CAPEX']], y=[med], mode='markers', name=('A' if r == 0 else 'blend') + f' {pct(r)}',
            marker=dict(size=13 if r == 0 else 9, color=c, symbol='star' if r == 0 else 'circle',
                        line=dict(color='black', width=0.6)),
            error_y=dict(type='data', symmetric=False, array=[row['TOTEX_hi'] - med], arrayminus=[med - row['TOTEX_lo']],
                         thickness=2, color=c),
            hovertemplate=f"{pct(r)}<br>CAPEX %{{x:.2f}}<br>TOTEX %{{y:.2f}} [{row['TOTEX_lo']:.2f}, "
                          f"{row['TOTEX_hi']:.2f}]<br>A {row['weight_A']:.0%} + {row['partners_of_A']}<extra></extra>"))
    fig.update_layout(**LAYOUT, width=1050, height=640, xaxis_title='CAPEX [CHF/m²/yr]', yaxis_title='TOTEX [CHF/m²/yr]',
                      title=f'{name}TOTEX under price uncertainty: single designs (grey) and the cheapest blend for '
                            f'each band reduction around A = {A}, median and 95 % interval'
                            + (f' (A ≥ {out["anchor_min"]:.0%})' if out['anchor_min'] > 0 else '')
                            + '<br><sub>grey shading joins neighbouring designs only</sub>')
    figs['capex_totex'] = fig

    # 2. blend weights against the target reduction (one colour per design, A in black)
    used = [x for x in designs if (red[x] > 0).any()]
    order = [A] + sorted([x for x in used if x != A], key=lambda x: -red[x].sum())
    fig = go.Figure()
    for x in order:
        fig.add_trace(go.Bar(x=[pct(r) for r in red.index], y=red[x], marker_color=col[x],
                             name=f"{x} ({d.loc[x, 'tech_set']})" + (' = A' if x == A else ''),
                             hovertemplate=f'{x}: %{{y:.0%}}<extra></extra>'))
    fig.update_layout(**LAYOUT, barmode='stack', width=950, height=520,
                      xaxis_title="target reduction of A's 95 % band",
                      yaxis=dict(title='blend weight', tickformat='.0%', range=[0, 1]),
                      title=f'{name}cheapest blend for each band reduction (A = {A})'
                            + (f', A kept at ≥ {out["anchor_min"]:.0%}' if out['anchor_min'] > 0 else ''))
    figs['weights'] = fig

    # 3. what moves: upper end, lower end and mean TOTEX of the blend against the achieved reduction
    fig = go.Figure()
    xr = red['reduction_dT_%']
    for k, lab, c, dash in (('TOTEX_hi', 'upper end (97.5 %)', '#d62728', 'solid'), ('TOTEX_mean', 'mean', 'black', 'dot'),
                            ('TOTEX_lo', 'lower end (2.5 %)', '#1f77b4', 'solid')):
        fig.add_trace(go.Scatter(x=xr, y=red[k], mode='lines+markers', name=lab, line=dict(color=c, dash=dash)))
    fig.update_layout(**LAYOUT, width=900, height=520, xaxis_title='achieved reduction of the 95 % band [%]',
                      yaxis_title='TOTEX [CHF/m²/yr]', title=f'{name}which end of the band moves')
    figs['band'] = fig

    # 4. share of A, mean TOTEX and dT against the achieved band reduction (same layout as alpha_profile)
    figs['profile'] = _profile_figure(100 * red.index.to_numpy(dtype=float), red, A, out['settings']['band'],
                                      "target reduction of A's 95 % band (tail-mean width) [%]",
                                      f'{name}blend composition, mean TOTEX and ΔT against the band reduction<br><sub>x: target reduction of '
                                      f'the tail-mean width; ΔT line: plain 2.5–97.5 % width; top: equivalent α</sub>', d_tab=d,
                                      top_alpha=red['equivalent_alpha'].to_numpy())
    return figs


def compare_band_reduction(results):
    """results = {district: reduce_price_band(...) output}. Table: one row per district (A, its band, largest
    reduction, change of the upper end / lower end / mean there). Figure: band and mean of the blend vs reduction."""
    from plotly.subplots import make_subplots
    rows = []
    fig = make_subplots(rows=1, cols=len(results), subplot_titles=[f'{k} (A = {v["anchor"]})' for k, v in results.items()],
                        horizontal_spacing=0.06)
    for j, (k, v) in enumerate(results.items(), start=1):
        red = v['reductions']
        a, m = red.iloc[0], red.iloc[-1]
        inA = red[red['weight_A'] > 0.01].iloc[-1]                       # last reduction with A still in the blend
        rows.append({'district': k, 'A': v['anchor'], 'A_TOTEX_mean': a['TOTEX_mean'], 'A_lo': a['TOTEX_lo'],
                     'A_hi': a['TOTEX_hi'], 'A_dT': a['dT'],
                     'A_in_blend_until_%': inA['reduction_dT_%'], 'weight_A_there': inA['weight_A'],
                     'partners_there': inA['partners_of_A'], 'upper_end_change_there': inA['upper_end_change'],
                     'lower_end_change_there': inA['lower_end_change'], 'mean_change_there': inA['mean_TOTEX_change'],
                     'max_reduction_%': m['reduction_dT_%'], 'blend_at_max': m['partners_of_A']})
        xr = list(red['reduction_dT_%'])
        fig.add_trace(go.Scatter(x=xr + xr[::-1], y=list(red['TOTEX_hi']) + list(red['TOTEX_lo'])[::-1],
                                 fill='toself', fillcolor='rgba(31,119,180,0.2)', line=dict(width=0), showlegend=j == 1,
                                 name='95 % band of the blend', hoverinfo='skip'), row=1, col=j)
        fig.add_trace(go.Scatter(x=xr, y=red['TOTEX_mean'], mode='lines+markers', line=dict(color='black'),
                                 showlegend=j == 1, name='mean TOTEX'), row=1, col=j)
        fig.update_xaxes(title_text='band reduction [%]', row=1, col=j)
    fig.update_yaxes(title_text='TOTEX [CHF/m²/yr]', row=1, col=1)
    fig.update_layout(**LAYOUT, width=330 * len(results) + 150, height=480,
                      title='TOTEX band of the blend around A as the band is reduced (price uncertainty only)')
    return pd.DataFrame(rows).set_index('district'), fig
