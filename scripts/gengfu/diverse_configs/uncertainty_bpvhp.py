"""
uncertainty_bpvhp.py -- "Battery + PV + HP" uncertainty case (2026-12-02)
==========================================================================

Copies / wrappers of the Monte-Carlo pipeline for the case where only the Battery, PV and heat-pump costs (and the
two electricity tariffs) are uncertain; rSOC CAPEX, rSOC lifetime and CH4 tank CAPEX are switched off in
scripts/uncertainty/energy_storage_parameters.xlsx ("Active in Monte Carlo" = No).

The ORIGINAL functions are NOT modified (energy_storage_distributions.py, uncertainty_postprocess.py,
generate_config.py, challenge_configurations.py, price_robust_blend.py). Everything that differs lives here:

  load_distributions()   esd.load_parameters + esd.build_distribution_dict, plus the 'active' flag of each sheet
  freeze_inactive()      inactive parameters -> clip bounds [median, median]: every draw = median, i.e. exactly what
                         sample_uncertainty_draws(sweep_params=...) does for a non-swept parameter
  mc_registry()          supervisor registry + daily battery + PV + heat pump
  add_pv_hp_columns()    PV / HP size, CAPEX and FIXED cost per design read from the REHO pickles; Cost_inv1 of these
                         building units is paid once PER BUILDING that installs the unit (the registry has one cinv1
                         per technology, so it is set to n_buildings x Cost_inv1 here); CAPEX_fixed reduced accordingly
  challenge_bpvhp()      challenge_configurations_under_uncertainty() with the three items above
  blend_bpvhp()          blend_under_price_uncertainty() with the three items above

Usage in the notebook (after generate_config(), whose out['summary_df'] is reused, no new REHO run):

    import uncertainty_bpvhp as ub
    DISTS_B = ub.load_distributions(os.path.join(UNCERTAINTY_DIR, 'energy_storage_parameters.xlsx'),
                                    uncertainty_dir=UNCERTAINTY_DIR)
    CH_B = ub.challenge_bpvhp(DISTS_B, out['summary_df'], results_dir=OUT_DIR, n_runs=1000, seed=42,
                              operation='baseline', initial_operation='baseline', postprocess_dir=SCRIPTS_DIR)

Outputs go to <results_dir>/BatPVHP/ (never over the earlier challenge results).
"""

import copy
import os
import pickle
import re
import sys

import numpy as np
import pandas as pd

ALIASES = {'normal': 'normal', 'log-normal': 'lognormal', 'lognormal': 'lognormal', 'log normal': 'lognormal',
           'uniform': 'uniform', 'triangular': 'triangular'}
ACTIVE_KEY = 'active in monte carlo'
SUBDIR = 'BatPVHP'
SIZE_TOL = 1e-3

# REHO 2.2.0 building_units.csv (site-packages): PV 10 000 CHF + 1 300 CHF/kWp, HeatPump_Air 33 750 CHF + 1 900 CHF/kWth,
# both 25 yr. Cost_inv1 here is PER BUILDING (add_pv_hp_columns multiplies it by the number of buildings with the unit).
PV_REGISTRY_ENTRY = {'unit_pattern': 'PV', 'size_metric': 'PV_size', 'capex_metric': 'PV_CAPEX',
                     'cinv1_key': 'PV_cinv1', 'cinv1_default': 10000, 'cinv2_role': 'pv_capex', 'lifetime': 25.0}
HP_REGISTRY_ENTRY = {'unit_pattern': 'HeatPump_Air', 'size_metric': 'HP_size', 'capex_metric': 'HP_CAPEX',
                     'cinv1_key': 'HP_cinv1', 'cinv1_default': 33750, 'cinv2_role': 'hp_capex', 'lifetime': 25.0}
PER_BUILDING = {'pv': PV_REGISTRY_ENTRY, 'heatpump': HP_REGISTRY_ENTRY}


# ---------------------------------------------------------------------------------------------------------------------
# 1. distributions + 'Active in Monte Carlo' flag
# ---------------------------------------------------------------------------------------------------------------------

def read_active_flags(xlsx_path):
    """{parameter id: bool} from the 'Active in Monte Carlo (Yes/No)' row of every sheet (missing row -> True).
    Parameter id built exactly like esd.load_parameters (lower-case sheet name, non-alphanumerics -> '_')."""
    flags = {}
    for sheet, df in pd.read_excel(xlsx_path, sheet_name=None, header=None).items():
        pid = re.sub(r'[^a-z0-9]+', '_', sheet.lower()).strip('_')
        flags[pid] = True
        for _, row in df.iterrows():
            if ACTIVE_KEY in str(row.iloc[0]).lower():
                flags[pid] = str(row.iloc[1]).strip().lower() not in ('no', 'false', '0', 'off')
    return flags


def load_distributions(xlsx_path, uncertainty_dir=None, aliases=ALIASES, percentiles=(0.025, 0.975)):
    """Same as esd.build_distribution_dict(esd.load_parameters(...)) + key 'active' in every entry."""
    if uncertainty_dir:
        sys.path.insert(0, uncertainty_dir)
    import energy_storage_distributions as esd
    dists = esd.build_distribution_dict(esd.load_parameters(xlsx_path, aliases), percentiles=percentiles)
    flags = read_active_flags(xlsx_path)
    for k, d in dists.items():
        d['active'] = flags.get(k, True)
    return dists


def freeze_inactive(dists):
    """Copy of dists where every inactive parameter is clipped to [median, median] -> all draws = its median."""
    out = {}
    for k, d in dists.items():
        d = dict(d)
        if not d.get('active', True):
            med = float(np.clip(d['rv'].median(), d['p_lower'], d['p_upper']))
            d['p_lower'] = d['p_upper'] = med
        out[k] = d
    return out


def describe(dists):
    """Table of the distributions actually used (active flag, median, 95 % interval, clip bounds)."""
    return pd.DataFrame({k: {'active': d.get('active', True), 'distribution': d['distribution'], 'unit': d['unit'],
                             'median': d['median'], 'ci_lower': d['ci_lower'], 'ci_upper': d['ci_upper'],
                             'p_lower': d['p_lower'], 'p_upper': d['p_upper']} for k, d in dists.items()}).T


# ---------------------------------------------------------------------------------------------------------------------
# 2. registry + per-building fixed cost
# ---------------------------------------------------------------------------------------------------------------------

def mc_registry(default_registry, battery_daily_entry):
    """Supervisor's default registry + daily battery + PV + heat pump."""
    reg = copy.deepcopy(default_registry)
    return {**reg, 'battery_daily': copy.deepcopy(battery_daily_entry),
            **{k: copy.deepcopy(v) for k, v in PER_BUILDING.items()}}


def _unit_metrics(df_unit, spec):
    mask = df_unit.index.to_series().astype(str).str.contains(spec['unit_pattern'])
    u = df_unit.loc[mask]
    n = int((u['Units_Mult'] > SIZE_TOL).sum())
    return {spec['size_metric']: u['Units_Mult'].sum(),
            spec['capex_metric']: u['Costs_Unit_inv'].sum() + u['Costs_Unit_rep'].sum(),
            spec['cinv1_key']: spec['cinv1_default'] * n}


def add_pv_hp_columns(summary_df, results_dir):
    """Copy of summary_df (generate_config output) + PV / HP columns read from the REHO pickles in results_dir.
    Row file name = 'scenario' column up to '__' (get_results naming). CAPEX_fixed loses the PV and HP CAPEX, which now
    are perturbed."""
    df = summary_df.copy()
    rows = {}
    for idx, scen in df['scenario'].items():
        f = str(scen).split('__')[0]
        with open(os.path.join(results_dir, f + '.pickle'), 'rb') as fh:
            res = pickle.load(fh)[f][0]
        m = {}
        for spec in PER_BUILDING.values():
            m.update(_unit_metrics(res['df_Unit'], spec))
        rows[idx] = m
    add = pd.DataFrame.from_dict(rows, orient='index')
    add.index = df.index
    for c in add.columns:
        df[c] = add[c]
    df['CAPEX_fixed'] = df['CAPEX_fixed'] - df['PV_CAPEX'] - df['HP_CAPEX']
    return df


def check_median_consistency(configurations, registry, dists, project_lifetime=25, interest_rate=0.02,
                             postprocess_dir=None):
    """|annualized_capex(median cost) - REHO CAPEX| per design and technology (CHF/yr). Should be ~0 for PV / HP / battery,
    i.e. the Monte-Carlo median reproduces the deterministic CAPEX of each design."""
    if postprocess_dir:
        sys.path.insert(0, postprocess_dir)
    from uncertainty_postprocess import annualized_capex
    out = {}
    for idx, row in configurations.iterrows():
        r = {}
        for tech, spec in registry.items():
            med = np.array([dists[spec['cinv2_role']]['median']])
            life = spec['lifetime'] if not isinstance(spec['lifetime'], str) else None
            if life is None or row[spec['size_metric']] <= SIZE_TOL:
                continue
            cap = annualized_capex(row[spec['cinv1_key']], med, row[spec['size_metric']], np.array([life]),
                                   project_lifetime, interest_rate)[0]
            r[tech] = cap - row[spec['capex_metric']]
        out[idx] = r
    return pd.DataFrame.from_dict(out, orient='index')


# ---------------------------------------------------------------------------------------------------------------------
# 3. wrappers around the unchanged step-2 functions
# ---------------------------------------------------------------------------------------------------------------------

def _prepare(dists, configurations, results_dir, postprocess_dir):
    if postprocess_dir:
        sys.path.insert(0, postprocess_dir)
    from uncertainty_postprocess import DEFAULT_TECH_REGISTRY
    from generate_config import BATTERY_DAILY_REGISTRY_ENTRY
    registry = mc_registry(DEFAULT_TECH_REGISTRY, BATTERY_DAILY_REGISTRY_ENTRY)
    return freeze_inactive(dists), add_pv_hp_columns(configurations, results_dir), registry


def challenge_bpvhp(dists, configurations, results_dir, *, out_dir=None, postprocess_dir=None, **kwargs):
    """challenge_configurations_under_uncertainty() for the Battery + PV + HP case. kwargs are passed unchanged
    (n_runs, seed, operation, initial_operation, corr_factor). Results in <results_dir>/BatPVHP/ by default."""
    import challenge_configurations as cc
    d, cfg, registry = _prepare(dists, configurations, results_dir, postprocess_dir)
    out = cc.challenge_configurations_under_uncertainty(d, cfg, tech_registry=registry,
                                                        out_dir=out_dir or os.path.join(results_dir, SUBDIR),
                                                        postprocess_dir=postprocess_dir, **kwargs)
    out['configurations_bpvhp'] = cfg
    out['distributions_used'] = describe(dists)
    return out


def blend_bpvhp(dists, configurations, results_dir, *, out_dir=None, postprocess_dir=None, **kwargs):
    """blend_under_price_uncertainty() (tariffs only) for the Battery + PV + HP case."""
    import price_robust_blend as prb
    d, cfg, registry = _prepare(dists, configurations, results_dir, postprocess_dir)
    return prb.blend_under_price_uncertainty(d, cfg, tech_registry=registry,
                                             out_dir=out_dir or os.path.join(results_dir, SUBDIR),
                                             postprocess_dir=postprocess_dir, **kwargs)
