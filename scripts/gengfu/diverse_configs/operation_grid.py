"""
operation_grid.py
=================

REAL operation of a fixed design at every Monte-Carlo price point, from a grid of REHO re-dispatches (user 2026-12-05).

For each selected design (both pools, LowRise10_unc_PVHP and LowRise10_unc_storage), REHO re-optimises ONLY the
dispatch (fix_units = design of the baseline context run) on a 3 x 3 grid of (retail RT, feed-in FI) tariffs:
levels = [min, median, max] of the MC draws, so every MC point lies inside the grid (no extrapolation).
Grid nodes with FI >= RT are replaced (the corner RT 0.096 / FI 0.11 makes REHO arbitrage buy-low / sell-high up to
the grid capacity): that node is re-run at FI = 0.095 ('c02'); the old 'g02' run stays recorded but is never used.
Designs with rSOC get extra nodes at RT 0.15 and 0.20 (operation switch of rSOC designs at low RT).
The operation of an MC point is the piecewise-linear blend of the 3 nodes of its Delaunay triangle, on the TRUE node
positions in (RT, FI) scaled by their spread (weights >= 0, sum 1; a point outside the hull, only near the replaced
corner, takes the nearest hull point). Import, export, SS and storage throughput are blended; its cost is that
operation priced at the point's tariffs:

    TOTEX_r = TOTEX_baseline_op[d, r]                                (MC pipeline: sampled CAPEX, baseline dispatch)
              + sum_g w_rg * (OPEX_g(r) - OPEX_b(r)) / ERA
    OPEX_x(r) = Costs_op_x - el_cost_x(own run tariffs) + 1000 * (import_x[MWh] * RT_r - export_x[MWh] * FI_r)

(b = baseline context dispatch). Comfort-penalty (Costs_ft) differences between dispatches are left out, as in the
MC pipeline (they are <= 0.035 CHF/m2/yr for these designs; they are recorded per run). This is NOT a minimum-TOTEX choice:
the point's operation and cost may lie outside the range of the 3 context runs. best-of-3 and baseline-only are
kept for comparison only.

Designs with identical fix tables are run once (shared between the pools). Both pools were built with the same
District settings (settings.pickle identical), so a shared design has the same REHO inputs.

Validation: 3 designs x 5 random MC draws re-dispatched directly at the drawn tariffs, compared with the grid blend.

Existing modules are not changed. REHO results go to ONE crash-safe store per case
(results/LowRise10_unc_<case>/operation_grid/operation_grid_runs.pickle, resumable); MC results to new pickles
operation_grid_n<n>_s<seed>_<case>.pickle (never overwritten).
"""

import copy
import os
import pickle

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

import generate_config as gc

OPS = ['attractive', 'baseline', 'harsh']
STORE = 'operation_grid_runs'
REPRESENTATIVE = ['G4-01', 'G7-06', 'G0-01', 'G2-02', 'G0-02', 'G2-09']
VALIDATION_DESIGNS = ['G0-01', 'G0-02', 'G4-01']
STORAGE_UNITS = {'Battery_district': 'bat_discharge', 'rSOC_district': 'rsoc_discharge'}
METRICS = ['import', 'export', 'SS', 'bat_discharge', 'rsoc_discharge']
CORNER_FI = 0.095                    # FI of nodes that would have FI >= RT (arbitrage)
REFINE_RT = [0.15, 0.20]             # extra RT levels for designs with rSOC
LABEL = {'import': 'Grid import [kWh/m²/yr]', 'export': 'Grid export [kWh/m²/yr]', 'SS': 'Self-sufficiency [%]',
         'bat_discharge': 'Battery discharge [kWh/m²/yr]', 'rsoc_discharge': 'rSOC discharge [kWh/m²/yr]',
         'storage': 'Storage discharge [kWh/m²/yr]', 'TOTEX': 'TOTEX [CHF/m²/yr]'}
CTX_SYMBOL = {'attractive': 'triangle-up', 'baseline': 'circle', 'harsh': 'triangle-down'}
CTX_COLOR = {'attractive': '#2ca02c', 'baseline': '#1f77b4', 'harsh': '#d62728'}
LAYOUT = dict(template='simple_white', font=dict(family='Arial', size=12))


# =====================================================================================================================
# inputs
# =====================================================================================================================
def load_case(case_dir):
    """generate_config_unc output (selection, files, summary_df) of one pool."""
    return pickle.load(open(os.path.join(case_dir, 'generate_config_unc_out.pickle'), 'rb'))


def context_result(case_dir, file):
    return pickle.load(open(os.path.join(case_dir, file + '.pickle'), 'rb'))[file][0]


def load_blend(case_dir, case, n_runs=1000, seed=42):
    """operation_blend pickle of the case (MC draws and TOTEX of the 3 context dispatches per draw)."""
    f = os.path.join(case_dir, 'operation_blend', f'operation_blend_n{n_runs}_s{seed}_{case}.pickle')
    return pickle.load(open(f, 'rb'))


def grid_levels(draws, decimals=4):
    """{'RT': [min, median, max], 'FI': [...]} of the MC draws (rounded: these are REHO inputs)."""
    out = {}
    for k, c in (('RT', 'electricity_retail'), ('FI', 'electricity_feed_in')):
        v = draws[c].to_numpy()
        out[k] = [round(float(v.min()), decimals), round(float(np.median(v)), decimals), round(float(v.max()), decimals)]
    return out


def grid_points(levels):
    """DataFrame of the 9 grid points, index 'g<i><j>' (i = RT level, j = FI level)."""
    rows = [{'point': f'g{i}{j}', 'RT': rt, 'FI': fi, 'i': i, 'j': j}
            for i, rt in enumerate(levels['RT']) for j, fi in enumerate(levels['FI'])]
    return pd.DataFrame(rows).set_index('point')


def fix_signature(fix, decimals=4):
    used = fix[fix['Units_Use'] > 0.5]
    return tuple(sorted((u, round(float(m), decimals)) for u, m in used['Units_Mult'].items()))


def has_rsoc(fix):
    r = fix[[u.startswith('rSOC_district') for u in fix.index]]
    return bool(((r['Units_Mult'] > gc.SIZE_TOL) & (r['Units_Use'] > 0.5)).any())


def node_points(levels, refine=False, corner_fi=CORNER_FI, refine_rt=REFINE_RT):
    """Interpolation nodes (index = store key, columns RT, FI): 3 x 3 grid without nodes with FI >= RT, which are
    replaced by 'c<i><j>' at FI = corner_fi; refine adds 'r<RT*100>_<j>' at refine_rt x FI levels (FI capped too)."""
    rows = {}
    for p, r in grid_points(levels).iterrows():
        if r['FI'] >= r['RT']:
            rows['c' + p[1:]] = (r['RT'], min(corner_fi, r['RT'] - 1e-3))
        else:
            rows[p] = (r['RT'], r['FI'])
    if refine:
        for rt in refine_rt:
            for j, fi in enumerate(levels['FI']):
                rows[f'r{int(round(100 * rt))}_{j}'] = (rt, min(fi, corner_fi, rt - 1e-3))
    return pd.DataFrame.from_dict(rows, orient='index', columns=['RT', 'FI'])


def extra_jobs(plan, levels):
    """Jobs for the nodes not in the 3 x 3 grid: replacement corners (stage 'corner', every design) and RT refinement
    (stage 'refine', designs with rSOC)."""
    base = grid_points(levels).index
    jobs = []
    for (case, d), pr in plan[plan['runs_here']].iterrows():
        nodes = node_points(levels, refine=pr['rsoc'])
        for p, r in nodes.iterrows():
            if p in base:
                continue
            jobs.append(dict(case=case, design=d, point=p, RT=float(r['RT']), FI=float(r['FI']),
                             stage='corner' if p.startswith('c') else 'refine'))
    jobs = pd.DataFrame(jobs)
    return jobs.sort_values('stage', key=lambda s: s.map({'corner': 0, 'refine': 1}), kind='stable')


def design_plan(case_dirs):
    """Selected designs of every case, with the (case, design) that owns the REHO runs (identical fix tables are
    run once, the first case in case_dirs owning them). Returns (plan DataFrame, fix tables, baseline results)."""
    rows, fixes, base, owner = [], {}, {}, {}
    for case, cdir in case_dirs.items():
        O = load_case(cdir)
        for d in O['selection']['selected']:
            res = context_result(cdir, O['files'].loc[(d, 'baseline'), 'file'])
            fix = gc.fix_table(res)
            sig = fix_signature(fix)
            first = owner.setdefault(sig, (case, d))
            fixes[(case, d)], base[(case, d)] = fix, res
            rows.append({'case': case, 'design': d, 'owner_case': first[0], 'owner_design': first[1],
                         'runs_here': first == (case, d), 'tech_set': O['pool_table'].loc[d, 'tech_set'],
                         'rsoc': has_rsoc(fix)})
    return pd.DataFrame(rows).set_index(['case', 'design']), fixes, base


def make_district(case_dir, store_dir, qb_file):
    """District with the SAME settings as the case's context runs (settings.pickle of the case)."""
    S = pickle.load(open(os.path.join(case_dir, 'settings.pickle'), 'rb'))
    qbd = gc.load_buildings(S['district'], qb_file, buildings=S['egids'])
    cfg = {**gc.DEFAULT_REHO, 'cluster': S['cluster'], 'DW_params': S['DW_params'],
           'comfort_penalty': S['comfort_penalty']}
    # solver settings of the case; folders made before 2026-12-23 have none: they ran with the Gurobi defaults on the
    # 20-core PC, which are the explicit values of gc.DEFAULT_REHO
    cfg['method'] = {**gc.DEFAULT_REHO['method'], **S.get('solver', {})}
    os.makedirs(store_dir, exist_ok=True)
    return gc.District(S['district'], qbd, store_dir, S['reference_context'], S['tech'], cfg)


def validation_draws(draws, n=5, seed=7):
    """n random MC draws (same for every validation design)."""
    idx = np.sort(np.random.default_rng(seed).choice(len(draws), n, replace=False))
    v = draws.iloc[idx][['run_id', 'electricity_retail', 'electricity_feed_in']].rename(
        columns={'electricity_retail': 'RT', 'electricity_feed_in': 'FI'})
    v.index = [f'v{int(r)}' for r in v['run_id']]
    return v


def job_list(plan, gpts, vpts, representative=REPRESENTATIVE, validation_designs=VALIDATION_DESIGNS):
    """Ordered REHO jobs: representative designs (grid), validation runs, remaining designs (grid).
    Each job: owner case, design, point key, RT, FI, stage."""
    owners = plan[plan['runs_here']].reset_index()
    owners['key'] = list(zip(owners['case'], owners['design']))
    rep = [k for d in representative for k in owners['key'] if k[1] == d]
    rest = [k for k in owners['key'] if k not in rep]
    jobs = []
    for stage, keys in (('representative', rep), ('rest', rest)):
        for case, d in keys:
            jobs += [dict(case=case, design=d, point=p, RT=float(r['RT']), FI=float(r['FI']), stage=stage)
                     for p, r in gpts.iterrows()]
        if stage == 'representative':
            for d in validation_designs:
                case, od = plan.xs(d, level='design').iloc[0][['owner_case', 'owner_design']]
                jobs += [dict(case=case, design=od, point=p, RT=float(r['RT']), FI=float(r['FI']), stage='validation')
                         for p, r in vpts.iterrows()]
    return pd.DataFrame(jobs)


def run_all(case_dirs, qb_file, refine=None, n_runs=1000, seed=42, levels_case=None, validation_designs=('G0-01', 'G0-02'),
            tag='_refined_all', run_reho=True):
    """Operation grid of the given pools from scratch: REHO fix_units runs on the RT x FI nodes (resumable, one store
    per owner case), then operation_grid_n<n>_s<seed>_<case><tag>.pickle per case (never overwritten).

    case_dirs : {case: pool folder}; the first case owns designs with identical fix tables (run once).
    refine : {case: 'all' | 'rsoc' | None}: RT refinement nodes (REFINE_RT x 3 FI) used for every design, only for
        designs with rSOC, or none. The reported results use {'storage': 'all', 'PVHP': 'rsoc'} (storage: run_og_refall
        2026-12-05; PV/HP: run_g4fix_ops 2026-12-14, which interpolated with plan['rsoc']).
    levels_case : case whose MC draws give the grid levels (default: first case; both pools have the same tariff draws).
    """
    refine = refine or {c: 'all' for c in case_dirs}
    grid_dirs = {c: os.path.join(d, 'operation_grid') for c, d in case_dirs.items()}
    plan, fixes, base = design_plan(case_dirs)
    lc = levels_case or next(iter(case_dirs))
    draws = load_blend(case_dirs[lc], lc, n_runs, seed)['draws']
    levels = grid_levels(draws)
    vpts = validation_draws(draws, n=5, seed=7)
    want = pd.Series([refine.get(c) == 'all' or (refine.get(c) == 'rsoc' and bool(r)) for (c, _), r in plan['rsoc'].items()],
                     index=plan.index)
    plan_mc = plan.assign(rsoc=want)                                      # nodes used in the MC of each case
    need = want.groupby([plan['owner_case'], plan['owner_design']]).any()  # refinement runs of the owner
    plan_jobs = plan.assign(rsoc=[bool(need[(oc, od)]) for oc, od in zip(plan['owner_case'], plan['owner_design'])])
    vd = [d for d in validation_designs if d in plan.index.get_level_values('design')]
    jobs = pd.concat([job_list(plan, grid_points(levels), vpts, representative=[], validation_designs=vd),
                      extra_jobs(plan_jobs, levels)], ignore_index=True)
    ctxs = {c: make_district(case_dirs[c], grid_dirs[c], qb_file) for c in case_dirs}
    print('grid levels', levels, '| REHO jobs', len(jobs), jobs.groupby('stage').size().to_dict())
    if run_reho:
        run_jobs(ctxs, fixes, jobs)
    recs = records_table(ctxs, plan, base, gc.DEFAULT_CONTEXTS, case_dirs)
    era = next(iter(ctxs.values())).era
    return {c: mc_case(c, case_dirs[c], recs, plan_mc, levels, era, gc.DEFAULT_CONTEXTS, n_runs, seed,
                       out_dir=grid_dirs[c], tag=tag) for c in case_dirs}


def run_jobs(ctxs, fixes, jobs, stages=None):
    """REHO fix_units re-dispatch for every job not yet stored (resumable). ctxs: {case: District}."""
    todo = jobs if stages is None else jobs[jobs['stage'].isin(stages)]
    t0 = pd.Timestamp.now()
    for _, j in todo.iterrows():
        ctx, key = ctxs[j['case']], (j['design'], j['point'])
        if key in ctx.load(STORE)['results']:
            continue
        name = f"og_{j['design']}_{j['point']}"
        reho = ctx.make_reho(name, 'TOTEX', rt=j['RT'], fi=j['FI'], fix=fixes[(j['case'], j['design'])])
        ctx.solve(STORE, key, reho, name, {k: j[k] for k in ('design', 'point', 'RT', 'FI', 'stage')})
    print('wall time', pd.Timestamp.now() - t0)
    failed = {(c, k): m['error'] for c, ctx in ctxs.items() for k, m in ctx.load(STORE)['meta'].items() if 'error' in m}
    print('failed runs:', failed)
    return failed


# =====================================================================================================================
# records of one REHO result
# =====================================================================================================================
def _dp(res):
    t = res['df_Time']
    t = t.groupby(level=0).first() if isinstance(t.index, pd.MultiIndex) else t
    return t['dp'] * t['dt']


def storage_discharge(res, era):
    """Annual electricity discharged by Battery_district / rSOC_district [kWh/m2/yr] (dp-weighted typical days)."""
    ut = res['df_Unit_t'].xs('Electricity', level='Layer')
    w = _dp(res)
    out = {}
    for u, k in STORAGE_UNITS.items():
        if u in ut.index.get_level_values('Unit'):
            s = ut.xs(u, level='Unit')['Units_supply']
            out[k] = float((s.to_numpy() * w.reindex(s.index.get_level_values('Period')).to_numpy()).sum()) / era
        else:
            out[k] = 0.0
    return out


def record(res, era, rt, fi):
    p = res['df_Performance'].loc['Network']
    net = res['df_Annuals'].xs('Network', level='Hub')
    imp, exp = float(net.loc['Electricity', 'Supply_MWh']), float(net.loc['Electricity', 'Demand_MWh'])
    return {'RT_run': rt, 'FI_run': fi, 'import_MWh': imp, 'export_MWh': exp,
            'import': 1000 * imp / era, 'export': 1000 * exp / era,
            'Costs_op': float(p['Costs_op']), 'Costs_inv': float(p['Costs_inv']), 'Costs_ft': float(p['Costs_ft']),
            'el_cost_own': 1000 * (imp * rt - exp * fi), 'SS': gc.kpis(res, era)['SS'], **storage_discharge(res, era)}


def records_table(ctxs, plan, base, contexts, case_dirs):
    """One row per (case, design, kind, point): kind 'context', 'grid' (every node run, the excluded 'g02' too) or
    'validation' (direct runs 'v<run_id>'). Tariffs of each run from the store meta."""
    rows = []
    era = next(iter(ctxs.values())).era
    stores = {c: ctx.load(STORE) for c, ctx in ctxs.items()}
    for (case, d), pr in plan.iterrows():
        st = stores[pr['owner_case']]
        O = load_case(case_dirs[case])
        for o in OPS:
            res = base[(case, d)] if o == 'baseline' else context_result(case_dirs[case], O['files'].loc[(d, o), 'file'])
            rows.append({'case': case, 'design': d, 'kind': 'context', 'point': o,
                         **record(res, era, contexts[o]['RT'], contexts[o]['FI'])})
        for (od, p), res in st['results'].items():
            if od != pr['owner_design']:
                continue
            m = st['meta'][(od, p)]
            rows.append({'case': case, 'design': d, 'kind': 'validation' if p.startswith('v') else 'grid', 'point': p,
                         **record(res, era, float(m['RT']), float(m['FI']))})
    return pd.DataFrame(rows).set_index(['case', 'design', 'kind', 'point'])


# =====================================================================================================================
# Monte Carlo
# =====================================================================================================================
def bilinear_weights(rt, fi, levels):
    """[R x 9] weights over the grid points g<i><j> (bilinear in the cell containing the point; >= 0, sum 1)."""
    a, b = np.asarray(levels['RT'], float), np.asarray(levels['FI'], float)
    rt, fi = np.clip(np.asarray(rt, float), a[0], a[-1]), np.clip(np.asarray(fi, float), b[0], b[-1])
    i = np.clip(np.searchsorted(a, rt, side='right') - 1, 0, len(a) - 2)
    j = np.clip(np.searchsorted(b, fi, side='right') - 1, 0, len(b) - 2)
    t = (rt - a[i]) / (a[i + 1] - a[i])
    u = (fi - b[j]) / (b[j + 1] - b[j])
    W = np.zeros((len(rt), len(a) * len(b)))
    n = np.arange(len(rt))
    for di, dj, w in ((0, 0, (1 - t) * (1 - u)), (1, 0, t * (1 - u)), (0, 1, (1 - t) * u), (1, 1, t * u)):
        np.add.at(W, (n, (i + di) * len(b) + (j + dj)), w)
    return W


def tri_weights(rt, fi, nodes):
    """[R x n] piecewise-linear (Delaunay) weights over the nodes, in (RT, FI) scaled by the node spread.
    Points outside the hull take the nearest hull point (linear between the 2 ends of that hull edge).
    Returns (W, outside mask)."""
    from scipy.spatial import Delaunay
    P = nodes[['RT', 'FI']].to_numpy(float)
    scale = np.ptp(P, axis=0)
    Ps = P / scale
    X = np.column_stack([np.asarray(rt, float), np.asarray(fi, float)]) / scale
    tri = Delaunay(Ps)
    simp = tri.find_simplex(X, tol=1e-12)
    W = np.zeros((len(X), len(P)))
    inside = simp >= 0
    T = tri.transform[simp[inside]]
    b = np.einsum('nij,nj->ni', T[:, :2], X[inside] - T[:, 2])
    lam = np.column_stack([b, 1 - b.sum(axis=1)])
    Wi = np.zeros((inside.sum(), len(P)))
    for k in range(3):
        np.add.at(Wi, (np.arange(len(Wi)), tri.simplices[simp[inside], k]), lam[:, k])
    W[inside] = Wi
    edges = tri.convex_hull                                  # [m x 2] node indices
    for n in np.where(~inside)[0]:
        best = (np.inf, None, None, None)
        for i, j in edges:
            a_, b_ = Ps[i], Ps[j]
            t = np.clip((X[n] - a_) @ (b_ - a_) / ((b_ - a_) @ (b_ - a_)), 0, 1)
            dist = np.linalg.norm(a_ + t * (b_ - a_) - X[n])
            if dist < best[0]:
                best = (dist, i, j, t)
        _, i, j, t = best
        W[n, i] += 1 - t
        W[n, j] += t
    W = np.clip(W, 0, None)
    return W / W.sum(axis=1, keepdims=True), ~inside


def opex_at(rec, rt, fi, include_ft=False):
    """OPEX [CHF/yr] of a dispatch priced at tariffs (rt, fi) (arrays). include_ft adds the comfort penalty; off by
    default, as in the MC pipeline (TOTEX_perturbed does not change Costs_ft between dispatches; check: the 3 context
    dispatches re-priced this way reproduce totex_by_operation exactly, with Costs_ft they differ by <= 0.035)."""
    return (rec['Costs_op'] - rec['el_cost_own'] + (rec['Costs_ft'] if include_ft else 0.0)
            + 1000 * (rec['import_MWh'] * np.asarray(rt) - rec['export_MWh'] * np.asarray(fi)))


def mc_case(case, case_dir, recs, plan, levels, era, contexts, n_runs=1000, seed=42, differ_tol=0.05,
            differ_floor=1.0, refine=True, out_dir=None, tag=''):
    """Grid-interpolated operation and cost of every design at every MC draw of the case. Pickle never overwritten.
    refine=False: rSOC designs without the refinement nodes (comparison)."""
    pkl = None
    if out_dir:
        pkl = os.path.join(out_dir, f'operation_grid_n{n_runs}_s{seed}_{case}{tag}.pickle')
        if os.path.exists(pkl):
            raise FileExistsError(f'{pkl} exists; load it instead')
    ob = load_blend(case_dir, case, n_runs, seed)
    draws = ob['draws']
    rt, fi = draws['electricity_retail'].to_numpy(), draws['electricity_feed_in'].to_numpy()
    tbo = ob['per_draw']['totex_by_operation']
    designs = list(tbo['baseline'].index)
    runs = tbo['baseline'].columns
    per = {m: {} for m in METRICS + ['storage', 'TOTEX']}
    checks, differs, weights, nodes_used, outside = [], [], {}, {}, {}
    for d in designs:
        r = recs.loc[(case, d)]
        nodes = node_points(levels, refine=refine and plan.loc[(case, d), 'rsoc'])
        g = (r.loc['grid'] if 'grid' in r.index.get_level_values('kind') else r.iloc[:0].droplevel('kind')).reindex(nodes.index)
        if g['import'].isna().any():
            print(f'{case} {d}: nodes missing {list(g.index[g["import"].isna()])}, left out')
            continue
        W, out_ = tri_weights(rt, fi, nodes)
        weights[d], nodes_used[d], outside[d] = pd.DataFrame(W, index=runs, columns=nodes.index), nodes, int(out_.sum())
        b = r.loc[('context', 'baseline')]
        for m in METRICS:
            per[m][d] = W @ g[m].to_numpy()
        per['storage'][d] = per['bat_discharge'][d] + per['rsoc_discharge'][d]
        G = np.vstack([opex_at(g.loc[p], rt, fi) for p in nodes.index])         # [n x R]
        per['TOTEX'][d] = tbo['baseline'].loc[d].to_numpy() + ((W * G.T).sum(axis=1) - opex_at(b, rt, fi)) / era
        # checks: (1) this pricing reproduces the MC pipeline for the 3 pure context dispatches,
        #         (2) fix_units keeps CAPEX: Costs_inv of grid runs = baseline context run
        rep = max(np.abs(tbo['baseline'].loc[d].to_numpy() + (opex_at(r.loc[('context', o)], rt, fi) - opex_at(b, rt, fi))
                         / era - tbo[o].loc[d].to_numpy()).max() for o in OPS)
        checks.append({'design': d, 'max_err_reprice_contexts': rep,
                       'max_dCosts_inv_per_m2': float(np.abs(g['Costs_inv'] - b['Costs_inv']).max() / era)})
        # operation clearly different from all 3 contexts
        imp, exp = per['import'][d], per['export'][d]
        diff_strict, diff_floor = np.ones(len(rt), bool), np.ones(len(rt), bool)
        for o in OPS:
            c = r.loc[('context', o)]
            di, de = np.abs(imp - c['import']), np.abs(exp - c['export'])
            diff_strict &= (di > differ_tol * abs(c['import'])) | (de > differ_tol * abs(c['export']))
            diff_floor &= ((di > max(differ_tol * abs(c['import']), differ_floor))
                           | (de > max(differ_tol * abs(c['export']), differ_floor)))
        differs.append({'design': d, 'share_differs_5pct': diff_strict.mean(),
                        f'share_differs_5pct_floor{differ_floor:g}': diff_floor.mean()})
    frame = lambda dct: pd.DataFrame(dct, index=runs).T.rename_axis('design')
    per = {m: frame(v) for m, v in per.items()}
    totex = {'grid': per['TOTEX'], 'baseline_only': tbo['baseline'].loc[per['TOTEX'].index],
             'best_of_3': tbo['attractive'].loc[per['TOTEX'].index]}
    for o in OPS:
        totex['best_of_3'] = np.minimum(totex['best_of_3'], tbo[o].loc[per['TOTEX'].index])
    q = lambda X: pd.DataFrame({'P5': X.quantile(0.05, axis=1), 'P50': X.quantile(0.5, axis=1),
                                'P95': X.quantile(0.95, axis=1)})
    op_summary = pd.concat({m: q(per[m]) for m in ['import', 'export', 'SS', 'storage']}, axis=1)
    totex_summary = pd.concat({k: pd.DataFrame({'mean': v.mean(axis=1), 'P2.5': v.quantile(0.025, axis=1),
                                                'P97.5': v.quantile(0.975, axis=1)}) for k, v in totex.items()}, axis=1)
    out = {'per_draw': per, 'totex': totex, 'weights': weights, 'nodes': nodes_used,
           'outside_hull': pd.Series(outside, name='n_outside_hull'),
           'operation_summary': op_summary, 'totex_summary': totex_summary,
           'differs': pd.DataFrame(differs).set_index('design'), 'checks': pd.DataFrame(checks).set_index('design'),
           'records': recs.loc[case], 'draws': draws,
           'settings': dict(case=case, levels=levels, n_runs=n_runs, seed=seed, era=era, contexts=contexts,
                            differ_tol=differ_tol, differ_floor=differ_floor, refine=refine, corner_fi=CORNER_FI,
                            refine_rt=REFINE_RT, interpolation='Delaunay, piecewise linear, scaled (RT, FI)',
                            totex='baseline_op MC TOTEX + blend of OPEX differences (Costs_ft as in the MC pipeline)')}
    if pkl:
        with open(pkl, 'wb') as fh:
            pickle.dump(out, fh)
    return out


def validate(recs, case, case_dir, plan, levels, vpts, era, designs=VALIDATION_DESIGNS, n_runs=1000, seed=42,
             refine=True):
    """Grid blend vs direct REHO re-dispatch at the validation draws (import, export, SS, storage, TOTEX)."""
    ob = load_blend(case_dir, case, n_runs, seed)
    tb = ob['per_draw']['totex_by_operation']['baseline']
    rows = []
    for d in designs:
        if (case, d) not in recs.index.droplevel([2, 3]):
            continue
        r = recs.loc[(case, d)]
        if 'validation' not in r.index.get_level_values('kind'):
            continue
        nodes = node_points(levels, refine=refine and plan.loc[(case, d), 'rsoc'])
        g, b = r.loc['grid'].reindex(nodes.index), r.loc[('context', 'baseline')]
        if g['import'].isna().any():
            continue
        for p, v in vpts.iterrows():
            if p not in r.loc['validation'].index:
                continue
            x = r.loc[('validation', p)]
            w = tri_weights([v['RT']], [v['FI']], nodes)[0][0]
            t_b = float(tb.loc[d, int(v['run_id'])])
            row = {'design': d, 'point': p, 'RT': v['RT'], 'FI': v['FI']}
            for m in ['import', 'export', 'SS', 'bat_discharge', 'rsoc_discharge']:
                row[f'{m}_direct'], row[f'{m}_grid'] = x[m], w @ g[m].to_numpy()
                row[f'err_{m}'] = row[f'{m}_grid'] - x[m]
            G = np.array([opex_at(g.loc[q], v['RT'], v['FI']) for q in nodes.index])
            row['TOTEX_direct'] = t_b + (opex_at(x, v['RT'], v['FI']) - opex_at(b, v['RT'], v['FI'])) / era
            row['TOTEX_grid'] = t_b + (w @ G - opex_at(b, v['RT'], v['FI'])) / era
            row['err_TOTEX'] = row['TOTEX_grid'] - row['TOTEX_direct']
            rows.append(row)
    return pd.DataFrame(rows).set_index(['design', 'point']) if rows else pd.DataFrame()


# =====================================================================================================================
# figures
# =====================================================================================================================
def _grid_shape(n, ncol=4):
    return int(np.ceil(n / ncol)), min(ncol, n)


def fig_import_export(mc, recs, case):
    designs = list(mc['per_draw']['import'].index)
    nr, nc = _grid_shape(len(designs))
    fig = make_subplots(nr, nc, subplot_titles=designs, horizontal_spacing=0.06, vertical_spacing=0.09)
    rt = mc['draws']['electricity_retail'].to_numpy()
    for k, d in enumerate(designs):
        row, col = k // nc + 1, k % nc + 1
        r = recs.loc[(case, d)]
        fig.add_trace(go.Scatter(x=mc['per_draw']['import'].loc[d], y=mc['per_draw']['export'].loc[d], mode='markers',
                                 marker=dict(size=4, color=rt, colorscale='Viridis', cmin=rt.min(), cmax=rt.max(),
                                             showscale=k == 0, colorbar=dict(title='RT [CHF/kWh]', len=0.5)),
                                 name='MC points', showlegend=k == 0, opacity=0.6), row, col)
        g = r.loc['grid'].reindex(mc['nodes'][d].index)
        fig.add_trace(go.Scatter(x=g['import'], y=g['export'], mode='markers', name='grid dispatches',
                                 marker=dict(symbol='x', size=8, color='black'), showlegend=k == 0,
                                 text=list(g.index), hovertemplate='%{text}<extra></extra>'), row, col)
        for o in OPS:
            c = r.loc[('context', o)]
            fig.add_trace(go.Scatter(x=[c['import']], y=[c['export']], mode='markers', name=f'context {o}',
                                     marker=dict(symbol=CTX_SYMBOL[o], size=11, color=CTX_COLOR[o],
                                                 line=dict(color='black', width=1)), showlegend=k == 0), row, col)
    fig.update_xaxes(title_text='Import [kWh/m²/yr]', row=nr)
    fig.update_yaxes(title_text='Export [kWh/m²/yr]', col=1)
    fig.update_layout(**LAYOUT, width=1500, height=380 * nr + 120, title=f'{case}: grid-interpolated operation of the MC points',
                      legend=dict(orientation='h', y=-0.08))
    return fig


def fig_operation_boxes(mc, recs, case):
    designs = list(mc['per_draw']['import'].index)
    ms = ['SS', 'import', 'export', 'storage']
    fig = make_subplots(len(ms), 1, shared_xaxes=True, vertical_spacing=0.04)
    for i, m in enumerate(ms):
        for d in designs:
            fig.add_trace(go.Box(y=mc['per_draw'][m].loc[d], name=d, marker_color='#7f7f7f', boxpoints=False,
                                 showlegend=False), i + 1, 1)
        for o in OPS:
            v = [(recs.loc[(case, d, 'context', o), 'bat_discharge'] + recs.loc[(case, d, 'context', o), 'rsoc_discharge'])
                 if m == 'storage' else recs.loc[(case, d, 'context', o), m] for d in designs]
            fig.add_trace(go.Scatter(x=designs, y=v, mode='markers', name=f'context {o}', showlegend=i == 0,
                                     marker=dict(symbol=CTX_SYMBOL[o], size=9, color=CTX_COLOR[o],
                                                 line=dict(color='black', width=1))), i + 1, 1)
        fig.update_yaxes(title_text=LABEL[m], row=i + 1, col=1)
    fig.update_layout(**LAYOUT, width=1300, height=1100, title=f'{case}: operation over the MC points vs the 3 contexts',
                      legend=dict(orientation='h', y=-0.05))
    return fig


def fig_totex(mc, case):
    designs = list(mc['totex']['grid'].index)
    fig = go.Figure()
    colors = {'grid': '#1f77b4', 'baseline_only': '#7f7f7f', 'best_of_3': '#ff7f0e'}
    names = {'grid': 'grid-interpolated operation', 'baseline_only': 'baseline operation only', 'best_of_3': 'best of 3'}
    for k, v in mc['totex'].items():
        x = np.repeat(designs, v.shape[1])
        fig.add_trace(go.Box(x=x, y=v.loc[designs].to_numpy().ravel(), name=names[k], marker_color=colors[k],
                             boxpoints=False))
    fig.update_layout(**LAYOUT, boxmode='group', width=1400, height=550, yaxis_title=LABEL['TOTEX'],
                      title=f'{case}: TOTEX over the MC points', legend=dict(orientation='h', y=-0.15))
    return fig


def save_figures(figs, fig_dir):
    os.makedirs(fig_dir, exist_ok=True)
    for name, fig in figs.items():
        fig.write_html(os.path.join(fig_dir, f'{name}.html'))
        try:
            fig.write_image(os.path.join(fig_dir, f'{name}.png'), scale=2)
        except Exception as e:                                             # kaleido missing / failing: html only
            print('png not written', name, repr(e)[:200])
