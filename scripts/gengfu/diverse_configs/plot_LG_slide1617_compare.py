"""
plot_LG_slide1617_compare.py
============================

The two conclusions of the loss / gain (L, G) analysis in the format of slides 16 and 17 (plot_results.py): the original
panels are drawn by plot_results, the comparison is overlaid. No REHO, no new blend search: sweeps, draws and TOTEX tables
come from LG_checks_reference.pickle (fixed seeds). Only the CAPEX per draw of the two LowRise lists is sampled again
(same seed); load_redispatch() stops if the TOTEX of that sampling differs from the saved one.

    L = P97.5 - median (possible loss), G = median - P2.5 (possible gain), TOTEX in CHF/m2/yr per m2 ERA

    conclusion1(R, kind, direction)   4 districts: blends of at most 3 designs (solid) vs unlimited blends (dashed)
    conclusion2(R, kind)              LowRise, storage and PV/HP list: baseline dispatch (solid) vs re-dispatch (dashed)
    checks(R)                         alphas with smaller L AND larger G than G0-01, and the largest distance of the two sweeps
    make_all()                        all six figures -> talk_2026-12/figures_LG_slide1617_compare (never overwritten)

    kind 'cloud' = slide 16, 'profile' = slide 17
"""

import contextlib
import io
import os
import sys

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

import reproduce_LG_checks as rc                    # first: adds scripts/ to the path
import alpha_blend_redispatch as abr
import alpha_blend_unlimited as abu
import plot_LG_evidence as ev
import plot_results as pr

FIG_DIR = (os.path.join(rc.HERE, '..', 'talk_2026-12', 'figures_LG_slide1617_compare') if abr.RESULTS_ROOT == 'results'
           else os.path.join(rc.HERE, abr.RESULTS_ROOT, 'figures', 'LG_slide1617_compare'))
YLIM = {'cloud': (0, 72), 'profile': (0, 55)}       # as in the slides
SLIDE = {'cloud': 'slide16', 'profile': 'slide17'}
ANCHOR = 'G0-01'
ORANGE, REF_GREY = '#e67e22', '0.15'
KPI = ['TOTEX_mean', 'TOTEX_median', 'TOTEX_lo', 'TOTEX_hi', 'L', 'G']
LISTS = {'storage': 'LowRise, storage list', 'PVHP': 'LowRise, PV / HP list'}
TOL = 1e-9
_CACHE = {}


# ---------------------------------------------------------------------------------------------------------------------
# data
# ---------------------------------------------------------------------------------------------------------------------
def _tech_set(folder):
    return pd.read_pickle(rc.path(folder + '/summary_df.pickle')).xs('baseline', level='context')['tech_set']


def _with_capex(sweep, capex):
    """Sweep tables plus CAPEX = median over the draws of the blended CAPEX (as in alpha_blend.alpha_LG_sweep)."""
    out = {}
    for k, t in sweep.items():
        w = t[list(capex.index)].to_numpy(float)
        out[k] = t.copy().assign(CAPEX=np.median(w @ capex.to_numpy(), axis=1))
        out[k][KPI] = out[k][KPI].astype(float)
    return out


def _panel(name, tech_set, cost, capex, designs, base, other):
    """'base' has the layout plot_results expects; 'other' = the overlaid sweeps."""
    names = list(cost.index)
    return {'base': {'district': name, 'tech_set': tech_set, 'challenge': {'per_draw': {'cost': cost, 'capex': capex.loc[names]}},
                     'LG': {'anchor': ANCHOR, 'designs': designs, 'sweep': _with_capex(base, capex.loc[names])}},
            'other': _with_capex(other, capex.loc[names])}


def load_blends(R, key):
    """One pool: at most 3 designs (base) and unlimited (other), and the best "both better" blend on the fresh draws."""
    P = R['pools'][key]
    d, f = P['draws']['draws_fit'], P['draws']['draws_fresh']
    p = _panel(key[0], _tech_set(rc.POOLS[key]), d['cost'], d['capex'], P['saved']['designs'], P['max3']['sweep'], P['saved']['sweep'])
    names = list(f['cost'].index)
    w = P['saved']['quadrant_10000'].loc['balanced', names].to_numpy(float)
    p['best'] = P['fresh']['quadrant_10000'].loc['balanced'].to_dict()
    p['best']['CAPEX'] = float(np.median(w / w.sum() @ f['capex'].loc[names].to_numpy()))
    return p


def _sample_capex(case, n_runs, seed):
    """(TOTEX, CAPEX) [design x draw], same steps as alpha_blend_redispatch.baseline_totex, which returns TOTEX only."""
    import challenge_operation_blend as cob
    import energy_storage_distributions as esd
    import generate_config as gc
    import operation_grid as og
    import uncertainty_bpvhp as ub
    import uncertainty_postprocess as up
    folder = rc.path(abr.CASES[case])
    with contextlib.redirect_stdout(io.StringIO()):
        dists = esd.build_distribution_dict(esd.load_parameters(rc.XLSX, abr.ALIASES), percentiles=(0.025, 0.975))
        cfg = ub.add_pv_hp_columns(pd.read_pickle(os.path.join(folder, 'summary_df.pickle')), folder)
        reg = cob._registry_for(ub.mc_registry(up.DEFAULT_TECH_REGISTRY, gc.BATTERY_DAILY_REGISTRY_ENTRY), dists, cfg)
        cfg = cob._complete_designs(cfg, 'baseline')[0].xs('baseline', level='context', drop_level=False)
        draws = up.sample_uncertainty_draws(dists, N_runs=n_runs, random_seed=seed, corr_factor=cob.DEFAULT_CORR_FACTOR,
                                            sweep_params=og.load_blend(folder, case)['settings']['uncertain_params'])
        mc = up.normalize_uncertainty_results(up.compute_uncertain_economics(cfg.reset_index(), draws, tech_registry=reg),
                                              tech_registry=reg, normalize_by_ERA=True)
    names = list(cfg.index.get_level_values('design'))
    return tuple(pd.DataFrame(mc[f'{c}_perturbed'].to_numpy().reshape(len(names), n_runs), index=names) for c in ('TOTEX', 'CAPEX'))


def load_redispatch(R, case):
    """One LowRise list: baseline dispatch (base) and re-dispatch at the drawn tariffs (other), unlimited blends."""
    X = R['diagnostics'][case]['totex']['redispatch_fit1000']
    if case not in _CACHE:
        seed, n = rc.SEEDS['redispatch_fit1000']
        _CACHE[case] = _sample_capex(case, n, seed)
    totex, capex = _CACHE[case]
    gap = float(np.abs(totex.loc[X['baseline'].index].to_numpy() - X['baseline'].to_numpy()).max())
    if gap > TOL:
        raise ValueError(f'{case}: sampled TOTEX differs from the reference run by {gap}')
    b, e = (R['redispatch'][case, k, 'fit1000'] for k in ('baseline', 'envelope'))
    p = _panel(LISTS[case], _tech_set(abr.CASES[case]), X['baseline'], capex, b['designs'], b['sweep'], e['sweep'])
    return {**p, 'other_cost': X['envelope'], 'other_designs': e['designs']}


def checks(R):
    """Per pool / list and direction: number of alphas with L < L(G0-01) and G > G(G0-01), on the draws of the search and on
    10000 fresh draws, and the largest |difference| between the two overlaid sweeps."""
    rows = []

    def add(name, k, sweeps, designs, fresh):
        row = {'panel': name, 'direction': k}
        for label, t in sweeps.items():
            a, X = designs[label].loc[ANCHOR], fresh[label]
            names = list(X.index)
            w = t[names].to_numpy(float)
            K = abu.kpis(np.vstack([np.eye(len(names))[names.index(ANCHOR)], w / w.sum(axis=1, keepdims=True)]), X.to_numpy())
            L, G = K[:, abu.L_], K[:, abu.G_]
            row[f'n_both_better {label}'] = int(((t['L'] < a['L'] - TOL) & (t['G'] > a['G'] + TOL)).sum())
            row[f'n_both_better {label}, fresh'] = int(((L[1:] < L[0] - TOL) & (G[1:] > G[0] + TOL)).sum())
        a, b = (t[KPI].astype(float) for t in sweeps.values())
        rows.append({**row, **{f'max|d {c}|': v for c, v in (a - b).abs().max().items()}})

    for key in rc.KEYS:
        P = R['pools'][key]
        f = P['draws']['draws_fresh']['cost']
        for k in 'LG':
            add(' '.join(key), k, {'first': P['max3']['sweep'][k], 'second': P['saved']['sweep'][k]},
                dict.fromkeys(('first', 'second'), P['saved']['designs']), dict.fromkeys(('first', 'second'), f))
    for c in abr.CASES:
        b, e = (R['redispatch'][c, k, 'fit1000'] for k in ('baseline', 'envelope'))
        X = R['diagnostics'][c]['totex']['redispatch_holdout']
        for k in 'LG':
            add(LISTS[c], k, {'first': b['sweep'][k], 'second': e['sweep'][k]}, {'first': b['designs'], 'second': e['designs']},
                {'first': X['baseline'], 'second': X['envelope']})
    return pd.DataFrame(rows).set_index(['panel', 'direction'])


def _prime_colours(R):
    """Designs without a fixed colour get one in order of first use: use the order of the original slides first."""
    for keys in ([k for k in rc.KEYS if k[1] == 'QUICK'], [k for k in rc.KEYS if k[1] == 'FULL']):
        for k in 'LG':
            for key in keys:
                t = R['pools'][key]['max3']['sweep'][k]
                for d in R['pools'][key]['max3']['designs'].index:
                    if t[d].max() >= 0.03:
                        pr._design_color(d, ANCHOR)


# ---------------------------------------------------------------------------------------------------------------------
# panels = original panel of plot_results + overlay
# ---------------------------------------------------------------------------------------------------------------------
def _anchor_lines(ax, a, keys):
    for c, col in keys.items():
        ax.axhline(a[c], color=col, lw=0.9, ls=(0, (1, 2)), zorder=2.5)


def cloud_panel(ax, p, k, labels):
    pr.blend_cloud(ax, p['base'], k, ylim=YLIM['cloud'])
    t, a = p['other'][k], p['base']['LG']['designs'].loc[ANCHOR]
    _anchor_lines(ax, a, dict.fromkeys(('TOTEX_lo', 'TOTEX_median', 'TOTEX_hi'), REF_GREY))
    dx = 0.006 * np.diff(ax.get_xlim())[0]                                  # dashed bars just right of the solid ones
    ax.plot(t['CAPEX'], t['TOTEX_mean'], color=ORANGE, lw=1.3, ls='--', zorder=5.5)
    for al, r in t.iterrows():
        ax.plot([r['CAPEX'] + dx] * 2, [r['TOTEX_lo'], r['TOTEX_hi']], color=ORANGE, lw=1.1, ls=(0, (3, 1.5)), zorder=4.5)
        ax.scatter(r['CAPEX'], r['TOTEX_mean'], marker='D', s=26, color=pr.CMAP(al), edgecolor=ORANGE, lw=1.1, zorder=6)
    if 'best' in p:
        b = p['best']
        ax.plot([b['CAPEX']] * 2, [b['TOTEX_lo'], b['TOTEX_hi']], color=pr.RED, lw=1.8, zorder=6.5)
        ax.scatter(b['CAPEX'], b['TOTEX_mean'], marker='X', s=95, color=pr.RED, edgecolor='white', lw=0.8, zorder=7)
        txt = (f'best "both better" blend vs {ANCHOR} (fresh draws):\n'
               f"ΔL {b['dL']:+.2f}, ΔG {b['dG']:+.2f}, Δmean {b['dTOTEX_mean']:+.2f}\n"
               f"ΔP2.5 {b['dTOTEX_lo']:+.2f}, ΔP97.5 {b['dTOTEX_hi']:+.2f}")
    else:
        e = p['other_designs'].loc[ANCHOR]
        m = p['other_cost'].median(axis=1)
        x = p['base']['challenge']['per_draw']['capex'].median(axis=1)
        ax.scatter(x[m.index], m, s=42, facecolor='none', edgecolor=ORANGE, lw=1.1, zorder=3.5)
        txt = f"{ANCHOR}, re-dispatch − baseline:\nΔL {e['L'] - a['L']:+.2f}, ΔG {e['G'] - a['G']:+.2f}, Δmean {e['TOTEX_mean'] - a['TOTEX_mean']:+.2f}"
    ax.text(0.985, 0.985 if 'best' in p else 0.80, txt, transform=ax.transAxes, va='top', ha='right', fontsize=8, color=pr.RED if 'best' in p else ORANGE,
            zorder=7, bbox=dict(boxstyle='round,pad=0.35', fc='white', ec='0.75', alpha=0.92))
    return []


def profile_panel(ax, p, k, labels):
    before = list(ax.figure.axes)
    used = pr.alpha_profile(ax, p['base'], k, ylim=YLIM['profile'])
    bx = next(x for x in ax.figure.axes if x not in before)                 # weight axis made by alpha_profile
    for r in bx.patches:                                                    # left half = first sweep
        r.set_width(r.get_width() / 2)
    t, a = p['other'][k], p['base']['LG']['designs'].loc[ANCHOR]
    x, bottom = t.index.to_numpy(), np.zeros(len(t))
    names = [d for d in p['base']['LG']['designs'].index if t[d].max() >= 0.03]
    for d in [ANCHOR] * (ANCHOR in names) + [d for d in names if d != ANCHOR]:
        w = 100 * t[d].to_numpy(float)
        bx.bar(x + 0.0085, w, bottom=bottom, width=0.017, facecolor=(*plt.matplotlib.colors.to_rgb(pr._design_color(d, ANCHOR)), 0.32),
               edgecolor='white', hatch='////', lw=0)
        bottom += w
    _anchor_lines(ax, a, {'TOTEX_lo': REF_GREY, 'TOTEX_median': REF_GREY, 'TOTEX_hi': REF_GREY, 'L': pr.RED, 'G': pr.TEAL})
    for c in ('TOTEX_lo', 'TOTEX_hi'):
        ax.plot(x, t[c], color=ORANGE, lw=1.2, ls='--', zorder=5)
    ax.plot(x, t['TOTEX_mean'], color=ORANGE, lw=1.6, ls='--', marker='D', ms=3, zorder=5)
    ax.plot(x, t['L'], color='black', lw=1, ls=':', marker='s', ms=6.5, mfc='none', mec=pr.RED, zorder=5)
    ax.plot(x, t['G'], color='black', lw=1, ls=':', marker='^', ms=7.5, mfc='none', mec=pr.TEAL, zorder=5)
    n = [int(((s['L'] < r['L'] - TOL) & (s['G'] > r['G'] + TOL)).sum())
         for s, r in ((p['base']['LG']['sweep'][k], a), (t, p.get('other_designs', p['base']['LG']['designs']).loc[ANCHOR]))]
    ax.text(0.015, 0.975, f'α with smaller L AND larger G than {ANCHOR}:\n'
                          f'{labels[0]} {n[0]} of {len(t)}, {labels[1]} {n[1]} of {len(t)}',
            transform=ax.transAxes, va='top', ha='left', fontsize=8.5, zorder=7,
            bbox=dict(boxstyle='round,pad=0.35', fc='white', ec='0.75', alpha=0.92))
    return list(dict.fromkeys(used + names))


# ---------------------------------------------------------------------------------------------------------------------
# figures
# ---------------------------------------------------------------------------------------------------------------------
def _figure(items, kind, labels, title, note):
    """2 x 2 panels with the size and layout of plot_results.overview_figure. items = [(panel, direction, title)]."""
    with plt.rc_context({**pr.STYLE, 'hatch.linewidth': 0.6}):
        fig, axes = plt.subplots(2, 2, figsize=(14, 10.4), sharey=True)
        used = []
        for ax, (p, k, name) in zip(axes.flat, items):
            used += (cloud_panel if kind == 'cloud' else profile_panel)(ax, p, k, labels)
            ax.set_title(name, loc='left', fontweight='bold')
        a0 = ANCHOR if 'best' in items[0][0] else f'{ANCHOR} (baseline)'
        ref = Line2D([], [], color=REF_GREY, lw=0.9, ls=(0, (1, 2)), label=f'{a0}: P2.5, median, P97.5')
        if kind == 'cloud':
            h = pr._cloud_legend([p['base'] for p, _, _ in items])
            h[-1].set_label(f'{labels[0]}: mean, bar = P2.5–P97.5')
            h += [Line2D([], [], marker='D', ls='--', ms=6, color=ORANGE, mfc='0.3', label=f'{labels[1]}: mean, bar'), ref]
            if 'best' in items[0][0]:
                h.append(Line2D([], [], marker='X', ls='-', ms=9, color=pr.RED, mec='white', label='best "both better" blend (fresh draws)'))
            else:
                h.append(Line2D([], [], marker='o', ls='', mfc='none', mec=ORANGE, label='design median, re-dispatch'))
            ncol = 4
        else:
            h = pr._profile_legend(list(dict.fromkeys(used)), ANCHOR)
            h[1].set_label(f'mean TOTEX, {labels[0]}')
            h[5:5] = [Line2D([], [], color=ORANGE, lw=1.6, ls='--', marker='D', ms=3, label=f'mean, P2.5, P97.5: {labels[1]}'),
                      Line2D([], [], color='black', lw=1, ls=':', marker='s', ms=6.5, mfc='none', mec=pr.RED, label=f'L: {labels[1]}'),
                      Line2D([], [], color='black', lw=1, ls=':', marker='^', ms=7.5, mfc='none', mec=pr.TEAL, label=f'G: {labels[1]}'),
                      ref,
                      Line2D([], [], color=pr.RED, lw=0.9, ls=(0, (1, 2)), label=f'L of {a0}'),
                      Line2D([], [], color=pr.TEAL, lw=0.9, ls=(0, (1, 2)), label=f'G of {a0}'),
                      Patch(fc='0.8', label=f'weights, left half: {labels[0]}'),
                      Patch(fc='0.8', ec='white', hatch='////', lw=0, label=f'weights, right half: {labels[1]}')]
            ncol = 5
        return pr._finish(fig, h, kind, title, ncol, note)


def conclusion1(R, kind, direction):
    """4 districts, one direction: at most 3 designs (solid) vs unlimited blends (dashed)."""
    _prime_colours(R)
    keys = [k for k in rc.KEYS if k[1] == 'QUICK']
    n = [len(R['pools'][k]['saved']['designs']) for k in keys]
    return _figure([(load_blends(R, k), direction, k[0]) for k in keys], kind, ('max. 3 designs', 'unlimited blend'),
                   pr.TITLE[direction] + ' | max. 3 designs vs unlimited blend',
                   f'Preliminary: QUICK pools ({min(n)}–{max(n)} designs), 1000 draws')


def conclusion2(R, kind):
    """LowRise: rows = storage list and PV/HP list, columns = directions L and G; baseline dispatch vs re-dispatch."""
    _prime_colours(R)
    P = {c: load_redispatch(R, c) for c in abr.CASES}
    return _figure([(P[c], k, f"{LISTS[c]} ({len(P[c]['other_designs'])} designs), direction {k}") for c in P for k in 'LG'],
                   kind, ('baseline dispatch', 're-dispatch'),
                   'LowRise, capacities fixed: baseline dispatch vs re-dispatch at the drawn tariffs', '1000 draws, unlimited blends')


FIGURES = {**{f'{SLIDE[kd]}_4districts_direction_{k}_max3_vs_unlimited': (conclusion1, kd, k) for kd in SLIDE for k in 'LG'},
           **{f'{SLIDE[kd]}_LowRise_baseline_vs_redispatch': (conclusion2, kd) for kd in SLIDE}}


def make_all(R=None, folder=FIG_DIR, show=False):
    """All figures; an existing file is kept (plot_LG_evidence.save)."""
    R = R if R is not None else ev.load()
    out = {}
    for name, (fun, *args) in FIGURES.items():
        fig = fun(R, *args)
        out[name] = ev.save(fig, name, folder)
        plt.show() if show else plt.close(fig)
    return out


if __name__ == '__main__':                          # python plot_LG_slide1617_compare.py [folder]
    print('\n'.join(make_all(folder=sys.argv[1] if len(sys.argv) > 1 else FIG_DIR).values()))
