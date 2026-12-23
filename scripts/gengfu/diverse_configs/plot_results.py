"""
plot_results.py
===============

Figures of the loss / gain analysis (alpha_blend.alpha_LG_sweep), one style for every district, matplotlib, English:

    run_district()        Monte Carlo + alpha_LG_sweep for one results folder (no REHO)
    blend_cloud()         CAPEX-TOTEX cloud of the designs + the blend path for alpha 0 -> 1   (slide 16)
    alpha_profile()       blend weights, TOTEX band, L and G against alpha                     (slide 17)
    district_figure()     one district, both directions side by side (kind 'cloud' or 'profile')
    overview_figure()     all districts, one direction
    response_table()      key numbers per district and direction

    direction 'L': min (1 - alpha) * mean TOTEX + alpha * L     L = P97.5 - median, possible loss
    direction 'G': min (1 - alpha) * mean TOTEX - alpha * G     G = median - P2.5, possible gain
"""

import os

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.cm import ScalarMappable
from matplotlib.colors import Normalize
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

import alpha_blend as ab
import challenge_configurations as cc
from generate_config import CLASS_COLOR, storage_class

STYLE = {'font.family': 'sans-serif', 'font.sans-serif': ['Arial', 'DejaVu Sans'], 'font.size': 11, 'axes.spines.top': False,
         'axes.spines.right': False, 'axes.titlesize': 12, 'figure.facecolor': 'white', 'savefig.facecolor': 'white'}
NAVY, RED, TEAL = '#1f3864', '#c0392b', '#2a9d8f'
TITLE = {'L': 'Smaller loss: min (1−α)·mean + α·L', 'G': 'Larger gain: min (1−α)·mean − α·G'}
CMAP = plt.get_cmap('viridis')


def run_district(district, results_dir, distributions, *, n_runs=1000, seed=42, postprocess_dir=None, alphas=ab.ALPHAS_20):
    """Monte Carlo on the saved summary_df (every design keeps its baseline dispatch) and the two alpha sweeps."""
    df = pd.read_pickle(os.path.join(results_dir, 'summary_df.pickle'))
    ch = cc.challenge_configurations_under_uncertainty(distributions, df, n_runs=n_runs, seed=seed, operation='baseline',
                                                       initial_operation='baseline', postprocess_dir=postprocess_dir)
    lg = ab.alpha_LG_sweep(ch, df, alphas=alphas, district=district)
    return {'district': district, 'configurations': df, 'challenge': ch, 'LG': lg,
            'tech_set': df.xs('baseline', level='context')['tech_set']}


def _steps(t, shown=0.05, most=6):
    """Rows of the sweep where the blend changes clearly (a weight moves by more than `shown`), at most `most` rows."""
    names = [c for c in t.columns if c in t.attrs['designs']]
    keep, last = [], None
    for a, w in t[names].iterrows():
        if last is None or (w - last).abs().max() > shown:
            keep.append(a)
            last = w
    if len(keep) > most:                                     # keep the first, the last and the largest changes
        jump = {b: (t.loc[b, names] - t.loc[a, names]).abs().max() for a, b in zip(keep, keep[1:])}
        big = sorted((b for b in jump if b not in (keep[1], keep[-1])), key=jump.get, reverse=True)[:most - 3]
        keep = sorted({keep[0], keep[1], keep[-1], *big})           # keep[1] = where the blend leaves the start
    return t.loc[keep]


def blend_cloud(ax, res, direction, ylim=None, box=True, n_points=1000):
    """Cloud of every design (one dot per draw), large dot = median; star = blend (mean TOTEX), bar = P2.5-P97.5."""
    pdw, t = res['challenge']['per_draw'], res['LG']['sweep'][direction]
    t.attrs['designs'] = list(res['LG']['designs'].index)
    for d in pdw['cost'].index:
        c = CLASS_COLOR[storage_class(res['tech_set'][d])]
        x, y = pdw['capex'].loc[d].to_numpy()[:n_points], pdw['cost'].loc[d].to_numpy()[:n_points]
        ax.scatter(x, y, s=3, color=c, alpha=0.16, lw=0, rasterized=True, zorder=1)
        ax.scatter(np.median(x), np.median(y), s=42, color=c, edgecolor='white', lw=0.8, zorder=3)
    ax.plot(t['CAPEX'], t['TOTEX_mean'], color='black', lw=1.1, zorder=4)
    _labels(ax, pdw['capex'].median(axis=1), pdw['cost'].median(axis=1))
    for a, r in t.iterrows():
        ax.plot([r['CAPEX']] * 2, [r['TOTEX_lo'], r['TOTEX_hi']], color=CMAP(a), lw=1.6, zorder=4)
        ax.scatter(r['CAPEX'], r['TOTEX_mean'], marker='*', s=170, color=CMAP(a), edgecolor='black', lw=0.6, zorder=5)
    if box:
        txt = '\n'.join(f'α ≥ {a:.2f}: {r.blend}' for a, r in _steps(t).iterrows())
        ax.text(0.015, 0.985, txt, transform=ax.transAxes, va='top', fontsize=8, zorder=7,
                bbox=dict(boxstyle='round,pad=0.35', fc='white', ec='0.75', alpha=0.92))
    ax.set_xlabel('CAPEX [CHF/m²/yr]')
    ax.set_ylabel('TOTEX [CHF/m²/yr]')
    ax.grid(alpha=0.3, lw=0.5)
    ax.set_ylim(ylim)


def _labels(ax, x, y):
    """Design codes in a few rows under the clouds, joined to their median dot by a thin line (no overlap)."""
    span = float(x.max() - x.min())
    last = [-np.inf] * 5                                      # right end of the last label of each row
    for d in x.sort_values().index:
        row = next((i for i, v in enumerate(last) if x[d] - v > 0.085 * span), int(np.argmin(last)))
        last[row] = x[d]
        ax.annotate(d, (x[d], y[d]), xytext=(x[d], 0.015 + 0.036 * row), textcoords=('data', 'axes fraction'), fontsize=8,
                    ha='center', va='bottom', zorder=6, arrowprops=dict(arrowstyle='-', color='0.55', lw=0.5, shrinkB=3))


def alpha_profile(ax, res, direction, ylim=(0, 55), weight_label=True):
    """Pale bars = blend weights (right axis), dark line = mean TOTEX with its P2.5-P97.5 band, dashed = L and G."""
    t, anchor = res['LG']['sweep'][direction], res['LG']['anchor']
    names = [d for d in res['LG']['designs'].index if t[d].max() >= 0.03]
    names = [anchor] + [d for d in names if d != anchor]
    x = t.index.to_numpy()
    bx = ax.twinx()
    bottom = np.zeros(len(x))
    for d in names:
        bx.bar(x, 100 * t[d], bottom=bottom, width=0.034, color=_design_color(d, anchor), alpha=0.32, lw=0)
        bottom += 100 * t[d].to_numpy()
    bx.set_ylim(0, 100)
    bx.spines['right'].set_visible(True)
    bx.spines['right'].set_color('0.6')
    bx.tick_params(colors='0.45')
    bx.set_ylabel('blend weight [%] (bars)' if weight_label else '', color='0.45')
    ax.set_zorder(bx.get_zorder() + 1)
    ax.patch.set_visible(False)
    ax.fill_between(x, t['TOTEX_lo'], t['TOTEX_hi'], color=NAVY, alpha=0.13, lw=0)
    for k in ('TOTEX_lo', 'TOTEX_hi'):
        ax.plot(x, t[k], color=NAVY, lw=1)
    ax.plot(x, t['TOTEX_mean'], color=NAVY, lw=2.4, marker='o', ms=4)
    ax.plot(x, t['TOTEX_median'], color=NAVY, lw=1.2, ls=':')
    ax.plot(x, t['L'], color=RED, lw=1.8, ls='--', marker='s', ms=4)
    ax.plot(x, t['G'], color=TEAL, lw=1.8, ls='--', marker='^', ms=4.5)
    ax.set_xlim(-0.04, 1.04)
    ax.set_ylim(ylim)
    ax.set_xlabel('α (weight of the uncertainty term)')
    ax.set_ylabel('TOTEX, L, G [CHF/m²/yr]')
    return names


def _design_color(d, anchor):
    return '#444444' if d == anchor else ab.LG_COLORS.get(d, _extra_color(d))


_EXTRA = {}


def _extra_color(d):
    """Designs without a fixed colour: next free colour, in order of first use (same colour in every later figure)."""
    pal = ['#1F78B4', '#E31A1C', '#33A02C', '#6A3D9A', '#B15928', '#E7298A', '#17BECF', '#BCBD22', '#FF7F00', '#1B9E77']
    return _EXTRA.setdefault(d, pal[len(_EXTRA) % len(pal)])


def _profile_legend(names, anchor):
    return [Patch(color=NAVY, alpha=0.13, label='P2.5–P97.5 band'),
            Line2D([], [], color=NAVY, lw=2.4, marker='o', ms=4, label='mean TOTEX'),
            Line2D([], [], color=NAVY, lw=1.2, ls=':', label='median TOTEX'),
            Line2D([], [], color=RED, ls='--', marker='s', ms=4, label='L = P97.5 − median (loss)'),
            Line2D([], [], color=TEAL, ls='--', marker='^', ms=4.5, label='G = median − P2.5 (gain)')] + \
           [Patch(color=_design_color(d, anchor), alpha=0.32, lw=0, label=d) for d in names]


def _cloud_legend(results):
    cls = list(dict.fromkeys(storage_class(v) for r in results for v in r['tech_set']))
    lab = {'none': 'PV+HP (no storage)', 'battery': 'PV+HP+battery', 'rsoc': 'PV+HP+rSOC',
           'battery+rsoc': 'PV+HP+battery+rSOC'}
    return [Line2D([], [], marker='o', ls='', color=CLASS_COLOR[c], label=lab.get(c, c)) for c in cls] + \
           [Line2D([], [], marker='*', ls='', ms=12, color='0.3', label='blend: mean TOTEX, bar = P2.5–P97.5')]


def _draw(axes, items, kind, limits):
    """items = [(axis, result, direction, title)]; returns legend handles."""
    used = []
    for ax, r, k, title in items:
        if kind == 'cloud':
            blend_cloud(ax, r, k, ylim=limits)
        else:
            used += alpha_profile(ax, r, k, ylim=limits or (0, 55))
        ax.set_title(title, loc='left', fontweight='bold')
    if kind == 'cloud':
        return _cloud_legend([r for _, r, _, _ in items])
    anchor = items[0][1]['LG']['anchor']
    return _profile_legend(list(dict.fromkeys(used)), anchor)


def _finish(fig, handles, kind, title, ncol, note=''):
    fig.suptitle(title, x=0.01, ha='left', fontsize=14, fontweight='bold', color=NAVY)
    rows = int(np.ceil(len(handles) / ncol))
    h = fig.get_figheight()
    fig.tight_layout(rect=(0, (0.25 + 0.24 * rows) / h, 0.93 if kind == 'cloud' else 1, 1 - 0.1 / h))
    fig.legend(handles=handles, loc='lower left', bbox_to_anchor=(0.03, 0.0), ncol=ncol, frameon=False, fontsize=10)
    if note:
        fig.text(0.99, 0.0, note, ha='right', va='bottom', fontsize=8.5, style='italic', color='0.5')
    if kind == 'cloud':
        cax = fig.add_axes([0.945, 0.3, 0.012, 0.45])
        fig.colorbar(ScalarMappable(Normalize(0, 1), CMAP), cax=cax, label='α (weight of the uncertainty term)')
    return fig


def district_figure(res, kind, ylim=None, note=''):
    """One district: direction L (left) and direction G (right). kind = 'cloud' (slide 16) or 'profile' (slide 17)."""
    with plt.rc_context(STYLE):
        fig, axes = plt.subplots(1, 2, figsize=(14, 5.8), sharey=True)
        h = _draw(axes, [(ax, res, k, TITLE[k]) for ax, k in zip(axes, 'LG')], kind, ylim)
        what = 'designs, Monte-Carlo clouds and blend path' if kind == 'cloud' else 'the blend as α grows'
        return _finish(fig, h, kind, f"{res['district']}: {what}", 5 if kind == 'cloud' else 7, note)


def overview_figure(results, kind, direction, ylim=None, note=''):
    """All districts (2 columns), one direction, same TOTEX axis."""
    with plt.rc_context(STYLE):
        rows = int(np.ceil(len(results) / 2))
        fig, axes = plt.subplots(rows, 2, figsize=(14, 4.9 * rows + 0.6), sharey=True, squeeze=False)
        for ax in axes.flat[len(results):]:
            ax.set_visible(False)
        h = _draw(axes, [(ax, r, direction, d) for ax, (d, r) in zip(axes.flat, results.items())], kind, ylim)
        return _finish(fig, h, kind, TITLE[direction], 5 if kind == 'cloud' else 7, note)


def summary_figure(results, note=''):
    """L-G plane: from G0-01 (dot) to the alpha = 1 blend of direction L and of direction G, one panel per district."""
    with plt.rc_context(STYLE):
        fig, axes = plt.subplots(1, len(results), figsize=(3.6 * len(results), 4.6), sharex=True, sharey=True, squeeze=False)
        for ax, (d, r) in zip(axes.flat, results.items()):
            s, a0 = r['LG']['designs'], r['LG']['anchor']
            ax.axline((0, 0), slope=1, color='0.75', ls=':', lw=1)
            ax.scatter(s['L'], s['G'], s=22, color='0.75', zorder=2)
            for k, c in (('L', RED), ('G', TEAL)):
                t = r['LG']['sweep'][k]
                e = t.iloc[-1]
                ax.plot(t['L'], t['G'], color=c, lw=2, zorder=3)
                ax.scatter(e['L'], e['G'], s=90, marker='D', color=c, edgecolor='white', zorder=4)
                ax.annotate(f"{e['TOTEX_mean'] - s.at[a0, 'TOTEX_mean']:+.1f}", (e['L'], e['G']), xytext=(0, -17 if k == 'L' else 9),
                            textcoords='offset points', ha='center', color=c, fontsize=10)
            ax.scatter(s.at[a0, 'L'], s.at[a0, 'G'], s=80, color='#222222', zorder=5)
            ax.set_title(d, loc='left', fontweight='bold')
            ax.set_xlabel('L, possible loss [CHF/m²/yr]')
            ax.grid(alpha=0.3, lw=0.5)
        axes.flat[0].set_ylabel('G, possible gain [CHF/m²/yr]')
        axes.flat[0].set_xlim(0, 27)
        axes.flat[0].set_ylim(0, 15)
        h = [Line2D([], [], marker='o', ls='', ms=8, color='#222222', label='G0-01 (α = 0)'),
             Line2D([], [], marker='D', color=RED, lw=2, label='direction L, ◆ = α 1'),
             Line2D([], [], marker='D', color=TEAL, lw=2, label='direction G, ◆ = α 1'),
             Line2D([], [], marker='o', ls='', color='0.75', label='single designs'),
             Line2D([], [], color='0.75', ls=':', label='L = G')]
        return _finish(fig, h, 'summary', 'Less loss also means less gain (number = extra mean TOTEX at α = 1)', 5, note)


def response_table(results):
    """Per district and direction: G0-01, the alpha where the blend leaves it, and the blend at alpha = 1."""
    rows = []
    for d, r in results.items():
        a0, s = r['LG']['anchor'], r['LG']['designs']
        for k, t in r['LG']['sweep'].items():
            e = t.iloc[-1]
            left = t.index[t[a0] < 0.995]
            rows.append({'district': d, 'direction': k, 'anchor': a0, 'anchor_mean': s.at[a0, 'TOTEX_mean'],
                         'anchor_L': s.at[a0, 'L'], 'anchor_G': s.at[a0, 'G'],
                         'leaves_anchor_at_alpha': left[0] if len(left) else np.nan, 'blend_at_alpha_1': e['blend'],
                         'mean': e['TOTEX_mean'], 'L': e['L'], 'G': e['G'], 'W': e['W'], 'best_single_at_alpha_1': e['single']})
    return pd.DataFrame(rows).set_index(['district', 'direction'])


def save(fig, folder, name):
    os.makedirs(folder, exist_ok=True)
    f = os.path.join(folder, name + '.png')
    fig.savefig(f, dpi=200, bbox_inches='tight')
    return f
