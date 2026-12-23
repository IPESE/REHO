"""
alpha_blend.py
==============

``alpha_blend_sweep()``: blends of the selected designs for a series of alpha, starting from the TOTEX optimum of the
baseline context (alpha = 0 -> 100 % of that design, e.g. G0-01).

    objective(alpha) = (1 - alpha) * mean_r TOTEX_blend[r] + alpha * dT(TOTEX_blend)
    TOTEX_blend[r]   = sum_d w_d * cost[d, r]      (w >= 0, sum w = 1)

Uses the SAME Monte-Carlo draws and the same per-draw TOTEX as challenge_configurations_under_uncertainty()
(``ch['per_draw']['cost']``: all uncertain parameters sampled; use operation='baseline' in the challenge call so that
every design always runs with its baseline-context dispatch, user decision 2026-12-02). Nothing is re-sampled, so the blend points sit exactly on the clouds of the
capex_totex_cloud_contexts figure.

dT in the objective = CVaR form of the 95 % band (mean of the highest 2.5 % draws minus mean of the lowest 2.5 %),
which keeps every alpha one linear program (price_robust_blend._blend_lp). Tables and figures report the plain
2.5-97.5 % quantile band (TOTEX_lo, TOTEX_hi, dT) and the CVaR width (dT_cvar).

The original figures (capex_totex_cloud_contexts, capex_ss_cloud_contexts) are NOT changed: the blend figures are
built on fresh copies (challenge_configurations._cloud_by_context is called again).
"""

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.colors import sample_colorscale

from challenge_configurations import LAYOUT, _cloud_by_context
from price_robust_blend import _blend_lp, _tail_width

ALPHAS_20 = np.linspace(0, 1, 20)


def alpha_blend_sweep(ch, configurations, *, alphas=ALPHAS_20, anchor=None, initial_operation='baseline', band=0.95,
                      min_weight=0.01, district='', out_dir=None):
    """
    ch : output of challenge_configurations_under_uncertainty() (uses ch['per_draw'] and ch['summary']).
    configurations : summary_df of generate_config() (to find the baseline TOTEX optimum).
    alphas : weight of dT in the objective (20 values in [0, 1] by default).
    anchor : starting design; default = lowest TOTEX in the initial_operation context (TOTEX optimum).

    Returns dict 'anchor', 'sweep' (one row per alpha: weights, CAPEX, TOTEX mean / median / lo / hi, dT, dT_cvar,
    SS median / lo / hi, change vs anchor), 'figures' {'alpha_profile', 'capex_totex_cloud_contexts_blend'} (no SS overlay: user 2026-12-02).
    """
    pdw, s = ch['per_draw'], ch['summary']
    designs = list(pdw['cost'].index)
    cost, capex, ss = (pdw[k].loc[designs].to_numpy() for k in ('cost', 'capex', 'SS'))
    ref = configurations.xs(initial_operation, level='context')
    anchor = anchor or ref['TOTEX_kpi'].idxmin()
    tail = (1 - band) / 2
    sw = pd.DataFrame([{'alpha': float(a), **_row(_blend_lp(cost, 1 - float(a), tail, min_weight), designs, cost,
                                                  capex, ss, tail)} for a in alphas]).set_index('alpha')
    sw = _finish(sw)
    out = {'anchor': anchor, 'sweep': sw, 'designs': designs}
    out['figures'] = {'alpha_profile': _alpha_profile(sw, designs, anchor, district, mode='alpha'),
                      'capex_totex_cloud_contexts_blend': _overlay(ch, sw, 'TOTEX', anchor, district, mode='alpha')}
    if out_dir:                                       # one pickle for the whole sweep + HTML figures, own file names
        import os
        os.makedirs(os.path.join(out_dir, 'figures'), exist_ok=True)
        sw.to_pickle(os.path.join(out_dir, f'alpha_blend_sweep_{len(sw)}.pickle'))
        for name, fig in out['figures'].items():
            fig.write_html(os.path.join(out_dir, 'figures', f'alpha_blend_{name}.html'))
    return out


def _row(w, designs, cost, capex, ss, tail):
    x, cx, sx = w @ cost, w @ capex, w @ ss
    return {**dict(zip(designs, w)),
            'blend': ' + '.join(f'{v:.0%} {d}' for d, v in sorted(zip(designs, w), key=lambda t: -t[1]) if v > 0),
            'CAPEX': np.median(cx), 'TOTEX_mean': x.mean(), 'TOTEX_median': np.median(x),
            'TOTEX_lo': np.quantile(x, tail), 'TOTEX_hi': np.quantile(x, 1 - tail), 'dT_cvar': _tail_width(x, tail),
            'SS_median': np.median(sx), 'SS_lo': np.quantile(sx, tail), 'SS_hi': np.quantile(sx, 1 - tail)}


def _finish(sw):
    sw['dT'] = sw['TOTEX_hi'] - sw['TOTEX_lo']
    a0 = sw.iloc[0]
    for k in ('TOTEX_mean', 'TOTEX_lo', 'TOTEX_hi', 'dT'):
        sw[f'd_{k}'] = sw[k] - a0[k]                                        # change vs the anchor alone
    return sw


def _alpha_colours(alphas):
    return sample_colorscale('Viridis', list(np.asarray(alphas) / max(max(alphas), 1e-12)))


def _overlay(ch, sw, kpi, anchor, district, mode='alpha'):
    """Copy of capex_<kpi>_cloud_contexts + the blend path: one marker per alpha (colour = alpha), bar = 95 % band,
    path joins the alphas; dashed lines = the anchor's (alpha = 0) mean TOTEX and band."""
    n_runs = ch['per_draw']['cost'].shape[1]
    fig = _cloud_by_context(ch['summary'], ch['per_draw'], kpi, n_runs)        # fresh copy, original untouched
    y, lo, hi = (('TOTEX_mean', 'TOTEX_lo', 'TOTEX_hi') if kpi == 'TOTEX' else ('SS_median', 'SS_lo', 'SS_hi'))
    a0 = sw.iloc[0]
    if kpi == 'TOTEX':
        for k, dash, lab in ((y, 'dash', 'mean'), (lo, 'dot', '2.5 %'), (hi, 'dot', '97.5 %')):
            fig.add_hline(y=a0[k], line=dict(color='black', width=1, dash=dash), opacity=0.6,
                          annotation_text=f'{anchor} alone {lab}: {a0[k]:.2f}', annotation_position='top left',
                          annotation_font_size=10)
    p = sw.index.to_numpy()
    pmax = 1.0 if mode == 'alpha' else max(p.max(), 1e-9)
    col = sample_colorscale('Viridis', list(p / pmax))
    plab = (lambda v: f'α={v:.2f}') if mode == 'alpha' else (lambda v: f'−{v:.0f}%')
    pname = 'α' if mode == 'alpha' else 'ΔT red. [%]'
    fig.add_trace(go.Scatter(x=sw['CAPEX'], y=sw[y], mode='lines', line=dict(color='black', width=1.5),
                             name='blend path (α = 0 → 1)' if mode == 'alpha' else 'blend path (ΔT target ↓)',
                             legendgroup='blend', legendgrouptitle_text='blend'))
    sets = sw[[c for c in sw.columns if c in ch['per_draw']['cost'].index]].gt(0).apply(lambda r: tuple(r), axis=1)
    new = sets.ne(sets.shift())                                             # label where the set of designs changes
    fig.add_trace(go.Scatter(
        x=sw['CAPEX'], y=sw[y], mode='markers+text', name=f'blend at each {pname} (95 % band)', legendgroup='blend',
        text=[plab(a) if n else '' for a, n in zip(sw.index, new)], textposition='bottom right',
        textfont=dict(size=10),
        marker=dict(size=11, symbol='star', color=col, line=dict(color='black', width=0.8)),
        error_y=dict(type='data', symmetric=False, array=sw[hi] - sw[y], arrayminus=sw[y] - sw[lo],
                     thickness=1, width=3, color='rgba(0,0,0,0.5)'),
        customdata=np.c_[sw.index, sw['blend'], sw[lo], sw[hi], sw['dT']],
        hovertemplate=f'{pname} %{{customdata[0]:.2f}}: %{{customdata[1]}}'+'<br>CAPEX %{x:.2f}<br>' +
                      (f'mean TOTEX %{{y:.2f}}' if kpi == 'TOTEX' else 'SS median %{y:.1f}') +
                      '<br>95 %: %{customdata[2]:.2f} – %{customdata[3]:.2f} (ΔT %{customdata[4]:.2f})<extra></extra>'))
    fig.add_trace(go.Scatter(x=[None], y=[None], mode='markers', showlegend=False, hoverinfo='skip',
                             marker=dict(colorscale='Viridis', cmin=0, cmax=pmax, color=[0], showscale=True,
                                         colorbar=dict(title=pname, len=0.35, y=0.15, x=1.02, thickness=12))))
    what = 'mean TOTEX' if kpi == 'TOTEX' else 'median SS'
    head = (f'blends minimising (1−α)·mean TOTEX + α·ΔT, from {anchor} (α = 0) to α = 1' if mode == 'alpha' else
            f'lowest-mean-TOTEX blends for {len(sw)} ΔT targets, from {anchor} to the narrowest band')
    fig.update_layout(title=f'{district} – CAPEX vs {kpi}: {head}<br><sub>clouds and shapes as in capex_{kpi.lower()}_'
                            f'cloud_contexts; ★ = blend ({what}, bar = 2.5–97.5 % of the draws), colour = {pname}; '
                            f'blend CAPEX = median of Σ w·CAPEX</sub>')
    return fig


TOTEX_RANGE = (0, 40)     # same axes for every district [CHF/m2/yr]
DT_RANGE = (0, 40)


def _alpha_profile(sw, designs, anchor, district, mode='alpha', totex_range=TOTEX_RANGE, dt_range=DT_RANGE):
    """One panel vs alpha: blend composition as thin pale stacked bars (right axis, %), TOTEX of the blend
    (2.5 %, mean, 97.5 %, shaded band; left axis) and dT (outer right axis). Axis ranges fixed so that the
    districts can be compared."""
    from plotly.colors import qualitative, hex_to_rgb
    used = [d for d in designs if sw[d].max() > 0]
    order = [anchor] + [d for d in used if d != anchor]
    pal = ['#000000'] + [c for c in qualitative.Dark24 if c.lower() != '#000000']
    rgba = lambda c, a: 'rgba({},{},{},{})'.format(*hex_to_rgb(c), a)
    x = sw.index.to_numpy()
    if mode == 'alpha':
        xl, bw, xr, dtk, xt = 'α', 0.018, [-0.03, 1.03], 0.1, 'α (weight of ΔT)'
    else:
        span = max(x.max(), 1e-9)
        xl, bw, xr, dtk, xt = 'ΔT red.', 0.018 * span, [-0.03 * span, 1.03 * span], None, \
            'reduction of the band width ΔT vs the anchor [%] (target on its CVaR form)'
    fig = go.Figure()
    for i, d in enumerate(order):
        c = pal[i % len(pal)]
        fig.add_trace(go.Bar(x=x, y=sw[d] * 100, name=d, width=bw, yaxis='y3', legendgroup='w',
                             legendgrouptitle_text='blend weight [%] (bars)',
                             marker=dict(color=rgba(c, 0.30), line=dict(color=rgba(c, 0.6), width=0.5)),
                             hovertemplate=f'{d}: %{{y:.0f}} %<extra>{xl} %{{x:.2f}}</extra>'))
    fig.add_trace(go.Scatter(x=np.r_[x, x[::-1]], y=np.r_[sw['TOTEX_hi'], sw['TOTEX_lo'][::-1]], fill='toself',
                             fillcolor='rgba(31,119,180,0.15)', line=dict(width=0), name='95 % band of the blend',
                             legendgroup='t', legendgrouptitle_text='TOTEX of the blend (left axis)', hoverinfo='skip'))
    for k, name in (('TOTEX_hi', '97.5 %'), ('TOTEX_mean', 'mean'), ('TOTEX_lo', '2.5 %')):
        fig.add_trace(go.Scatter(x=x, y=sw[k], mode='lines+markers', name=name, legendgroup='t',
                                 line=dict(color='#1f77b4', width=2.5 if k == 'TOTEX_mean' else 1),
                                 marker=dict(size=5), hovertemplate=f'{name} %{{y:.2f}}<extra>{xl} %{{x:.2f}}</extra>'))
    fig.add_trace(go.Scatter(x=x, y=sw['dT'], mode='lines+markers', name='ΔT (right axis)', yaxis='y2',
                             legendgroup='d', legendgrouptitle_text='band width',
                             line=dict(color='#d62728', width=1.5, dash='dot'), marker=dict(size=5, symbol='square'),
                             hovertemplate='ΔT %{y:.2f}<extra>'+xl+' %{x:.2f}</extra>'))
    a0 = sw.iloc[0]
    fig.update_layout(
        **LAYOUT, barmode='stack', bargap=0, width=1100, height=620, margin=dict(t=100, r=40),
        title=(f'{district} – blend vs α, objective (1−α)·mean TOTEX + α·ΔT' if mode == 'alpha' else
               f'{district} – lowest-mean-TOTEX blend vs ΔT target') +
              f' ({anchor} alone: mean {a0["TOTEX_mean"]:.2f}, 95 % {a0["TOTEX_lo"]:.2f}–{a0["TOTEX_hi"]:.2f}, '
              f'ΔT {a0["dT"]:.2f})<br><sub>{len(sw)} ' + ('values of α' if mode == 'alpha' else
              'ΔT targets, equally spaced from the anchor to the narrowest band') +
              '; ΔT = 2.5–97.5 % width (the LP uses its CVaR form); same axis ranges for all districts</sub>',
        xaxis=dict(title=xt, range=xr, domain=[0, 0.84], dtick=dtk),
        yaxis=dict(title='TOTEX [CHF/m²/yr]', range=list(totex_range)),
        yaxis2=dict(title=dict(text='ΔT [CHF/m²/yr]', font=dict(color='#d62728')), range=list(dt_range),
                    overlaying='y', side='right', anchor='x', showgrid=False, tickfont=dict(color='#d62728')),
        yaxis3=dict(title=dict(text='blend weight [%]', font=dict(color='#888')), range=[0, 100], overlaying='y',
                    side='right', anchor='free', position=0.92, showgrid=False, tickfont=dict(color='#888')),
        legend=dict(x=1.0, xanchor='left', groupclick='toggleitem'))
    # draw the bars behind the lines
    fig.data = tuple([t for t in fig.data if isinstance(t, go.Bar)] + [t for t in fig.data if not isinstance(t, go.Bar)])
    return fig


# =====================================================================================================================
# Two separate directions (user decision 2026-12-16): possible loss L and possible gain G instead of one band width
# =====================================================================================================================

# one colour per design, the same in every district
LG_COLORS = {'G2-05': '#0072B2', 'G2-06': '#56B4E9', 'G3-01': '#009E73', 'G2-02': '#A6D854', 'G2-03': '#E69F00',
             'G1-01': '#6A51A3', 'G4-01': '#CC79A7', 'G2-04': '#D55E00', 'G5-03': '#8C6D31', 'G2-01': '#F0C808'}


def alpha_LG_sweep(ch, configurations, *, alphas=ALPHAS_20, anchor=None, initial_operation='baseline', band=0.95,
                   max_designs=3, district='', out_dir=None):
    """
    Two sweeps on the same draws as alpha_blend_sweep():

        L = P97.5 - median   possible loss (smaller is better)      direction 'L': min (1 - alpha) * mean + alpha * L
        G = median - P2.5    possible gain (larger is better)       direction 'G': min (1 - alpha) * mean - alpha * G
        W = L + G            width of the 95 % band

    L and G are relative to the median of the blend itself: they measure the uncertainty, not the cost level (no limit
    on the upper end). Not one objective L - G: it equals P97.5 + P2.5 - 2 median, i.e. skewness, so a narrow and a wide
    symmetric band would score the same.
    G is not convex, so there is no LP: all single designs, pairs (5 % steps) and triples (10 % steps) are evaluated, and
    the 30 best are refined by moving 1 % between designs (at most max_designs <= 3 designs). Heuristic, not a proof of
    optimality. Quantiles are the plain ones, the same as in the figures.

    Returns dict 'anchor', 'sweep' {'L', 'G'} (one row per alpha: weights, blend, CAPEX, TOTEX_mean / median / lo / hi,
    L, G, W, and the best SINGLE design with its values), 'designs' (the same KPIs per design), 'settings', 'figures'.
    """
    if not 1 <= max_designs <= 3:
        raise ValueError('max_designs must be 1, 2 or 3')
    cost = ch['per_draw']['cost']
    names, X = list(cost.index), cost.to_numpy()
    capex = ch['per_draw']['capex'].loc[names].to_numpy()
    tail = (1 - band) / 2
    anchor = anchor or configurations.xs(initial_operation, level='context')['TOTEX_kpi'].idxmin()
    P = _candidates(len(names), max_designs)                                    # weights in integer percent
    K = _lg_kpis(P, X, tail)
    single = K.iloc[:len(names)].set_axis(names)                                # the first rows are the single designs
    single.index.name = 'design'
    obj = {'L': lambda k, a: (1 - a) * k['TOTEX_mean'] + a * k['L'],
           'G': lambda k, a: (1 - a) * k['TOTEX_mean'] - a * k['G']}
    sweep = {}
    for direction, fun in obj.items():
        rows = []
        for a in alphas:
            p, k = _refine(P, K, X, tail, max_designs, lambda t, a=a: fun(t, a))
            s = fun(single, a).idxmin()
            rows.append({'alpha': float(a), **dict(zip(names, p / 100)),
                         'blend': ' + '.join(f'{v}% {d}' for v, d in sorted(zip(p, names), key=lambda t: -t[0]) if v),
                         'CAPEX': np.median(p / 100 @ capex), **k.to_dict(), 'single': s,
                         **{f'single_{c}': single.at[s, c] for c in ('TOTEX_mean', 'TOTEX_median', 'L', 'G', 'W')}})
        sweep[direction] = pd.DataFrame(rows).set_index('alpha')
    out = {'anchor': anchor, 'sweep': sweep, 'designs': single,
           'settings': {'band': band, 'max_designs': max_designs, 'n_runs': X.shape[1], 'district': district,
                        'grid': 'pairs 5 %, triples 10 %, refined to 1 %'}}
    out['figures'] = {'profile': _lg_profile(out), 'scatter': _lg_scatter(out)}
    if out_dir:
        import os
        os.makedirs(os.path.join(out_dir, 'figures'), exist_ok=True)
        pd.to_pickle({k: v for k, v in out.items() if k != 'figures'},
                     os.path.join(out_dir, f'alpha_LG_sweep_{len(alphas)}.pickle'))
        for name, fig in out['figures'].items():
            fig.write_html(os.path.join(out_dir, 'figures', f'alpha_LG_{name}.html'))
    return out


def _candidates(n, max_designs):
    from itertools import combinations
    rows = [100 * np.eye(n, dtype=int)]
    for size, step in ((2, 5), (3, 10)):
        if size > max_designs:
            break
        parts = [(i,) if size == 2 else (i, j) for i in range(step, 100, step)
                 for j in (range(step, 100 - i, step) if size == 3 else [0])]
        for c in combinations(range(n), size):
            m = np.zeros((len(parts), n), dtype=int)
            m[:, list(c[:-1])] = parts
            m[:, c[-1]] = 100 - m.sum(axis=1)
            rows.append(m)
    return np.vstack(rows)


def _lg_kpis(P, X, tail):
    """Mean, median, band ends, L, G, W of the TOTEX of each weight row of P (percent)."""
    res = []
    for i in range(0, len(P), 500):                                             # blocks: little memory
        x = P[i:i + 500] / 100 @ X
        lo, md, hi = np.quantile(x, [tail, 0.5, 1 - tail], axis=1)
        res.append(np.c_[x.mean(axis=1), md, lo, hi, hi - md, md - lo, hi - lo])
    return pd.DataFrame(np.vstack(res), columns=['TOTEX_mean', 'TOTEX_median', 'TOTEX_lo', 'TOTEX_hi', 'L', 'G', 'W'])


def _refine(P, K, X, tail, max_designs, fun):
    best = (np.inf, None, None)
    n = P.shape[1]
    for i in np.argsort(fun(K).to_numpy(), kind='stable')[:30]:
        p, k, v = P[i].copy(), K.iloc[i], fun(K.iloc[i])
        while True:
            moves = []
            for a in np.flatnonzero(p):
                for b in range(n):
                    q = p.copy()
                    q[a] -= 1
                    q[b] += 1
                    if a != b and (q > 0).sum() <= max_designs:
                        moves.append(q)
            if not moves:
                break
            kk = _lg_kpis(np.array(moves), X, tail)
            vv = fun(kk)
            j = int(vv.to_numpy().argmin())
            if vv.iloc[j] >= v - 1e-9:
                break
            p, k, v = moves[j], kk.iloc[j], vv.iloc[j]
        if v < best[0] - 1e-9:
            best = (v, p, k)
    return best[1], best[2]


def _lg_profile(out):
    """Left: direction L, right: direction G. Top: composition of the blend; bottom: L, G of the blend."""
    from plotly.subplots import make_subplots
    sw, names, st = out['sweep'], list(out['designs'].index), out['settings']
    used = [d for d in names if max(sw['L'][d].max(), sw['G'][d].max()) > 0]
    used = [out['anchor']] + [d for d in used if d != out['anchor']] if out['anchor'] in used else used
    col = {d: '#444444' if d == out['anchor'] else LG_COLORS.get(d, '#999999') for d in used}
    fig = make_subplots(rows=2, cols=2, shared_xaxes=True, shared_yaxes='rows', vertical_spacing=0.08,
                        horizontal_spacing=0.06, row_heights=[0.5, 0.5],
                        subplot_titles=('<b>Reduce the possible loss</b>: min (1−α)·mean + α·L',
                                        '<b>Increase the possible gain</b>: min (1−α)·mean − α·G', '', ''))
    for c, d in enumerate(('L', 'G'), start=1):
        t = sw[d]
        for k in used:
            fig.add_trace(go.Bar(x=t.index, y=t[k] * 100, name=k, marker=dict(color=col[k], line_width=0), width=0.045,
                                 legendgroup=k, showlegend=c == 1, customdata=t['blend'],
                                 hovertemplate='α %{x:.2f}: %{customdata}<extra></extra>'), row=1, col=c)
        for y, name, colour in (('L', 'L = P97.5 − median (loss)', '#C0392B'), ('G', 'G = median − P2.5 (gain)', '#2A7F9E')):
            fig.add_trace(go.Scatter(x=t.index, y=t[y], name=name, mode='lines+markers', line=dict(color=colour, width=2.5),
                                     marker=dict(size=6), legendgroup=y, showlegend=c == 1), row=2, col=c)
        fig.add_trace(go.Scatter(x=t.index, y=t['TOTEX_mean'] - t['TOTEX_mean'].iloc[0], name='extra mean TOTEX vs α = 0',
                                 mode='lines', line=dict(color='#444444', width=1.5, dash='dash'), legendgroup='m',
                                 showlegend=c == 1), row=2, col=c)
        fig.update_xaxes(title_text='α (weight of the uncertainty term)', range=[-0.04, 1.04], row=2, col=c)
    fig.update_yaxes(title_text='blend [%]', range=[0, 100], row=1, col=1)
    top = max(max(t['L'].max(), t['G'].max(), (t['TOTEX_mean'] - t['TOTEX_mean'].iloc[0]).max()) for t in sw.values())
    fig.update_yaxes(title_text='CHF/m²/yr', range=[0, 1.08 * top], row=2, col=1)
    fig.update_layout(**LAYOUT, barmode='stack', width=1150, height=650, margin=dict(t=100, r=250),
                      title=f"{st['district']}: blends for a smaller loss and for a larger gain")
    return fig


def _lg_scatter(out):
    """Every single design in the L-G plane and the two blend paths (alpha 0 -> 1)."""
    d, st = out['designs'], out['settings']
    fig = go.Figure()
    m = max(d['L'].max(), d['G'].max()) * 1.08
    fig.add_trace(go.Scatter(x=[0, m], y=[0, m], mode='lines', line=dict(color='#BBBBBB', dash='dot', width=1.2),
                             name='L = G', hoverinfo='skip'))
    for k, name, colour in (('L', 'direction L: smaller loss', '#C0392B'), ('G', 'direction G: larger gain', '#2A7F9E')):
        t = out['sweep'][k]
        fig.add_trace(go.Scatter(x=t['L'], y=t['G'], mode='lines+markers', name=name, line=dict(color=colour, width=2),
                                 marker=dict(size=7, symbol='diamond'), customdata=np.c_[t.index, t['blend'], t['TOTEX_mean']],
                                 hovertemplate='α %{customdata[0]:.2f}: %{customdata[1]}<br>L %{x:.2f}, G %{y:.2f}, mean '
                                               'TOTEX %{customdata[2]:.2f}<extra></extra>'))
    fig.add_trace(go.Scatter(x=d['L'], y=d['G'], mode='markers+text', text=d.index, name='single design',
                             textposition=['bottom right' if i % 2 else 'top left' for i in d['L'].rank(method='first').astype(int)], textfont=dict(size=10),
                             marker=dict(size=11, color=d['TOTEX_mean'], colorscale='Greys', cmin=d['TOTEX_mean'].min() - 4,
                                         line=dict(color='black', width=1), showscale=True,
                                         colorbar=dict(title='mean TOTEX<br>[CHF/m²/yr]', len=0.5, y=0.3)),
                             customdata=d['TOTEX_mean'],
                             hovertemplate='%{text}<br>L %{x:.2f}, G %{y:.2f}, mean TOTEX %{customdata:.2f}<extra></extra>'))
    fig.update_layout(**LAYOUT, width=900, height=620, legend=dict(x=1.02, y=1),
                      title=f"{st['district']}: possible loss against possible gain (better = up and left)",
                      xaxis=dict(title='L = P97.5 − median, possible loss [CHF/m²/yr]', range=[0, m]),
                      yaxis=dict(title='G = median − P2.5, possible gain [CHF/m²/yr]', range=[0, d['G'].max() * 1.12]))
    return fig
