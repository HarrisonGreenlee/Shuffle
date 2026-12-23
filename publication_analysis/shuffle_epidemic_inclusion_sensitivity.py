#!/usr/bin/env python3
"""Shuffle / REPLAY: all-valid vs post-initialization-exposure-conditioned analysis.

Inputs (unchanged):
  ROOT/2000_NHSN_sequences.csv
  ROOT/generated/<Shuffle scenario name>/<0..49>.csv

Each source CSV has time,simulation_id,exposed,infectious and normally two
initialization records at the first timestamp. This program NEVER writes to
those directories and NEVER runs REPLAY. It produces aggregated outputs only.

Each simulation uses RAW REPLAY infectious prevalence:
  * verify the initial exposed-seed record before deduplication
  * keep LAST record at duplicated initialization timestamp
  * DO NOT subtract the initially infected cohort from infectious counts
  * DO NOT mask the first new post-initialization exposure observation

Main comparison:
  ALL = all complete, well-formed runs (including no-onward-exposure runs)
  CONDITIONAL = subset with any new exposure after initialization.

Each run -> peak and day-60 infectious. Each network -> median over runs.
Each rule -> median and IQR across its 50 network summaries (NEVER pool
simulation outcomes across networks). Empirical references are group-specific.

This v2 analysis does not perform seed-offset subtraction or onset masking.
It is intentionally separate from v1 and has a new cache identity/output path.

Usage:
  py .\\shuffle_epidemic_inclusion_sensitivity.py --root .\\NHSN_unit_dataset

To validate on a shorter 30-day REPLAY file, use --steps 183 --day 30
(defaults for the published experiment are --steps 366 --day 60).
"""
from __future__ import annotations

import argparse
import hashlib
from io import StringIO
import json
import re
import warnings
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

SCENARIOS = [
    'Unconstrained Shuffle', 'Same Year', 'Month', 'DRG',
    'Weekday + Time of Day', 'Year + Month',
    'DRG + Weekday + Time of Day', 'Year + Month + DRG',
    'Year + Month + Weekday + Time of Day',
    'Year + Month + Weekday + Time of Day + DRG',
]
BASELINE = 'Empirical baseline'
GROUPS = ('all', 'conditional')
VERSION = 'inclusion_sensitivity_v2_raw_infectious_keep_onset'


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--root', type=Path, default=Path('NHSN_unit_dataset'))
    p.add_argument('--generated-root', type=Path)
    p.add_argument('--baseline', type=Path)
    p.add_argument('--output-dir', type=Path)
    p.add_argument('--graphs', type=int, default=50)
    p.add_argument('--expected-runs', type=int, default=1000)
    p.add_argument('--start-time', type=int, default=1583020800, help='2020-03-01 00:00:00 UTC')
    p.add_argument('--step-size', type=int, default=14400, help='4 hours, in seconds')
    p.add_argument('--steps', type=int, default=366, help='Number of UNIQUE timestamps, including start')
    p.add_argument('--day', type=float, default=60.0, help='Day used for follow-up infectious count')
    p.add_argument('--min-completeness', type=float, default=0.99, help='Coverage threshold for warnings')
    p.add_argument('--strict', action='store_true', help='Fail if a network has missing/invalid runs or inputs')
    p.add_argument('--no-cache', action='store_true', help='Ignore aggregated per-graph resume cache')
    p.add_argument('--plot', action='store_true', help='Draw diagnostic all/conditional trajectory comparison (not manuscript figures)')
    return p.parse_args()


def slug(s):
    s = re.sub(r'[^A-Za-z0-9_-]+', '_', str(s)).strip('_')
    return s or 'baseline'


def q25(x): return float(pd.Series(x, dtype=float).quantile(.25))
def q75(x): return float(pd.Series(x, dtype=float).quantile(.75))


def summarize(series, name, out):
    values = pd.to_numeric(pd.Series(series), errors='coerce').dropna()
    out[f'{name}_median'] = float(values.median()) if len(values) else np.nan
    out[f'{name}_q25'] = q25(values) if len(values) else np.nan
    out[f'{name}_q75'] = q75(values) if len(values) else np.nan


def signature(path: Path, a):
    s = path.stat()
    return dict(version=VERSION, path=str(path.resolve()), size=s.st_size,
                mtime_ns=s.st_mtime_ns, start_time=a.start_time,
                step_size=a.step_size, steps=a.steps, day=a.day,
                expected_runs=a.expected_runs)


def valid_data(path: Path, a):
    """Validate each of 1000 simulations before conditioning; no imputation."""
    required = ['time', 'simulation_id', 'exposed', 'infectious']
    d = pd.read_csv(path, usecols=lambda c: c in required)
    missing = set(required) - set(d)
    if missing: raise ValueError(f'Missing columns: {sorted(missing)}')
    for col in required:
        d[col] = pd.to_numeric(d[col], errors='coerce')
    ts = a.start_time + np.arange(a.steps, dtype=np.int64) * a.step_size
    id_ok = d.simulation_id.notna() & (d.simulation_id >= 0) & (d.simulation_id < a.expected_runs) & (d.simulation_id == np.floor(d.simulation_id))
    ignored_id_rows = int((~id_ok).sum())
    d = d.loc[id_ok].copy()
    d.simulation_id = d.simulation_id.astype('int64')
    all_ids = pd.Index(np.arange(a.expected_runs), name='simulation_id')
    # Record invalidity even if a run also has valid rows.
    row_bad = (d[required].isna().any(axis=1) |
               (d.exposed < 0) | (d.infectious < 0) | (~d.time.isin(ts)))
    invalid_id = set(d.loc[row_bad, 'simulation_id'].unique())
    d = d.loc[~row_bad].copy()
    d.sort_values(['simulation_id', 'time'], kind='stable', inplace=True)
    duplicate_nonstart = d.duplicated(['simulation_id', 'time'], keep=False) & (d.time != a.start_time)
    invalid_id |= set(d.loc[duplicate_nonstart, 'simulation_id'].unique())
    init = d.loc[d.time == a.start_time].copy()
    init_counts = init.groupby('simulation_id').size().reindex(all_ids, fill_value=0)
    invalid_init = set(init_counts.index[init_counts != 2])
    # The first row is the seeding exposed record; after dedup we keep the second.
    init_first = init.drop_duplicates('simulation_id', keep='first').set_index('simulation_id')
    init_last = init.drop_duplicates('simulation_id', keep='last').set_index('simulation_id')
    missing_seed = set(init_first.index[~init_first.exposed.gt(0)])
    # Require the second initialization record to have zero exposed as in REPLAY.
    bad_init_final = set(init_last.index[~init_last.exposed.eq(0)])
    d_unique = d.drop_duplicates(['simulation_id', 'time'], keep='last')
    n_times = d_unique.groupby('simulation_id').time.nunique().reindex(all_ids, fill_value=0)
    incomplete = set(n_times.index[n_times != a.steps])
    reasons = {
        'missing_or_incomplete_timeline': incomplete,
        'invalid_measurements_or_timestamps': invalid_id,
        'unexpected_duplicate_noninitial': set(d.loc[duplicate_nonstart, 'simulation_id'].unique()),
        'initialization_not_two_records': invalid_init,
        'no_valid_positive_initial_seed': missing_seed,
        'nonzero_exposed_in_final_initial_record': bad_init_final,
    }
    bad = set().union(*reasons.values())
    good = sorted(set(all_ids) - bad)
    if not good: raise ValueError(f'No complete valid runs in {path.name}; rejection counts: ' + str({k:len(v) for k,v in reasons.items()}))
    g = d_unique[d_unique.simulation_id.isin(good)]
    exp = g.pivot(index='simulation_id', columns='time', values='exposed').reindex(index=good, columns=ts)
    inf = g.pivot(index='simulation_id', columns='time', values='infectious').reindex(index=good, columns=ts)
    if exp.isna().any().any() or inf.isna().any().any(): raise ValueError('Internal error: validated runs lack timepoints')
    seeds = init_first.loc[good, 'exposed'].to_numpy(dtype=float)
    raw = inf.to_numpy(dtype=float)
    exposure = exp.to_numpy(dtype=float)
    onward = (exposure > 0).any(axis=1)
    # v2: raw infectious counts, including the five initial infectious patients.
    # The first post-initialization exposure observation is retained.
    days = (ts - a.start_time) / 86400.0
    day_idx = int(np.argmin(np.abs(days - a.day)))
    if not np.isclose(days[day_idx], a.day, atol=1e-8):
        raise ValueError(f'Configured day {a.day} is absent from timeline; nearest is {days[day_idx]:g}. Use --steps and --day matching your original outputs.')
    # The seed count is retained as a validation/diagnostic only, not subtracted.
    summary = {
        'n_expected': a.expected_runs,
        'n_valid': len(good),
        'n_conditioned': int(onward.sum()),
        'n_no_onward_exposure': int((~onward).sum()),
        'retained_pct_of_valid': 100.0 * onward.mean(),
        'retained_pct_of_expected': 100.0 * onward.sum() / a.expected_runs,
        'valid_pct_of_expected': 100.0 * len(good) / a.expected_runs,
        'median_initial_seed_count': float(np.median(seeds)),
        'n_noninteger_or_out_of_range_id_rows_ignored': ignored_id_rows,
        'day_measurement': float(days[day_idx]),
    }
    for key, value in reasons.items(): summary['n_rejected_' + key] = len(value)
    # Work at simulation level FIRST, then median within network. No pooling.
    run_rows = []
    trajectories = []
    for cohort, mask in (('all', np.ones(len(good), dtype=bool)), ('conditional', onward)):
        x = raw[mask]
        ids = np.asarray(good, dtype=int)[mask]
        if not len(ids):
            summary[f'n_{cohort}_analyzed'] = 0
            summary[f'peak_{cohort}'] = np.nan
            summary[f'day60_{cohort}'] = np.nan
            for ti, day in enumerate(days):
                trajectories.append({'cohort': cohort, 'day': float(day), 'n_valid_at_day': 0, 'median_infectious': np.nan, 'q25_infectious': np.nan, 'q75_infectious': np.nan})
            continue
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', RuntimeWarning)
            peaks = np.nanmax(x, axis=1)
        day60 = x[:, day_idx]
        summary[f'n_{cohort}_analyzed'] = len(ids)
        summary[f'peak_{cohort}'] = float(np.nanmedian(peaks))
        summary[f'day60_{cohort}'] = float(np.nanmedian(day60))
        for j, simid in enumerate(ids):
            run_rows.append((cohort, int(simid), float(peaks[j]), float(day60[j]), int(onward[mask][j])))
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', RuntimeWarning)
            q = np.nanpercentile(x, [25, 50, 75], axis=0)
        n_at = np.isfinite(x).sum(axis=0)
        for ti, day in enumerate(days):
            trajectories.append({'cohort': cohort, 'day': float(day), 'n_valid_at_day': int(n_at[ti]),
                                 'median_infectious': float(q[1, ti]), 'q25_infectious': float(q[0, ti]), 'q75_infectious': float(q[2, ti])})
    return summary, pd.DataFrame(trajectories), pd.DataFrame(run_rows, columns=['cohort','simulation_id','peak_infectious','day60_infectious','has_onward_exposure'])


def get_result(path, scenario, graph, a, out):
    sig = signature(path, a)
    key = hashlib.sha256(json.dumps(sig, sort_keys=True).encode()).hexdigest()
    cache = out / '_resume_cache' / slug(scenario) / f'{graph}.npz'
    if cache.exists() and not a.no_cache:
        try:
            with np.load(cache, allow_pickle=False) as z:
                if str(z['key'].item()) == key:
                    summary = json.loads(str(z['summary'].item()))
                    trajectory = pd.read_json(StringIO(str(z['trajectory'].item())), orient='records')
                    return summary, trajectory, True
        except Exception:
            pass
    summary, trajectory, _ = valid_data(path, a)
    cache.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(cache, key=key, summary=json.dumps(summary),
                        trajectory=trajectory.to_json(orient='records', double_precision=12))
    return summary, trajectory, False


def pct(synthetic, empirical):
    if pd.isna(synthetic) or pd.isna(empirical) or empirical == 0: return (np.nan, np.nan)
    signed = 100.0 * (synthetic - empirical) / empirical
    return (signed, abs(signed))


def main():
    a = parse_args()
    root = a.root
    gen = a.generated_root or root / 'generated'
    out = a.output_dir or gen / 'paper_extension' / 'epidemic_inclusion_sensitivity_v2'
    out.mkdir(parents=True, exist_ok=True)
    if a.steps < 2 or a.expected_runs < 1 or a.graphs < 1 or a.step_size <= 0:
        raise ValueError('Invalid expected-runs/steps/graphs/step-size')
    if a.day < 0 or a.day > (a.steps - 1) * a.step_size / 86400.0:
        raise ValueError('Day requested is not covered by configured simulation timeline')
    baseline = a.baseline or root / '2000_NHSN_sequences.csv'
    jobs = [(BASELINE, 'empirical', baseline)] + [
        (name, str(i), gen / name / f'{i}.csv')
        for name in SCENARIOS for i in range(a.graphs)]
    summaries, trajectories, status = [], [], []
    for k, (scenario, graph, path) in enumerate(jobs, 1):
        if not path.exists():
            msg = f'[MISSING] {scenario} graph={graph}: {path}'
            print(msg, flush=True)
            status.append({'scenario':scenario, 'graph':graph, 'status':'missing', 'detail':str(path)})
            if a.strict: raise FileNotFoundError(path)
            continue
        try:
            s, t, cached = get_result(path, scenario, graph, a, out)
            s.update(scenario=scenario, graph=graph)
            t.insert(0, 'graph', graph)
            t.insert(0, 'scenario', scenario)
            summaries.append(s)
            trajectories.append(t)
            status.append({'scenario':scenario,'graph':graph,'status':'ok','detail':('cache' if cached else 'processed')})
            if s['n_valid'] < a.expected_runs * a.min_completeness:
                print(f'[COVERAGE WARNING] {scenario} graph={graph}: valid {s["n_valid"]}/{a.expected_runs}', flush=True)
                if a.strict: raise ValueError(f'Insufficient valid runs: {path}')
            if (k == 1) or k % 10 == 0 or k == len(jobs):
                print(f'[{k}/{len(jobs)}] {scenario} graph={graph}: valid={s["n_valid"]}, retained={s["n_conditioned"]}, cached={cached}', flush=True)
        except Exception as exc:
            if a.strict: raise
            print(f'[ERROR] {scenario} graph={graph}: {exc}', flush=True)
            status.append({'scenario':scenario, 'graph':graph, 'status':'error', 'detail':str(exc)})
    pd.DataFrame(status).to_csv(out / 'input_coverage.csv', index=False)
    if not summaries: raise RuntimeError('No usable REPLAY CSV inputs. See input_coverage.csv')
    graphs = pd.DataFrame(summaries)
    graphs.to_csv(out / 'network_level_summary.csv', index=False)
    traj = pd.concat(trajectories, ignore_index=True)
    traj.to_csv(out / 'network_level_trajectories.csv', index=False)
    empirical = graphs.loc[graphs.scenario == BASELINE]
    if len(empirical) != 1: raise RuntimeError('Empirical baseline must yield one valid network; do not interpret results without it')
    emp = empirical.iloc[0]
    emp.to_frame().T.to_csv(out / 'empirical_summary.csv', index=False)
    # Deviations calculated for EACH synthetic network before rule aggregation.
    for cohort in GROUPS:
        for metric in ('peak', 'day60'):
            base = emp[f'{metric}_{cohort}']
            vals = graphs[f'{metric}_{cohort}']
            dev = [pct(v, base) for v in vals]
            graphs[f'{metric}_{cohort}_signed_deviation_pct'] = [v[0] for v in dev]
            graphs[f'{metric}_{cohort}_absolute_deviation_pct'] = [v[1] for v in dev]
    graphs.to_csv(out / 'network_level_summary.csv', index=False)
    # One row per shuffling rule; medians/IQRs across network-level values.
    rule_rows = []
    for rule in SCENARIOS:
        subset = graphs.loc[graphs.scenario.eq(rule)]
        r = {'scenario':rule, 'n_networks':len(subset), 'target_networks':a.graphs,
             'n_networks_with_full_1000':int(subset.n_valid.eq(a.expected_runs).sum())}
        for col in ['n_valid','retained_pct_of_valid','retained_pct_of_expected',
                    'median_initial_seed_count'] + [
                        f'{m}_{cohort}{suffix}' for cohort in GROUPS
                        for m in ('peak','day60') for suffix in
                        ('', '_signed_deviation_pct', '_absolute_deviation_pct')]:
            summarize(subset[col], col, r)
        rule_rows.append(r)
    rule_summary = pd.DataFrame(rule_rows)
    rule_summary.to_csv(out / 'rule_level_summary.csv', index=False)
    # Within each rule and timepoint: median/IQR of the 50 network-specific
    # median trajectories (never pooling the original stochastic simulations).
    curves = []
    for (scenario, cohort, day), x in traj.loc[traj.scenario.ne(BASELINE)].groupby(['scenario','cohort','day'], sort=False):
        vals = x.median_infectious.to_numpy(dtype=float)
        curves.append({'scenario':scenario,'cohort':cohort,'day':day,'n_networks':len(vals),
                       'median_network_median_infectious':float(np.nanmedian(vals)),
                       'q25_network_median_infectious':float(np.nanpercentile(vals,25)),
                       'q75_network_median_infectious':float(np.nanpercentile(vals,75))})
    pd.DataFrame(curves).to_csv(out / 'rule_level_trajectories.csv', index=False)
    # Human-readable compact sensitivity comparison; per-cell median (IQR).
    def cell(r, key):
        def f(x): return '--' if not np.isfinite(x) else f'{x:.1f}'
        return f'{f(r[key+"_median"])} [{f(r[key+"_q25"])}--{f(r[key+"_q75"])}]'
    lines = [r'\begin{table*}[!t]',
             r'\caption{Sensitivity of simulated epidemic fidelity to excluding realizations without post-initialization exposure. Values are medians [IQR] across independently shuffled networks within each rule; all and conditioned outcomes are compared against their corresponding empirical references.}',
             r'\label{tab:epidemic-inclusion-sensitivity}', r'\centering', r'\scriptsize',
             r'\setlength{\tabcolsep}{3pt}',
             r'\begin{tabular}{@{}lrrrrr@{}}', r'\toprule',
             r'Rule & Retained (\%) & Peak error, all (\%) & Peak error, cond. (\%) & Day-60 error, all (\%) & Day-60 error, cond. (\%) \\',
             r'\midrule']
    for _, r in rule_summary.iterrows():
        label = r.scenario.replace('Weekday + Time of Day', 'W+ToD').replace('Year + Month', 'Y+M').replace('Same Year','Year').replace('Unconstrained Shuffle','Unconstrained')
        label = label.replace(' + ', '+')
        vals = [cell(r, 'retained_pct_of_valid')] + [
            cell(r, f'{m}_{cohort}_absolute_deviation_pct')
            for m in ('peak','day60') for cohort in GROUPS]
        # reorder columns to peak all, peak conditional, day60 all, day60 conditional
        lines.append(label.replace('&',r'\&') + ' & ' + ' & '.join(vals) + r' \\')
    lines += [r'\bottomrule',r'\end{tabular}',r'\vspace{2pt}',
              r'\begin{minipage}{0.98\textwidth}\scriptsize',
              r'\emph{Note:} Retained denotes valid realizations with new post-initialization exposure. Missing or malformed realizations are excluded from both groups. Epidemic outcomes are first summarized over runs within each network, then across 50 networks. No simulations are pooled between networks.',
              r'\end{minipage}',r'\end{table*}']
    (out / 'table_inclusion_sensitivity.tex').write_text('\n'.join(lines)+'\n', encoding='utf-8')
    total_ok = int((pd.DataFrame(status).status == 'ok').sum())
    coverage = pd.DataFrame(status)
    problems = coverage.loc[coverage.status.ne('ok')]
    details = [
        f'Version: {VERSION}',f'Baseline: {baseline}',f'Generated root: {gen}',
        f'Source files successfully processed: {total_ok}/{len(jobs)}',
        f'Source files missing or failed: {len(problems)}',
        f'Configured unique timestamps: {a.steps} at {a.step_size} seconds, beginning {a.start_time}',
        f'Follow-up observation: day {a.day}',
        f'Expected simulations per source: {a.expected_runs}',
        f'Empirical valid: {int(emp.n_valid)}/{a.expected_runs}, retained: {int(emp.n_conditioned)} ({emp.retained_pct_of_valid:.2f}% of valid)',
        f'Empirical all-run median peak/day: {emp.peak_all:g} / {emp.day60_all:g}',
        f'Empirical conditional median peak/day: {emp.peak_conditional:g} / {emp.day60_conditional:g}',
        f'Networks with incomplete valid runs: {int(graphs.n_valid.lt(a.expected_runs).sum())}',
        f'Empirical median initial seeded patients: {emp.median_initial_seed_count:g}',
        'Counts are RAW REPLAY infectious prevalence: no seed subtraction, no onset masking.',
        'The output is aggregated epidemic data only; it does not contain patient trajectories or edge lists.',
        'Do not claim an unconditional robustness finding until data coverage and adjustment warnings are reviewed.',
    ]
    (out / 'README_DIAGNOSTICS.txt').write_text('\n'.join(details)+'\n', encoding='utf-8')
    if a.plot:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        from matplotlib.backends.backend_pdf import PdfPages
        curve_df = pd.DataFrame(curves)
        emp_curve = traj[traj.scenario.eq(BASELINE)]
        with PdfPages(out / 'diagnostic_trajectories.pdf') as pdf:
            for name in SCENARIOS:
                fig, ax = plt.subplots(figsize=(8.5, 4.1))
                for co, color, style in [('all','tab:blue','-'),('conditional','tab:orange','--')]:
                    z = curve_df[(curve_df.scenario==name)&(curve_df.cohort==co)].sort_values('day')
                    baseline_z = emp_curve[emp_curve.cohort.eq(co)].sort_values('day')
                    ax.plot(z.day,z.median_network_median_infectious,color=color,ls=style,label=f'{co}: synthetic')
                    ax.plot(baseline_z.day,baseline_z.median_infectious,color=color,ls=':',label=f'{co}: empirical')
                ax.set(title=name,xlabel='Simulation day',ylabel='Raw infectious count')
                ax.legend(ncol=2,frameon=False,fontsize=8)
                ax.grid(alpha=.2)
                pdf.savefig(fig,bbox_inches='tight')
                plt.close(fig)
    review_files = [
        'input_coverage.csv', 'network_level_summary.csv',
        'empirical_summary.csv', 'rule_level_summary.csv',
        'rule_level_trajectories.csv', 'table_inclusion_sensitivity.tex',
        'README_DIAGNOSTICS.txt',
    ]
    if a.plot and (out / 'diagnostic_trajectories.pdf').exists():
        review_files.append('diagnostic_trajectories.pdf')
    bundle = out / 'UPLOAD_THIS_REVIEW_BUNDLE.zip'
    with zipfile.ZipFile(bundle, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=7) as archive:
        for name in review_files:
            archive.write(out / name, arcname=name)
    print('\n'.join(details),flush=True)
    print('\nRule-level overview (median over networks):')
    show = ['scenario','n_networks','retained_pct_of_valid_median',
            'peak_all_absolute_deviation_pct_median', 'peak_conditional_absolute_deviation_pct_median',
            'day60_all_absolute_deviation_pct_median', 'day60_conditional_absolute_deviation_pct_median']
    print(rule_summary[show].round(2).to_string(index=False))
    print(f'\n[UPLOAD] {bundle}')
    print(f'[DONE] Aggregated outputs in: {out}')


if __name__ == '__main__':
    main()
