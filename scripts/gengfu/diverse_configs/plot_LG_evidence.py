"""
plot_LG_evidence.py
===================

Figures that back the two conclusions of the loss / gain (L, G) analysis (2026-12-20). No REHO, no new search: every
number is read from the reference run of reproduce_LG_checks.py (results/LG_reproducibility/LG_checks_reference.pickle,
fixed seeds) and from the saved operation-grid pickle of LowRise. Existing files are only read.

    L = P97.5 - median (possible loss, smaller is better), G = median - P2.5 (possible gain, larger is better)
    TOTEX in CHF/m2/yr per m2 ERA; the anchor is G0-01 (TOTEX optimum at baseline prices)

Conclusion 1: no single design and no blend has clearly smaller L AND larger G than G0-01 (all 4 districts).
    fig_1a_LG_plane()        dL-dG plane relative to G0-01 on 10000 fresh draws: designs, unlimited blend front,
                             best "both better" blend with 95 % bootstrap interval
    fig_1b_tails()           P2.5 / median / P97.5 of G0-01 and of the three "both better" blends
    fig_1c_comonotone()      why: the least correlated designs have a narrow band; mixing them in moves L and G
                             together (two-design mixing paths)
Conclusion 2: re-dispatch at the sampled tariffs (LowRise, fixed capacities) hardly changes L and G.
    fig_2a_redispatch()      L and G with baseline dispatch vs re-dispatch, per design, with the solver-noise band
    fig_2b_import()          why: grid import of the dispatch chosen per draw vs RT, coloured by FI / RT
    numbers()                every number quoted in the captions, as tables
"""

import os

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.colors import Normalize
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

import alpha_blend_redispatch as abr
import alpha_blend_unlimited as abu
import operation_grid as og

HERE = os.path.dirname(os.path.abspath(__file__))
REFERENCE = os.path.join(HERE, abr.RESULTS_ROOT, 'LG_reproducibility', 'LG_checks_reference.pickle')
FIG_DIR = (os.path.join(HERE, '..', 'talk_2026-12', 'figures_LG_evidence') if abr.RESULTS_ROOT == 'results'
           else os.path.join(HERE, abr.RESULTS_ROOT, 'figures', 'LG_evidence'))
POOLS = [('Urban', 'QUICK'), ('HighRise', 'QUICK'), ('LowRise', 'QUICK'), ('Countryside', 'QUICK'), ('LowRise', 'FULL')]
ANCHOR = 'G0-01'
HOLDOUT = 'draws_fresh'                         # 10000 draws, seed 777, not used by any search
BLENDS = {'balanced': 'best "both better" blend', 'min_L': 'min-L blend', 'max_G': 'max-G blend'}
NOISE = (0.1, 0.3)                              # solver noise of the REHO runs (max_iter 2) [CHF/m2/yr]
FI_RT_SWITCH = 0.5                              # rSOC regime switch of the re-dispatch

STYLE = {'font.family': 'sans-serif', 'font.sans-serif': ['Arial', 'DejaVu Sans'], 'font.size': 10, 'axes.spines.top': False,
         'axes.spines.right': False, 'axes.titlesize': 11, 'figure.facecolor': 'white', 'savefig.facecolor': 'white',
         'axes.grid': True, 'grid.alpha': 0.25, 'legend.frameon': False}
NAVY, RED, TEAL, GREY, ORANGE = '#1f3864', '#c0392b', '#2a9d8f', '#8c8c8c', '#e69f00'
BLEND_COLOR = {'balanced': RED, 'min_L': TEAL, 'max_G': ORANGE}
UNIT = 'CHF/m²/yr'


def styled(fun):
    """Run a figure function inside this module's style, without changing the global matplotlib settings."""
    def wrap(*a, **k):
        with plt.rc_context(STYLE):
            return fun(*a, **k)
    wrap.__name__, wrap.__doc__ = fun.__name__, fun.__doc__
    return wrap


def load(reference=REFERENCE):
    return pd.read_pickle(reference)


def _name(key):
    return f'{key[0]} ({key[1]})'


# ---------------------------------------------------------------------------------------------------------------------
# conclusion 1
# ---------------------------------------------------------------------------------------------------------------------
def front_on_holdout(P):
    """KPIs on the holdout draws of the unlimited L-G front (weights fitted on 1000 draws), minus the anchor."""
    X = P['draws'][HOLDOUT]['cost']
    names = list(X.index)
    W = P['saved']['front'][names].to_numpy(float)
    K = abu.kpis(np.vstack([np.eye(len(names))[names.index(ANCHOR)], W / W.sum(axis=1, keepdims=True)]), X.to_numpy())
    t = pd.DataFrame(K[1:] - K[0], columns=abu.COLS)
    return t.sort_values('L')


@styled
def fig_1a_LG_plane(R, pools=POOLS):
    fig, axes = plt.subplots(2, 3, figsize=(15, 9.2))
    axes = axes.ravel()
    for ax, key in zip(axes, pools):
        P = R['pools'][key]
        s = P['single_designs'].loc[HOLDOUT]
        f = front_on_holdout(P)
        t = P['fresh']['quadrant_10000']
        a = t.loc['anchor']
        span = max(s['L'].abs().max(), s['G'].abs().max(), 0.5) * 1.12
        ax.add_patch(plt.Rectangle((-span, 0), span, span, color=TEAL, alpha=0.10, lw=0, zorder=0))
        ax.text(-0.97 * span, 0.95 * span, 'both better\n(smaller L, larger G)', color=TEAL, va='top', fontsize=9)
        ax.axhline(0, color='k', lw=0.6)
        ax.axvline(0, color='k', lw=0.6)
        ax.plot(f['L'], f['G'], '-', color=NAVY, lw=1.6, zorder=2)
        o = s.drop(ANCHOR)
        ax.scatter(o['L'], o['G'], s=34, color=GREY, edgecolor='k', lw=0.4, zorder=3)
        for d, r in o.iterrows():
            ax.annotate(d, (r['L'], r['G']), xytext=(4, 3), textcoords='offset points', fontsize=7.5, color='#444')
        ax.scatter([0], [0], marker='*', s=200, color='k', zorder=5)
        ax.annotate(ANCHOR, (0, 0), xytext=(6, -12), textcoords='offset points', fontsize=9, weight='bold')
        b = t.loc['balanced']
        ax.errorbar(b['dL'], b['dG'], xerr=1.96 * b['sd_dL'], yerr=1.96 * b['sd_dG'], fmt='o', ms=6, color=RED,
                    capsize=2.5, lw=1.2, zorder=6)
        ax.text(0.98, 0.03, f"best both-better blend: ΔL = {b['dL']:+.2f} ({100 * b['dL'] / a['L']:+.1f} %), "
                            f"ΔG = {b['dG']:+.2f} ({100 * b['dG'] / a['G']:+.1f} %)\n"
                            f"bootstrap share both better: {100 * b['share_both_better']:.0f} %;  "
                            f"mean TOTEX {b['dTOTEX_mean']:+.2f}",
                transform=ax.transAxes, ha='right', va='bottom', fontsize=8.2, color=RED,
                bbox=dict(fc='white', ec='none', alpha=0.85))
        ax.set(xlim=(-span, span), ylim=(-span, span), title=_name(key),
               xlabel=f'ΔL vs {ANCHOR} [{UNIT}]  (← better)', ylabel=f'ΔG vs {ANCHOR} [{UNIT}]  (↑ better)')
        ax.set_aspect('equal')
    ax = axes[-1]
    ax.axis('off')
    ax.legend(handles=[Line2D([], [], marker='*', ls='', color='k', ms=13, label=f'{ANCHOR} (TOTEX optimum)'),
                       Line2D([], [], marker='o', ls='', mfc=GREY, mec='k', ms=7, label='single design'),
                       Line2D([], [], color=NAVY, lw=1.6, label='unlimited blend front (max G for each L cap)'),
                       Line2D([], [], marker='o', color=RED, ms=6, label='best both-better blend ± 95 % bootstrap'),
                       Patch(color=TEAL, alpha=0.15, label='both-better quadrant')],
              loc='upper left', fontsize=10)
    ax.text(0, 0.42, 'All on 10000 fresh draws (seed 777) that no search used.\n'
                     'Blends fitted on 1000 / 10000 other draws.\n'
                     'L = P97.5 − median, G = median − P2.5 of TOTEX.\n'
                     'The front hugs the single designs: a blend gives\n'
                     'no (L, G) that the designs do not already span.',
            transform=ax.transAxes, va='top', fontsize=9.5)
    fig.suptitle('Conclusion 1: no design or blend is clearly better than G0-01 in both L and G', fontsize=13, y=0.995)
    fig.tight_layout()
    return fig


@styled
def fig_1b_tails(R, pools=POOLS):
    fig, axes = plt.subplots(len(pools), 1, figsize=(10, 2.0 * len(pools) + 0.8))
    rows = ['anchor'] + list(BLENDS)
    for ax, key in zip(axes, pools):
        t = R['pools'][key]['fresh']['quadrant_10000']
        for i, r in enumerate(rows[::-1]):
            x = t.loc[r]
            c = 'k' if r == 'anchor' else BLEND_COLOR[r]
            ax.plot([x['TOTEX_lo'], x['TOTEX_hi']], [i, i], color=c, lw=2.2, solid_capstyle='butt')
            ax.plot([x['TOTEX_lo'], x['TOTEX_hi']], [i, i], '|', color=c, ms=11, mew=2)
            ax.plot(x['TOTEX_median'], i, 'o', color=c, ms=6)
            if r != 'anchor':
                ax.text(1.01, i, f"P2.5 {x['dTOTEX_lo']:+.2f}   P97.5 {x['dTOTEX_hi']:+.2f}", transform=ax.get_yaxis_transform(),
                        va='center', fontsize=8.5, color=c)
            else:
                ax.text(1.01, i, 'Δ vs G0-01:', transform=ax.get_yaxis_transform(), va='center', fontsize=8.5)
        a = t.loc['anchor']
        ax.axvline(a['TOTEX_lo'], color='k', lw=0.6, ls=':')
        ax.axvline(a['TOTEX_hi'], color='k', lw=0.6, ls=':')
        ax.set_yticks(range(len(rows)), [ANCHOR if r == 'anchor' else BLENDS[r] for r in rows[::-1]], fontsize=8.5)
        ax.set_title(_name(key), loc='left', fontsize=10)
        ax.grid(axis='y', visible=False)
    axes[-1].set_xlabel(f'TOTEX [{UNIT}]: bar = P2.5 – P97.5, dot = median (10000 fresh draws)')
    fig.suptitle('The both-better blends are more expensive in the good AND the bad tail', fontsize=12, x=0.02, ha='left')
    fig.tight_layout(rect=(0, 0, 0.84, 1))
    return fig


def rank_corr(X):
    """Spearman correlation of every design's per-draw TOTEX with the anchor (rows of X = designs)."""
    r = X.rank(axis=1)
    return r.T.corr().loc[ANCHOR].drop(ANCHOR)


def mixing_paths(P, w=np.linspace(0, 1, 41)):
    """dL, dG [% of G0-01] of every two-design mix (1 - w) * G0-01 + w * design on the holdout draws."""
    X = P['draws'][HOLDOUT]['cost']
    names = list(X.index)
    e0 = np.eye(len(names))[names.index(ANCHOR)]
    k0 = abu.kpis(e0, X.to_numpy())[0]
    L, G = abu.COLS.index('L'), abu.COLS.index('G')
    out = {}
    for d in names:
        if d != ANCHOR:
            K = abu.kpis(np.outer(1 - w, e0) + np.outer(w, np.eye(len(names))[names.index(d)]), X.to_numpy())
            out[d] = pd.DataFrame({'w': w, 'dL_%': 100 * (K[:, L] / k0[L] - 1), 'dG_%': 100 * (K[:, G] / k0[G] - 1)})
    return out


POOL_COLOR = dict(zip(POOLS, ['#0072B2', '#009E73', '#D55E00', '#CC79A7', '#E69F00']))


@styled
def fig_1c_comonotone(R, pools=POOLS):
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(14, 5.8), gridspec_kw={'width_ratios': [1, 1.1]})
    for j, key in enumerate(pools):
        P = R['pools'][key]
        c = rank_corr(P['draws'][HOLDOUT]['cost'])
        s = P['single_designs'].loc[HOLDOUT].loc[c.index]
        y = np.full(len(c), j) + np.linspace(-0.25, 0.25, len(c))
        narrow = (s['L'] < 0) & (s['G'] < 0)
        a1.scatter(c[narrow], y[narrow.to_numpy()], s=34, color=TEAL, edgecolor='k', lw=0.3, zorder=3)
        a1.scatter(c[~narrow], y[~narrow.to_numpy()], s=34, color=ORANGE, edgecolor='k', lw=0.3, zorder=3)
        for d in c.nsmallest(2).index:
            a1.annotate(d, (c[d], y[list(c.index).index(d)]), xytext=(5, 0), textcoords='offset points', va='center',
                        fontsize=7.5)
    a1.set_yticks(range(len(pools)), [_name(k) for k in pools])
    a1.invert_yaxis()
    a1.set_xlim(0.3, 1.02)
    a1.grid(axis='y', visible=False)
    a1.set(xlabel=f'Spearman rank correlation of per-draw TOTEX with {ANCHOR} (10000 fresh draws)',
           title='Least correlated designs = narrow-band designs')
    a1.legend(handles=[Line2D([], [], marker='o', ls='', mfc=TEAL, mec='k', label='smaller L and smaller G than G0-01'),
                       Line2D([], [], marker='o', ls='', mfc=ORANGE, mec='k', label='other designs')],
              loc='lower left', fontsize=8.5)
    lim = 0
    for key in pools:
        for d, t in mixing_paths(R['pools'][key]).items():
            t = t[t['w'] <= 0.5]
            a2.plot(t['dL_%'], t['dG_%'], '-', color=POOL_COLOR[key], lw=1, alpha=0.8)
            lim = max(lim, t['dL_%'].abs().max(), t['dG_%'].abs().max())
    lim = min(lim, 60) * 1.05
    a2.add_patch(plt.Rectangle((-lim, 0), lim, lim, color=TEAL, alpha=0.10, lw=0, zorder=0))
    a2.text(-0.97 * lim, 0.95 * lim, 'both better', color=TEAL, va='top', fontsize=9)
    a2.axhline(0, color='k', lw=0.6)
    a2.axvline(0, color='k', lw=0.6)
    a2.plot(0, 0, 'k*', ms=13, zorder=5)
    a2.set(xlim=(-lim, lim), ylim=(-lim, lim), xlabel=f'ΔL [% of L of {ANCHOR}]', ylabel=f'ΔG [% of G of {ANCHOR}]',
           title=f'Mixing {ANCHOR} with one other design (share 0 → 50 %)')
    a2.set_aspect('equal')
    a2.legend(handles=[Line2D([], [], color=POOL_COLOR[k], label=_name(k)) for k in pools], fontsize=8.5, loc='lower right')
    fig.suptitle('Why blends do not help: mixing in a less correlated design narrows the whole band, '
                 'so loss AND gain shrink together', fontsize=12, x=0.02, ha='left')
    fig.tight_layout()
    return fig


# ---------------------------------------------------------------------------------------------------------------------
# conclusion 2
# ---------------------------------------------------------------------------------------------------------------------
def redispatch_table(R, fit='fit1000'):
    """L and G of every design with baseline dispatch and with re-dispatch (envelope), LowRise, 1000 draws (seed 42)."""
    out = {}
    for c in abr.CASES:
        b, e = (R['redispatch'][c, k, fit]['designs'] for k in ('baseline', 'envelope'))
        out[c] = pd.DataFrame({'L_baseline': b['L'], 'L_redispatch': e['L'], 'G_baseline': b['G'], 'G_redispatch': e['G'],
                               'mean_baseline': b['TOTEX_mean'], 'mean_redispatch': e['TOTEX_mean']})
        out[c]['dL'] = out[c]['L_redispatch'] - out[c]['L_baseline']
        out[c]['dG'] = out[c]['G_redispatch'] - out[c]['G_baseline']
    return pd.concat(out, names=['case', 'design'])


@styled
def fig_2a_redispatch(R):
    T = redispatch_table(R)
    n = {c: len(T.loc[c]) for c in abr.CASES}
    fig, axes = plt.subplots(2, 2, figsize=(12, 10.5), gridspec_kw={'height_ratios': [n['storage'], n['PVHP']]})
    for row, c in zip(axes, abr.CASES):
        t = T.loc[c].sort_values('L_baseline')
        y = np.arange(len(t))
        for ax, k in zip(row, 'LG'):
            b, e = t[f'{k}_baseline'].to_numpy(), t[f'{k}_redispatch'].to_numpy()
            ax.barh(y, 2 * NOISE[1], left=b - NOISE[1], height=0.7, color='#dddddd', lw=0, zorder=0)
            ax.barh(y, 2 * NOISE[0], left=b - NOISE[0], height=0.7, color='#bbbbbb', lw=0, zorder=0)
            ax.hlines(y, b, e, color=NAVY, lw=1.5, zorder=2)
            ax.plot(b, y, 'o', mfc='white', mec=NAVY, ms=6, zorder=3)
            ax.plot(e, y, 'o', color=RED, ms=4.5, zorder=4)
            for yi, (bi, ei) in enumerate(zip(b, e)):
                ax.text(1.01, yi, f'{ei - bi:+.2f}', transform=ax.get_yaxis_transform(), va='center', fontsize=8,
                        color=RED if abs(ei - bi) > NOISE[1] else '#555')
            ax.set_yticks(y, list(t.index), fontsize=8.5)
            ax.get_yticklabels()[list(t.index).index(ANCHOR)].set_fontweight('bold')
            ax.grid(axis='y', visible=False)
            ax.set_xlabel(f'{k} = {"P97.5 − median" if k == "L" else "median − P2.5"} [{UNIT}]')
            ax.set_title(f'{abr_title(c)}: {k}', loc='left', fontsize=10)
    axes[0, 0].legend(handles=[Line2D([], [], marker='o', ls='', mfc='white', mec=NAVY, label='baseline dispatch'),
                               Line2D([], [], marker='o', ls='', color=RED, label='re-dispatch at the drawn tariffs'),
                               Patch(color='#bbbbbb', label=f'± {NOISE[0]} solver noise'),
                               Patch(color='#dddddd', label=f'± {NOISE[1]} solver noise')],
                      loc='lower right', fontsize=8.5, frameon=True, framealpha=0.9)
    fig.suptitle('Conclusion 2: re-dispatch hardly moves L and G (LowRise, capacities fixed, 1000 draws)\n'
                 'numbers right of each panel = change by re-dispatch; red if outside ± 0.3',
                 fontsize=12, x=0.02, ha='left')
    fig.tight_layout(rect=(0, 0, 0.97, 1))
    return fig


def abr_title(case):
    return {'storage': 'Storage list (14 designs)', 'PVHP': 'PV / HP list (16 designs)'}[case]


def chosen_dispatch(M, draws, design):
    """Per draw: name of the cheapest stored dispatch (envelope of alpha_blend_redispatch.totex_cases), its grid import
    [kWh/m2/yr] and the OPEX saving against the baseline dispatch [CHF/m2/yr]."""
    rt, fi = draws['electricity_retail'].to_numpy(), draws['electricity_feed_in'].to_numpy()
    r, levels = M['records'].loc[design], M['settings']['levels']
    g = r.loc['grid']
    refined = og.node_points(levels, refine=True)
    nodes = refined if refined.index.isin(g.index).all() else og.node_points(levels)
    D = pd.concat([r.loc['context'], g.loc[nodes.index]])
    ob = og.opex_at(r.loc[('context', 'baseline')], rt, fi)
    dO = np.array([og.opex_at(x, rt, fi) - ob for _, x in D.iterrows()]) / M['settings']['era']
    k = dO.argmin(axis=0)
    return pd.DataFrame({'RT': rt, 'FI': fi, 'FI_RT': fi / rt, 'dispatch': D.index[k], 'import': D['import'].to_numpy()[k],
                         'rsoc_discharge': D['rsoc_discharge'].to_numpy()[k], 'saving': -dO.min(axis=0),
                         'import_baseline': r.loc[('context', 'baseline'), 'import']})


@styled
def fig_2b_import(R, case='storage', designs=(ANCHOR, 'G7-03'), M=None):
    M = M if M is not None else abr.load_grid(case)
    draws = R['diagnostics'][case]['draws']['redispatch_fit1000']
    norm = Normalize(0, 0.7)
    fig, axes = plt.subplots(1, len(designs) + 1, figsize=(16, 5.4), layout='constrained')
    for ax, d in zip(axes, designs):
        c = chosen_dispatch(M, draws, d)
        sc = ax.scatter(c['RT'], c['import'], c=c['FI_RT'], cmap='viridis', norm=norm, s=12, alpha=0.8, lw=0)
        ax.axhline(c['import_baseline'].iloc[0], color='k', ls='--', lw=0.9)
        ax.text(0.99, c['import_baseline'].iloc[0], 'baseline dispatch', transform=ax.get_yaxis_transform(), ha='right',
                va='bottom', fontsize=8)
        hi = c['FI_RT'] > FI_RT_SWITCH
        jump = (c['import'] - c['import_baseline']).abs() > 5
        ax.text(0.97, 0.82, f'draws with FI/RT > {FI_RT_SWITCH}: {100 * hi.mean():.1f} %\n'
                            f'draws where import moves > 5 kWh/m²: {100 * jump.mean():.1f} %\n'
                            f'import at RT ≥ 0.2: {c.loc[c.RT >= 0.2, "import"].min():.1f} – '
                            f'{c.loc[c.RT >= 0.2, "import"].max():.1f} kWh/m²',
                transform=ax.transAxes, va='top', ha='right', fontsize=8.5, bbox=dict(fc='white', ec='none', alpha=0.85))
        ax.set(xlabel='Retail tariff RT in the draw [CHF/kWh]', ylabel='Grid import of the chosen dispatch [kWh/m²/yr]',
               title=f'{d}: import per draw' + (' (rSOC idle in the high-import draws)' if c['rsoc_discharge'].max() > 0 else ''), ylim=(0, None))
    ax = axes[-1]
    for d, m in zip(designs, ('o', 's')):
        c = chosen_dispatch(M, draws, d)
        ax.scatter(c['FI_RT'], c['saving'], s=10, marker=m, alpha=0.6, lw=0, label=d,
                   color=NAVY if d == ANCHOR else ORANGE)
    ax.axvline(FI_RT_SWITCH, color='k', ls=':', lw=0.8)
    ax.axhspan(0, NOISE[1], color='#dddddd', zorder=0, lw=0)
    ax.text(0.02, NOISE[1], f'< {NOISE[1]} = solver noise', transform=ax.get_yaxis_transform(), va='bottom', fontsize=8)
    ax.set(xlabel='FI / RT in the draw [-]', ylabel=f'TOTEX saving by re-dispatch [{UNIT}]',
           title='Saving per draw: only where FI/RT is high')
    ax.legend(markerscale=2, fontsize=9)
    fig.colorbar(sc, ax=axes[len(designs) - 1], label='FI / RT [-]', pad=0.01)
    fig.suptitle(f'Why: with fixed capacities the import is almost fixed; LowRise, {case} list, 1000 draws',
                 fontsize=12, x=0.02, ha='left')
    return fig


# ---------------------------------------------------------------------------------------------------------------------
# numbers and saving
# ---------------------------------------------------------------------------------------------------------------------
def numbers(R, M=None):
    """Tables behind the captions."""
    q = {}
    for key in POOLS:
        P = R['pools'][key]
        t = P['fresh']['quadrant_10000']
        a, b = t.loc['anchor'], t.loc['balanced']
        s = P['single_designs'].loc[HOLDOUT].drop(ANCHOR)
        q[_name(key)] = {'L_G0-01': a['L'], 'G_G0-01': a['G'], 'dL': b['dL'], 'dG': b['dG'],
                         'dL_%': 100 * b['dL'] / a['L'], 'dG_%': 100 * b['dG'] / a['G'],
                         'dL_ci95': 1.96 * b['sd_dL'], 'dG_ci95': 1.96 * b['sd_dG'],
                         'share_both_better_%': 100 * b['share_both_better'], 'dP2.5': b['dTOTEX_lo'], 'dP97.5': b['dTOTEX_hi'],
                         'dmean': b['dTOTEX_mean'], 'singles_in_quadrant': int(((s['L'] < 0) & (s['G'] > 0)).sum()),
                         'min_rank_corr': rank_corr(P['draws'][HOLDOUT]['cost']).min()}
    M = M if M is not None else abr.load_grid('storage')
    draws = R['diagnostics']['storage']['draws']['redispatch_fit1000']
    imp = {}
    for d in (ANCHOR, 'G7-03'):
        c = chosen_dispatch(M, draws, d)
        imp[d] = {'share_FI_RT>0.5_%': 100 * (c['FI_RT'] > FI_RT_SWITCH).mean(),
                  'share_import_moves_%': 100 * ((c['import'] - c['import_baseline']).abs() > 5).mean(),
                  'import_baseline': c['import_baseline'].iloc[0], 'import_RT>=0.2_min': c.loc[c.RT >= 0.2, 'import'].min(),
                  'import_RT>=0.2_max': c.loc[c.RT >= 0.2, 'import'].max(), 'mean_saving': c['saving'].mean(),
                  'max_diff_envelope_vs_saved': float(np.abs(
                      R['diagnostics']['storage']['totex']['redispatch_fit1000']['baseline'].loc[d].to_numpy() - c['saving'].to_numpy()
                      - R['diagnostics']['storage']['totex']['redispatch_fit1000']['envelope'].loc[d].to_numpy()).max())}
    return {'conclusion_1': pd.DataFrame(q).T, 'conclusion_2_LG': redispatch_table(R), 'conclusion_2_import': pd.DataFrame(imp).T}


def save(fig, name, folder=FIG_DIR, overwrite=False):
    """PNG (200 dpi) to the evidence folder. An existing file is kept unless overwrite=True."""
    os.makedirs(folder, exist_ok=True)
    f = os.path.abspath(os.path.join(folder, name + '.png'))
    if os.path.exists(f) and not overwrite:
        print('exists, not overwritten:', f)
        return f
    fig.savefig(f, dpi=200, bbox_inches='tight')
    return f


FIGURES = {'fig1a_LG_plane_vs_G0-01': fig_1a_LG_plane, 'fig1b_tails_G0-01_vs_blends': fig_1b_tails,
           'fig1c_comonotone_designs': fig_1c_comonotone, 'fig2a_redispatch_LG_dumbbell': fig_2a_redispatch,
           'fig2b_import_vs_tariff_LowRise': fig_2b_import}


def make_all(R=None, folder=FIG_DIR, overwrite=False, show=False):
    R = R if R is not None else load()
    out = {}
    for name, fun in FIGURES.items():
        fig = fun(R)
        out[name] = save(fig, name, folder, overwrite)
        plt.show() if show else plt.close(fig)
    return out
