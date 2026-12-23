"""
generate_config_unc.py
======================

``generate_config_unc()``: generate_config() driven by a LIST OF UNCERTAIN PARAMETERS (supervisor 2026-12-04).
New module: generate_config.py is NOT changed; its REHO wrapper (District), KPIs, selection, context runs, summary and
figures are imported and reused. Only the generation levers (step 1) and the evaluation bookkeeping (step 2) are new.

    Inputs   district, uncertain_params (ids of scripts/uncertainty/energy_storage_parameters.xlsx, no ranges),
             uncertainty_distributions (esd.build_distribution_dict output), contexts
    Rule     parameters NOT in the list are fixed at their median (technology costs) or at the reference context
             (tariffs); the parameters in the list drive the pool. All technologies of generate_config stay available
             (user 2026-12-04: storage whose cost is certain is allowed, at its median cost, but gets no own levers).

Levers (step 1), all TOTEX-optimal REHO runs at the reference context and median costs unless stated:
    G0 anchors      TOTEX optimum; SS maximum (only if a tariff is uncertain)
    G6 scan         each uncertain cost/lifetime parameter at its P2.5 and P97.5, the others at the median
    G1 tariffs      RT x FI grid of P2.5 / P50 / P97.5 of the uncertain tariffs (the certain one at the reference)
    G7 joint LHS    n_lhs Latin-hypercube samples of ALL uncertain parameters together
    G4 exclusion    each STORAGE acted on by an uncertain parameter excluded once (battery; rSOC chain);
                    PV and heat pump are never excluded (base technologies: no-PV / no-HP designs are unrealistic)
    G5 sizes        forced minimum size of each uncertain storage at 25/50/75/100 % of the largest size seen in
                    G0/G6/G1/G7 (fallback: per-1000 m2 defaults); PV: roof share 50 / 75 %; heat pump: none
    G2 MGA          TOTEX <= TOTEX_opt + eps |TOTEX_opt|, min CAPEX / max CAPEX (+ max SS if a tariff is uncertain)
    G3 SS target    import fixed at 25/50/75 % of the way to the SS maximum (only if a tariff is uncertain)
Then (unchanged, generate_config): evaluate every design with fix_units at the reference context and median costs,
select N diverse designs, re-run them in every context (only the reference context if no tariff is uncertain),
summary_df + figures.

Percentiles: P2.5 / P97.5 of the fitted distribution, clipped to the literature limits p_lower / p_upper (the bounds
the Monte Carlo sampler uses). Median: rv.median() clipped the same way (what the MC uses for frozen parameters).
"""

import copy
import os
import pickle

import numpy as np
import pandas as pd
from scipy.stats import qmc

import generate_config as gc

TARIFFS = {'electricity_retail': 'RT', 'electricity_feed_in': 'FI'}
RSOC_KH_TO_YR = gc.RSOC_KH_TO_YR

# The ONLY place where technologies appear: which REHO unit (and which attribute) each parameter acts on, which
# technology group it belongs to (exclusion / size levers), and the KPI column it shows up in (figures).
PARAM_UNITS = {
    'battery_capex': {'unit': 'Battery_district', 'attr': 'Cost_inv2', 'group': 'battery', 'kpi': 'Battery_district'},
    'rsoc_capex': {'unit': 'rSOC_district', 'attr': 'Cost_inv2', 'group': 'rsoc', 'kpi': 'rSOC_district'},
    'rsoc_lifetime': {'unit': 'rSOC_district', 'attr': 'lifetime', 'factor': RSOC_KH_TO_YR, 'group': 'rsoc',
                      'kpi': 'rSOC_district'},
    'ch4_tank_capex': {'unit': 'CH4_storage_IP_district', 'attr': 'Cost_inv2', 'group': 'rsoc',
                       'kpi': 'CH4_storage_IP_district'},
    'pv_capex': {'unit': 'PV', 'attr': 'Cost_inv2', 'group': 'pv', 'kpi': 'PV'},
    'hp_capex': {'unit': 'HeatPump_Air', 'attr': 'Cost_inv2', 'group': 'hp', 'kpi': 'HeatPump_Air'},
    'electricity_retail': {'kpi': 'el_import'},
    'electricity_feed_in': {'kpi': 'el_export'},
}
# technology groups: units excluded together, unit whose size is forced, fallback sizes [per 1000 m2 ERA]
GROUPS = {'battery': {'exclude': ['Battery_district'], 'size_unit': 'Battery_district', 'fallback_max': 150},
          'rsoc': {'exclude': gc.RSOC_CHAIN, 'size_unit': 'rSOC_district', 'fallback_max': 15},
          'pv': {'roof_share': [0.50, 0.75]},          # never excluded: base technology
          'hp': {}}                                    # never excluded, no forced size

DEFAULT_SPEC = {'tail': (0.025, 0.975), 'n_lhs': 8, 'lhs_seed': 2026, 'size_fractions': [0.25, 0.50, 0.75, 1.00],
                'mga_eps': [0.1, 0.2, 0.5], 'ss_fractions': [0.25, 0.50, 0.75]}

GENERATOR_CODES = {'anchor': ('G0', 'Anchors: TOTEX optimum and SS maximum'),
                   'tariffs': ('G1', 'TOTEX optimum on the RT x FI grid of the uncertain tariffs'),
                   'mga': ('G2', 'MGA: TOTEX <= TOTEX_opt + eps |TOTEX_opt|, then min / max CAPEX (max SS)'),
                   'ss_target': ('G3', 'Grid import fixed between the TOTEX optimum and the SS maximum'),
                   'exclusion': ('G4', 'TOTEX optimum without a storage acted on by an uncertain parameter'),
                   'sizes': ('G5', 'TOTEX optimum with a forced minimum size or a reduced PV roof share'),
                   'scan': ('G6', 'TOTEX optimum with one uncertain parameter at its P2.5 or P97.5'),
                   'lhs': ('G7', 'TOTEX optimum at a joint Latin-hypercube sample of the uncertain parameters')}
GEN_ORDER = ['anchor', 'scan', 'tariffs', 'lhs', 'exclusion', 'sizes', 'mga', 'ss_target']
REUSABLE = {'anchor': ['totex_opt'], 'exclusion': None, 'sizes': None}     # generated at reference costs + prices


# =====================================================================================================================
# Parameter values
# =====================================================================================================================

def param_values(dists, pid, tail=(0.025, 0.975)):
    """(low, median, high) of a parameter: fitted quantiles clipped to the literature limits used by the MC."""
    d = dists[pid]
    clip = lambda v: float(np.clip(v, d['p_lower'], d['p_upper']))
    return clip(d['rv'].ppf(tail[0])), clip(d['rv'].median()), clip(d['rv'].ppf(tail[1]))


def tech_at(dists, values):
    """REHO unit overrides {unit: {attr: value}} for {param id: value} (cost / lifetime parameters only)."""
    tech = {}
    for pid, v in values.items():
        m = PARAM_UNITS.get(pid, {})
        if 'unit' in m:
            tech.setdefault(m['unit'], {})[m['attr']] = v * m.get('factor', 1.0)
    return tech


def median_tech(dists):
    """Technology costs at the medians of EVERY cost / lifetime parameter that has a distribution."""
    return tech_at(dists, {p: param_values(dists, p)[1] for p in dists if 'unit' in PARAM_UNITS.get(p, {})})


def _merge(base, over):
    out = copy.deepcopy(base)
    for u, a in over.items():
        out.setdefault(u, {}).update(a)
    return out


# =====================================================================================================================
# Main function
# =====================================================================================================================

def generate_config_unc(district_id, uncertain_params, uncertainty_distributions, n_max='auto', contexts=None, *,
                        out_dir, qb_file=None, qbuildings_data=None, buildings=None, seed=2026, weather=None,
                        reference_context='baseline', spec=None, selection=None, reho_settings=None,
                        postprocess_dir=None, dry_run=False):
    """Diverse configurations for one district, generated from the uncertain parameters.

    uncertain_params : list of parameter ids, e.g. ['pv_capex', 'hp_capex', 'electricity_retail',
        'electricity_feed_in'] or ['battery_capex', 'rsoc_capex', 'rsoc_lifetime', 'ch4_tank_capex',
        'electricity_retail', 'electricity_feed_in'].
    uncertainty_distributions : esd.build_distribution_dict(esd.load_parameters(xlsx), percentiles=(0.025, 0.975)).
    spec : overrides of DEFAULT_SPEC (tail percentiles, n_lhs, size fractions, MGA eps, SS fractions).
    dry_run : True -> only print the planned runs (no REHO).
    Other arguments as generate_config.generate_config().

    Returns the same dict as generate_config() ('cluster_table', 'files', 'summary_df', 'selection', 'legend',
    'figures', 'uncertain_var_columns', 'get_results_kwargs') plus 'plan' (lever runs) and 'parameter_values'.
    """
    unknown = [p for p in uncertain_params if p not in PARAM_UNITS]
    missing = [p for p in uncertain_params if p not in uncertainty_distributions]
    if unknown or missing:
        raise ValueError(f'not in PARAM_UNITS: {unknown}; no distribution: {missing}')
    sp = {**DEFAULT_SPEC, **(spec or {})}
    contexts = contexts or gc.DEFAULT_CONTEXTS
    tariffs_uncertain = any(p in TARIFFS for p in uncertain_params)
    if not tariffs_uncertain:                      # same prices everywhere -> the dispatch cannot change
        contexts = {reference_context: contexts[reference_context]}
    sel_cfg = {**gc.DEFAULT_SELECTION, **(selection or {})}
    cfg = {**gc.DEFAULT_REHO, **(reho_settings or {})}
    if weather:
        cfg['cluster'] = weather
    tech = median_tech(uncertainty_distributions)
    pvals = pd.DataFrame({p: dict(zip(['P_low', 'median', 'P_high'], param_values(uncertainty_distributions, p,
                                                                                   sp['tail'])))
                          for p in uncertain_params}).T
    print('uncertain parameters (low / median / high):\n', pvals.round(4).to_string())
    print('technology costs at the medians:', tech)

    plan = lever_plan(uncertain_params, uncertainty_distributions, sp, contexts[reference_context], tariffs_uncertain)
    n_size = sum(len(sp['size_fractions']) if 'size_unit' in GROUPS[g] else len(GROUPS[g].get('roof_share', []))
                 for g in _size_groups(uncertain_params))
    print(f'planned generation runs: {sum(len(v) for v in plan.values()) + n_size}',
          {**{k: len(v) for k, v in plan.items()}, 'sizes': n_size})
    if dry_run:
        return {'plan': plan, 'parameter_values': pvals, 'contexts': contexts, 'tech': tech}
    os.makedirs(os.path.join(out_dir, 'figures'), exist_ok=True)
    qbd = gc.load_buildings(district_id, qb_file, qbuildings_data, buildings, seed)
    ctx = gc.District(district_id, qbd, out_dir, contexts[reference_context], tech, cfg)
    gc.check_settings(out_dir, district_id, qbd, cfg, tech, ctx.ref)
    _check_unc_settings(out_dir, uncertain_params, sp)
    out = {'plan': plan, 'parameter_values': pvals}

    # 1. generate (REHO)
    generate_pool_unc(ctx, plan, uncertain_params, sp, tariffs_uncertain)
    # 2. evaluate with fix_units at the reference context and median costs (REHO)
    pool = evaluate_pool_unc(ctx)
    T = pool_table_unc(pool['results'], ctx.era, pool['meta'])
    failed = {k: m['error'] for k, m in pool['meta'].items() if 'error' in m}
    if failed:
        print(f'WARNING: {len(failed)} designs could not be evaluated and are left out:', failed)
    # 3. select (no REHO)
    features = sel_cfg['kpis'] + sel_cfg['capacities']
    sel = gc.select_configurations(T, features, n_max=n_max, cap_features=sel_cfg['kpis'],
                                   **{k: sel_cfg[k] for k in ('dup_tol', 'n_bands', 'min_range', 'max_ks', 'n_min')})
    ctx.dump('selection', sel)
    out['selection'] = sel
    out['pool_table'] = T
    out['cluster_table'] = gc.cluster_table(T.loc[sel['selected']])
    out['legend'] = pd.DataFrame([{'generator': g, 'meaning': m} for g, m in GENERATOR_CODES.values()]).set_index('generator')
    # 4. contexts (REHO)
    out['files'] = ctx.run_contexts(pool['results'], T.loc[sel['selected']], contexts)
    # 5. summary + figures (no REHO)
    out['summary_df'], out['get_results_kwargs'] = gc.summarize(ctx, out['files'], T, postprocess_dir)
    link = {p: PARAM_UNITS[p]['kpi'] for p in uncertain_params}
    out['uncertain_var_columns'] = {p: f'{k}_kpi' for p, k in link.items()}
    out['figures'] = gc.make_figures(ctx, out['summary_df'], link, reference_context)
    return out


def _check_unc_settings(out_dir, uncertain_params, sp):
    f = os.path.join(out_dir, 'unc_settings.pickle')
    now = {'uncertain_params': sorted(uncertain_params), 'spec': sp}
    if os.path.exists(f):
        if pickle.load(open(f, 'rb')) != now:
            raise ValueError(f'{out_dir} was made with other uncertain parameters / spec; use a new out_dir')
    else:
        with open(f, 'wb') as fh:
            pickle.dump(now, fh)


# =====================================================================================================================
# Step 1: lever plan and generation
# =====================================================================================================================

def _size_groups(uncertain_params):
    return list(dict.fromkeys(PARAM_UNITS[p]['group'] for p in uncertain_params if 'group' in PARAM_UNITS[p]))


def lever_plan(uncertain_params, dists, sp, ref, tariffs_uncertain):
    """{generator: {key: run kwargs}} for every lever that does not depend on earlier results."""
    costs = [p for p in uncertain_params if p not in TARIFFS]
    tars = [p for p in uncertain_params if p in TARIFFS]
    plan = {g: {} for g in GEN_ORDER}
    plan['anchor']['totex_opt'] = {'objective': 'TOTEX'}
    if tariffs_uncertain:
        plan['anchor']['ss_max'] = {'objective': 'ss'}
    for p in costs:                                                          # G6 one-at-a-time scan
        lo, _, hi = param_values(dists, p, sp['tail'])
        for lab, v in (('low', lo), ('high', hi)):
            plan['scan'][f'{p}_{lab}'] = {'tech': tech_at(dists, {p: v}), 'values': {p: v}}
    if tars:                                                                 # G1 tariff grid
        grid = {t: (param_values(dists, t, sp['tail']) if t in tars else (ref[TARIFFS[t]],))
                for t in TARIFFS}
        for rt in dict.fromkeys(grid['electricity_retail']):
            for fi in dict.fromkeys(grid['electricity_feed_in']):
                if (round(rt, 6), round(fi, 6)) != (round(ref['RT'], 6), round(ref['FI'], 6)):
                    plan['tariffs'][f'RT{rt:.4f}_FI{fi:.4f}'] = {'rt': rt, 'fi': fi}
    if sp['n_lhs']:                                                          # G7 joint LHS
        u = qmc.LatinHypercube(d=len(uncertain_params), seed=sp['lhs_seed']).random(sp['n_lhs'])
        q = sp['tail'][0] + (sp['tail'][1] - sp['tail'][0]) * u
        for i in range(sp['n_lhs']):
            vals = {p: float(np.clip(dists[p]['rv'].ppf(q[i, j]), dists[p]['p_lower'], dists[p]['p_upper']))
                    for j, p in enumerate(uncertain_params)}
            plan['lhs'][f'lhs_{i + 1:02d}'] = {'tech': tech_at(dists, vals), 'values': vals,
                                              'rt': vals.get('electricity_retail'),
                                              'fi': vals.get('electricity_feed_in')}
    for g in _size_groups(uncertain_params):                                 # G4 exclusion (storage only)
        if 'exclude' in GROUPS[g]:
            plan['exclusion'][f'no_{g}'] = {'exclude': GROUPS[g]['exclude']}
    for e in sp['mga_eps']:                                                  # G2 MGA
        for o in ['CAPEX_min', 'CAPEX_max'] + (['SS_max'] if tariffs_uncertain else []):
            plan['mga'][f'eps{e:g}_{o}'] = {'eps': e, 'objective': o}
    if tariffs_uncertain:                                                    # G3 SS target
        for f in sp['ss_fractions']:
            plan['ss_target'][f'ss_{int(100 * f)}'] = {'fraction': f}
    return plan


def _make(ctx, name, objective, tech=None, **kw):
    """make_reho with temporary technology costs (restored afterwards)."""
    keep = ctx.tech
    try:
        if tech:
            ctx.tech = _merge(keep, tech)
        return ctx.make_reho(name, objective, **kw)
    finally:
        ctx.tech = keep


def _run(ctx, gen, key, objective, info, tech=None, **kw):
    st = f'pool_{gen}'
    if key in ctx.load(st)['results']:
        return
    name = f'{gen}_{key}'
    ctx.solve(st, key, _make(ctx, name, objective, tech=tech, **kw), name, {'lever': gen, **info})


def generate_pool_unc(ctx, plan, uncertain_params, sp, tariffs_uncertain):
    ss_obj = ctx.cfg['ss_objective']
    # G0 anchors
    _run(ctx, 'anchor', 'totex_opt', 'TOTEX', {})
    if 'ss_max' in plan['anchor']:
        _run(ctx, 'anchor', 'ss_max', ss_obj, {}, ss_mode=True)
    anchors = ctx.load('pool_anchor')
    if 'totex_opt' not in anchors['results']:
        raise RuntimeError(f"TOTEX optimum failed, nothing else can be generated: {anchors['meta']}")
    # G6 scan, G1 tariffs, G7 LHS
    for key, r in plan['scan'].items():
        _run(ctx, 'scan', key, 'TOTEX', {'values': r['values']}, tech=r['tech'])
    for key, r in plan['tariffs'].items():
        _run(ctx, 'tariffs', key, 'TOTEX', {'RT': r['rt'], 'FI': r['fi']}, rt=r['rt'], fi=r['fi'])
    for key, r in plan['lhs'].items():
        _run(ctx, 'lhs', key, 'TOTEX', {'values': r['values']}, tech=r['tech'], rt=r['rt'], fi=r['fi'])
    # G4 exclusion
    for key, r in plan['exclusion'].items():
        _run(ctx, 'exclusion', key, 'TOTEX', {'exclude': r['exclude']}, exclude=r['exclude'])
    # G5 sizes: fractions of the largest size seen so far (absolute, whole district)
    seen = [r for g in ('anchor', 'scan', 'tariffs', 'lhs') for r in ctx.load(f'pool_{g}')['results'].values()]
    for g in _size_groups(uncertain_params):
        G = GROUPS[g]
        if 'size_unit' in G:
            u = G['size_unit']
            smax = max([float(gc.sizes(r).get(u, 0.0)) for r in seen] + [0.0])
            if smax <= gc.SIZE_TOL:
                smax = G['fallback_max'] * ctx.era / 1000
                print(f'{u} never installed in the scan runs: size sweep up to the fallback {smax:.1f}')
            for f in sp['size_fractions']:
                key = f'{g}_{int(100 * f)}pct'
                _run(ctx, 'sizes', key, 'TOTEX', {'unit': u, 'Fmin': f * smax, 'share_of_max': f},
                     enforce=[u], fmin={u: f * smax})
        for f in G.get('roof_share', []):
            _run(ctx, 'sizes', f'roof_{int(100 * f)}', 'TOTEX', {'roof_share': f}, roof_share=f)
    # G2 MGA (same construction as generate_config)
    ref = anchors['results']['totex_opt']
    p = ref['df_Performance'].loc['Network']
    totex_opt = (p['Costs_inv'] + p['Costs_op']) / ctx.era
    slack = abs(totex_opt)
    obj = {'CAPEX_min': 'CAPEX', 'CAPEX_max': 'OPEX', 'SS_max': ss_obj}
    todo = [(k, r) for k, r in plan['mga'].items() if k not in ctx.load('pool_mga')['results']]
    if todo:
        reho = ctx.make_reho('mga_ref', 'TOTEX', ss_mode=True)
        reho.single_optimization()
        for key, r in todo:
            name = f'mga_{key}'
            reho.scenario.update(name=name, Objective=obj[r['objective']],
                                 EMOO={'EMOO_grid': 0, 'EMOO_TOTEX': totex_opt + r['eps'] * slack})
            ctx.solve('pool_mga', key, reho, name, {'lever': 'mga', 'eps_share': r['eps'], 'objective': r['objective']})
    # G3 SS target (same construction as generate_config)
    if plan['ss_target'] and 'ss_max' in ctx.load('pool_anchor')['results']:
        ssm = ctx.load('pool_anchor')['results']['ss_max']
        imp = lambda r: 1000 * r['df_Annuals'].xs('Network', level='Hub').loc['Electricity', 'Supply_MWh']
        f_el = ctx.build_inputs({'exclude_units': [], 'enforce_units': []}, **ctx._p())[0]['Electricity']['GWP_supply_cst']
        for key, r in plan['ss_target'].items():
            target = imp(ref) + r['fraction'] * (imp(ssm) - imp(ref))
            _run(ctx, 'ss_target', key, 'TOTEX', {'import_target_MWh': target / 1000}, ss_mode=True,
                 zero_unit_gwp=True, emoo={'EMOO_GWP': f_el * target / ctx.era})


# =====================================================================================================================
# Step 2: evaluation at the reference context and median costs
# =====================================================================================================================

def evaluate_pool_unc(ctx):
    """Every generated design re-run with fix_units, TOTEX objective, reference prices, median costs. Designs made
    with exactly these inputs (TOTEX optimum, exclusion, forced sizes) are copied (reuse_identical_runs); roof-share
    runs are re-solved (their df_Buildings has the reduced roof area)."""
    reuse = ctx.cfg.get('reuse_identical_runs', False)
    done = set(ctx.load('pool_eval')['results'])
    for gen in GEN_ORDER:
        for key, res in ctx.load(f'pool_{gen}')['results'].items():
            k = (gen, key)
            if k in done:
                continue
            same = gen in REUSABLE and (REUSABLE[gen] is None or key in REUSABLE[gen]) and not key.startswith('roof_')
            if reuse and same:
                d = ctx.load('pool_eval')
                d['results'][k] = res
                d['meta'][k] = {'lever': gen, 'design': key, 'reused': 'generation run'}
                ctx.dump('pool_eval', d)
                print('pool_eval', k, 'reused from the generation run (no REHO run)')
            else:
                name = f'eval_{gen}_{key}'
                ctx.solve('pool_eval', k, ctx.make_reho(name, 'TOTEX', fix=gc.fix_table(res)), name,
                          {'lever': gen, 'design': key})
    return ctx.load('pool_eval')


def design_codes_unc(keys):
    """{(generator, key): (code, description)} in GEN_ORDER, then key order (stable for the same inputs)."""
    out, count = {}, {}
    for gen in GEN_ORDER:
        for k in [k for k in keys if k[0] == gen]:
            g = GENERATOR_CODES[gen][0]
            count[g] = count.get(g, 0) + 1
            out[k] = (f'{g}-{count[g]:02d}', f'{gen}: {k[1]}')
    return out


def pool_table_unc(results, era, meta=None):
    """One row per evaluated design (index = design code), same columns as generate_config.pool_table()."""
    anchor = ('anchor', 'totex_opt')
    if anchor not in results:
        raise RuntimeError('the TOTEX optimum could not be evaluated: check the errors printed during generation.')
    keys = [k for gen in GEN_ORDER for k in results if k[0] == gen]
    codes = design_codes_unc(keys)
    T = pd.DataFrame.from_dict({k: gc.kpis(results[k], era) for k in keys}, orient='index')
    T.index = pd.Index(keys, tupleize_cols=False)
    T['key'] = pd.Series(keys, index=T.index, dtype=object)
    T['description'] = [codes[k][1] for k in keys]
    T[['tech_set', 'tech_short']] = T.apply(lambda r: pd.Series(gc.tech_set(r)), axis=1)
    T['dTOTEX'] = T['TOTEX'] - T.loc[[anchor], 'TOTEX'].iloc[0]
    T['is_anchor'] = [k == anchor for k in keys]
    T.index = [codes[k][0] for k in keys]
    assert T.index.is_unique
    return T.loc[sorted(T.index)]
