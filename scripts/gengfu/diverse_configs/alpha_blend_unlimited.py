"""
alpha_blend_unlimited.py
========================

Loss / gain blends WITHOUT a limit on the number of designs (user decision 2026-12-17). alpha_blend.py is not changed:
alpha_blend.alpha_LG_sweep() still gives the old result with at most 3 designs.

    L = P97.5 - median (possible loss), G = median - P2.5 (possible gain) of the blended TOTEX of each draw

    unlimited_LG_sweep()   the two alpha sweeps, every design of the pool may enter
    lg_front()             max G subject to L <= cap, for a grid of caps
    run()                  all of it for one pool (two passes)
    quadrant()             is there a blend with L < L(anchor) and G > G(anchor)?
    de_check()             independent check of a solution with differential evolution
    front_figure()         L-G plane per district with the front

Search (class Search): L and G are differences of order statistics, so they are not smooth and G is not convex.
    1. start set: all single designs, pairs (5 %), triples (10 %) and n_random Dirichlet weights over the whole simplex
    2. the best n_starts different starts are refined with (a) transfers between every pair of designs, (b) random
       directions, (c) steps of a linear program on the local gradients of the quantiles; step 20 % -> 0.05 %
    3. stop when no move improves the objective by more than TOL at the smallest step
Fixed seed. This is a heuristic: no proof of global optimality.
"""

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.lines import Line2D
from scipy.optimize import differential_evolution, linprog

from alpha_blend import ALPHAS_20, _candidates

COLS = ['TOTEX_mean', 'TOTEX_median', 'TOTEX_lo', 'TOTEX_hi', 'L', 'G', 'W']
STEPS = (0.2, 0.05, 0.01, 0.002, 0.0005)
TOL = 1e-6                # CHF/m2/yr
SMALL = 0.005             # weights below 0.5 % are reported but flagged
PENALTY = 20.0            # exact penalty for L > cap or G < floor (much larger than the slope of the front)


def kpis(P, X, tail=0.025):
    """Columns COLS for each weight row of P (shares, sum = 1). Same quantiles as np.quantile (linear)."""
    P, n = np.atleast_2d(P), X.shape[1]
    pos = np.array([tail, 0.5, 1 - tail]) * (n - 1)
    i, f = np.floor(pos).astype(int), pos - np.floor(pos)
    kth = np.unique(np.r_[i, np.minimum(i + 1, n - 1)])
    res = []
    for b in range(0, len(P), 2000):
        x = P[b:b + 2000] @ X
        mean = x.mean(axis=1)
        x.partition(kth, axis=1)
        lo, md, hi = (x[:, i] * (1 - f) + x[:, np.minimum(i + 1, n - 1)] * f).T
        res.append(np.c_[mean, md, lo, hi, hi - md, md - lo, hi - lo])
    return np.vstack(res)


class Search:
    def __init__(self, cost, *, band=0.95, n_random=30000, n_starts=12, seed=0):
        self.names, self.X, self.tail = list(cost.index), cost.to_numpy(), (1 - band) / 2
        self.n, self.n_starts, self.rng = len(self.names), n_starts, np.random.default_rng(seed)
        conc = (0.1, 0.3, 1.0)                                              # few designs ... all designs
        rnd = [self.rng.dirichlet(np.full(self.n, c), n_random // len(conc)) for c in conc]
        self.P = np.vstack([_candidates(self.n, 3) / 100, *rnd])
        self.K = kpis(self.P, self.X, self.tail)
        self.extra = []                                                     # solutions of earlier calls = more starts

    def _lp_moves(self, p, step, cL, cG, cM):
        """Best step inside a +-step box for the linearised objective; quantile gradients averaged over 2k+1 draws."""
        order, m, out = np.argsort(p @ self.X), self.X.shape[1], []
        for k in (0, max(m // 200, 2)):
            g = [self.X[:, order[max(int(q * (m - 1)) - k, 0):int(q * (m - 1)) + k + 2]].mean(axis=1)
                 for q in (self.tail, 0.5, 1 - self.tail)]
            c = cM * self.X.mean(axis=1) + cL * (g[2] - g[1]) - cG * (g[1] - g[0])
            r = linprog(c, A_eq=np.ones((1, self.n)), b_eq=[0], bounds=list(zip(-np.minimum(step, p), np.minimum(step, 1 - p))))
            if r.status == 0:
                out.append(p + r.x)
        return out

    def _refine(self, p, fun, slopes):
        v = fun(kpis(p, self.X, self.tail))[0]
        for step in STEPS:
            for _ in range(200):
                d = np.minimum(step, p)                                     # a -> b transfer, limited by the weight of a
                T = [p - d[a] * np.eye(self.n)[a] + d[a] * np.eye(self.n) for a in np.flatnonzero(p > 0)]
                z = self.rng.normal(size=(60, self.n))
                R = p + step * (z - z.mean(axis=1, keepdims=True)) / np.sqrt(self.n)
                M = np.vstack(T + [R] + [np.array(self._lp_moves(p, step, *s)).reshape(-1, self.n) for s in slopes])
                M = np.clip(M, 0, None)
                M /= M.sum(axis=1, keepdims=True)
                vv = fun(kpis(M, self.X, self.tail))
                j = int(vv.argmin())
                if vv[j] >= v - TOL:
                    break
                p, v = M[j], vv[j]
        return p, v

    def solve(self, fun, slopes):
        """Minimise fun(K) over the simplex. slopes = (cL, cG, cM) combinations for the linear steps."""
        P = np.vstack([self.P, *self.extra])
        K = np.vstack([self.K, *(kpis(e, self.X, self.tail) for e in self.extra)])
        starts = []
        for i in np.argsort(fun(K), kind='stable'):
            if all(np.abs(P[i] - s).sum() > 0.1 for s in starts):           # different blends, not copies of the best one
                starts.append(P[i])
                if len(starts) == self.n_starts:
                    break
        res = sorted((self._refine(p, fun, slopes) for p in starts), key=lambda t: t[1])
        p = res[0][0]
        self.extra.append(p[None])
        return p, res[0][1], sum(r[1] <= res[0][1] + 0.01 for r in res)     # last: starts that reach the same value

    def row(self, p):
        o = sorted(zip(p, self.names), reverse=True)
        return {**dict(zip(self.names, p)), **dict(zip(COLS, kpis(p, self.X, self.tail)[0])),
                'blend': ' + '.join(f'{w:.1%} {d}' for w, d in o if w >= SMALL),
                'small_weights': ' + '.join(f'{w:.2%} {d}' for w, d in o if 1e-6 < w < SMALL),
                'n_designs': int((p >= SMALL).sum())}


M_, L_, G_ = COLS.index('TOTEX_mean'), COLS.index('L'), COLS.index('G')


def unlimited_LG_sweep(search, alphas=ALPHAS_20):
    """Same two objectives as alpha_blend.alpha_LG_sweep(), all designs allowed. Returns {'L', 'G'} (index alpha)."""
    out = {}
    for d in 'LG':
        rows = []
        for a in alphas:
            if d == 'L':
                fun, s = (lambda K, a=a: (1 - a) * K[:, M_] + a * K[:, L_]), (a, 0, 1 - a)
            else:
                fun, s = (lambda K, a=a: (1 - a) * K[:, M_] - a * K[:, G_]), (0, a, 1 - a)
            p, v, hits = search.solve(fun, [s])
            rows.append({'alpha': float(a), **search.row(p), 'objective': v, 'starts_same_value': hits})
        out[d] = pd.DataFrame(rows).set_index('alpha')
    return out


def max_G(search, cap):
    """Blend with the largest G subject to L <= cap."""
    return search.solve(lambda K: -K[:, G_] + PENALTY * np.maximum(K[:, L_] - cap, 0), [(0, 1, 0), (1, 1, 0), (1, 0, 0), (.5, 1, 0)])


def min_L(search, floor):
    """Blend with the smallest L subject to G >= floor."""
    return search.solve(lambda K: K[:, L_] + PENALTY * np.maximum(floor - K[:, G_], 0), [(1, 0, 0), (1, 1, 0), (0, 1, 0), (1, .5, 0)])


def add_starts(search, *tables):
    """Give blends found earlier (rows with one column per design) to the search as extra starts."""
    for t in tables:
        w = t[search.names].to_numpy(float)
        search.extra.append(w / w.sum(axis=1, keepdims=True))


def lg_front(search, anchor, n_caps=20, beyond=1.25):
    """max G subject to L <= cap; caps from the smallest possible L to beyond * L(anchor), L(anchor) included."""
    k0 = kpis(np.eye(search.n)[search.names.index(anchor)], search.X, search.tail)[0]
    lmin = search.solve(lambda K: K[:, L_], [(1, 0, 0)])[1]
    caps = np.unique(np.r_[np.linspace(lmin + 1e-4, k0[L_], n_caps), np.linspace(k0[L_], beyond * k0[L_], 6)])
    rows = []
    for c in caps:
        p, _, hits = max_G(search, c)
        rows.append({'cap': c, **search.row(p), 'starts_same_value': hits})
    return pd.DataFrame(rows).set_index('cap')


def quadrant(search, anchor):
    """Three points of the upper-left quadrant of the anchor: 'max_G' (L <= L0), 'min_L' (G >= G0) and 'balanced'
    (largest t with L <= (1 - t) L0 and G >= (1 + t) G0). t <= 0: no blend is better in both."""
    k0 = kpis(np.eye(search.n)[search.names.index(anchor)], search.X, search.tail)[0]
    L0, G0 = k0[L_], k0[G_]
    sol = {'max_G': max_G(search, L0)[0], 'min_L': min_L(search, G0)[0],
           'balanced': search.solve(lambda K: np.maximum(K[:, L_] / L0 - 1, 1 - K[:, G_] / G0),
                                    [(1 / L0, 0, 0), (0, 1 / G0, 0), (1 / L0, 1 / G0, 0)])[0]}
    t = pd.DataFrame({'anchor': search.row(np.eye(search.n)[search.names.index(anchor)]),
                      **{k: search.row(p) for k, p in sol.items()}}).T
    t['dL'], t['dG'], t['d_mean'] = t['L'] - L0, t['G'] - G0, t['TOTEX_mean'] - k0[M_]
    t['t'] = np.minimum((1 - t['L'] / L0).astype(float), (t['G'] / G0 - 1).astype(float))
    return t


def run(cost, anchor, max3=None, alphas=ALPHAS_20, passes=2):
    """Sweeps, front and quadrant for one pool. max3 = {'L', 'G'} sweeps with at most 3 designs (extra starts). Every
    pass starts also from all blends of the passes before, so a solution missed for one alpha or cap is picked up."""
    s = Search(cost)
    if max3 is not None:
        add_starts(s, *max3.values())
    for _ in range(passes):
        out = {'sweep': unlimited_LG_sweep(s, alphas), 'front': lg_front(s, anchor), 'quadrant': quadrant(s, anchor)}
    single = pd.DataFrame(kpis(np.eye(s.n), s.X, s.tail), index=s.names, columns=COLS)
    return {'anchor': anchor, 'designs': single, **out}


def de_check(search, fun, seed=1, maxiter=400):
    """Minimum of fun(K) found by differential evolution (weights = normalised x^3, so that zeros are reachable)."""
    def f(x):
        w = np.atleast_2d(x.T) ** 3 + 1e-15
        return fun(kpis(w / w.sum(axis=1, keepdims=True), search.X, search.tail))
    return differential_evolution(f, [(0, 1)] * search.n, seed=seed, maxiter=maxiter, popsize=20, tol=1e-9, vectorized=True,
                                  updating='deferred', polish=False).fun


def front_figure(results, note=''):
    """One panel per district. results[d] = dict(anchor, designs, sweep, front)."""
    from plot_results import NAVY, RED, STYLE, TEAL
    gold = '#E69F00'
    with plt.rc_context(STYLE):
        fig, axes = plt.subplots(1, len(results), figsize=(3.6 * len(results), 4.9), sharex=True, sharey=True, squeeze=False)
        for ax, (d, r) in zip(axes.flat, results.items()):
            s, a0, f = r['designs'], r['anchor'], r['front']
            L0, G0 = s.at[a0, 'L'], s.at[a0, 'G']
            ax.fill_between([0, L0], G0, 15, color=gold, alpha=0.10, lw=0, zorder=0)
            ax.axline((0, 0), slope=1, color='0.75', ls=':', lw=1)
            ax.scatter(s['L'], s['G'], s=22, color='0.7', zorder=2)
            for k, c in (('L', RED), ('G', TEAL)):
                t = r['sweep'][k]
                ax.plot(t['L'], t['G'], color=c, lw=1.5, zorder=3)
                ax.scatter(t['L'].iloc[-1], t['G'].iloc[-1], s=70, marker='D', color=c, edgecolor='white', zorder=4)
            ax.plot(f['L'], f['G'], color=gold, lw=2.5, zorder=5)
            ax.scatter(L0, G0, s=70, color='#222222', zorder=6)
            ax.set_title(d, loc='left', fontweight='bold')
            ax.set_xlabel('L, possible loss [CHF/m²/yr]')
            ax.grid(alpha=0.3, lw=0.5)
        axes.flat[0].set_ylabel('G, possible gain [CHF/m²/yr]')
        axes.flat[0].set_xlim(0, 27)
        axes.flat[0].set_ylim(0, 15)
        h = [Line2D([], [], marker='o', ls='', ms=8, color='#222222', label='G0-01 (α = 0)'),
             Line2D([], [], color=gold, lw=2.5, label='front: max G for L ≤ cap'),
             plt.Rectangle((0, 0), 1, 1, color=gold, alpha=0.15, label='less loss AND more gain than G0-01'),
             Line2D([], [], marker='D', color=RED, label='direction L, ◆ = α 1'),
             Line2D([], [], marker='D', color=TEAL, label='direction G, ◆ = α 1'),
             Line2D([], [], marker='o', ls='', color='0.7', label='single designs')]
        fig.suptitle('Loss and gain of blends, no limit on the number of designs', x=0.01, ha='left', fontsize=14,
                     fontweight='bold', color=NAVY)
        fig.tight_layout(rect=(0, 0.15, 1, 0.98))
        fig.legend(handles=h, loc='lower left', bbox_to_anchor=(0.03, 0.0), ncol=3, frameon=False, fontsize=10)
        fig.text(0.99, 0.0, note, ha='right', va='bottom', fontsize=8.5, style='italic', color='0.5')
        return fig
