#!/usr/bin/env python3
"""Shuffle paper extension (2/3): summarize raw REPLAY simulations by graph.

Input: ROOT/2000_NHSN_sequences.csv, and
       ROOT/generated/<scenario>/<graph>.csv, for graphs 0..49.
       Required raw columns: time, simulation_id, exposed, infectious.
Output: ROOT/generated/paper_extension/epidemics/
        per_graph/<scenario>/<graph>.csv  (resumable per-simulation summaries)
        epidemic_run_summary.csv         (one row per valid simulation)
        epidemic_graph_summary.csv       (one row per network)
        epidemic_scenario_summary.csv
        epidemic_analysis_status.csv, epidemic_analysis.log
        figures/epidemic_peak_by_scenario.(png|pdf)
        figures/epidemic_mean_by_scenario.(png|pdf)

All epidemic outcomes in this v2 script use RAW REPLAY infectious counts.
REPLAY has two records at the starting timestamp: an exposed-seed record
followed by a seeded infectious state. Keep the LAST time-zero record and
validate the initial exposed seed count; DO NOT subtract the initial cohort
from infectious counts and DO NOT mask first post-initialization exposure.
Exclude runs with no NEW (post-initialization) exposure. The full configured
interval is analyzed, not the older display window (days 5–17).

Each stochastic simulation is summarized before graph-level aggregation.
The first-step flag refers to the first raw time-series observation after
deduplicating initialization. Primary outputs are RAW, exposure-conditioned
infectious prevalence summaries (including the seeded infectious patients).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

ROOT = Path(r'C:\Users\green\Desktop\Research\shuffle_git\NHSN_unit_dataset')
SCENARIOS = [
    'Unconstrained Shuffle', 'Same Year', 'Month', 'Year + Month',
    'Weekday + Time of Day', 'Year + Month + Weekday + Time of Day',
    'DRG', 'DRG + Weekday + Time of Day', 'Year + Month + DRG',
    'Year + Month + Weekday + Time of Day + DRG',
]
SHORT = ['Unconstrained', 'Same year', 'Month', 'Year + month', 'Weekday + time',
         'Year + month + weekday + time', 'DRG', 'DRG + weekday + time',
         'Year + month + DRG', 'All constraints']
BASELINE = 'Empirical baseline'
ADJUSTMENT_VERSION = 'v2_raw_infectious_keep_onset_postseed_exposure_day60'
METRICS = {'median_peak_infectious': 'Median peak infectious count',
           'median_mean_infectious': 'Median time-averaged infectious count',
           'median_day60_infectious': 'Median day-60 infectious count'}
RUN_COLS = ['scenario', 'graph', 'simulation_id', 'peak_infectious',
            'mean_infectious', 'day60_infectious', 'time_to_peak_days', 'had_exposure',
            'peak_at_first_step', 'peak_at_last_step', 'n_steps',
            'n_valid_observed_steps', 'initial_exposed_offset',
            'initial_duplicate_records', 'adjustment_version']


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--root', type=Path, default=ROOT)
    p.add_argument('--generated-root', type=Path)
    p.add_argument('--baseline-csv', type=Path)
    p.add_argument('--output-dir', type=Path)
    p.add_argument('--graphs', type=int, default=50)
    p.add_argument('--expected-runs', type=int, default=1000)
    p.add_argument('--start-time', type=int, default=1583020800, help='2020-03-01 00:00 UTC')
    p.add_argument('--step-size', type=int, default=14400, help='Four hours')
    p.add_argument('--steps', type=int, default=366, help='Final 61-day REPLAY experiment: 366 four-hour steps')
    p.add_argument('--minimum-run-fraction', type=float, default=0.95,
                   help='Flag graphs with fewer than this fraction of expected runs retained after exposure conditioning')
    p.add_argument('--overwrite', action='store_true', help='Recalculate even if raw input and settings are unchanged')
    p.add_argument('--dpi', type=int, default=190)
    return p.parse_args()


def atomic_csv(df, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.partial')
    try:
        df.to_csv(tmp, index=False)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def atomic_json(obj, path):
    tmp = path.with_name(path.name + '.partial')
    try:
        tmp.write_text(json.dumps(obj, indent=2), encoding='utf-8')
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def cache_identity(source, args):
    st = source.stat()
    return {'raw_csv': str(source.resolve()), 'size': st.st_size, 'mtime_ns': st.st_mtime_ns,
            'start_time': args.start_time, 'step_size': args.step_size,
            'steps': args.steps, 'expected_runs': args.expected_runs,
            'schema': ADJUSTMENT_VERSION}


def read_and_summarize(source, scenario, graph, args):
    """Validate initial records, then summarize raw infectious prevalence.

    Initial duplicate timestamps are normal REPLAY output (exposed seeding
    record followed by seeded infectious state). Duplicate *later* timestamps
    are rejected per run rather than silently overwritten.
    """
    required = ['time', 'simulation_id', 'infectious', 'exposed']
    d = pd.read_csv(source, usecols=required)
    for field in required:
        d[field] = pd.to_numeric(d[field], errors='coerce')
    d = d.dropna(subset=required)
    if d.empty:
        raise ValueError('REPLAY CSV contains no valid observations')

    # Missing/invalid measurements are not replacement zero counts.
    d = d[d['infectious'].ge(0) & d['exposed'].ge(0)]
    d = d[d['simulation_id'].ge(0) & d['simulation_id'].lt(args.expected_runs)]
    d = d[d['simulation_id'].eq(np.floor(d['simulation_id']))].copy()
    d['simulation_id'] = d['simulation_id'].astype(np.int64)
    ts = args.start_time + np.arange(args.steps, dtype=np.int64) * args.step_size
    d = d[d['time'].isin(ts)].copy()
    if d.empty:
        raise ValueError('No rows match the configured REPLAY timestamp grid')

    # Stable sorting preserves REPLAY's ordering of the two time-zero records.
    d.sort_values(['simulation_id', 'time'], kind='stable', inplace=True)

    # Only duplicate records at the START are expected. Reject any simulation
    # with duplicate timestamps elsewhere as malformed.
    dup = d.duplicated(['simulation_id', 'time'], keep=False)
    bad_ids = d.loc[dup & d['time'].ne(args.start_time), 'simulation_id'].unique()
    if len(bad_ids):
        logging.warning('%s/%s: rejecting %d runs with duplicate non-initial timestamps',
                        scenario, graph, len(bad_ids))
        d = d.loc[~d['simulation_id'].isin(bad_ids)].copy()
    if d.empty:
        raise ValueError('No simulations remain after invalid duplicate checks')

    initial_counts = d.loc[d['time'].eq(args.start_time)].groupby('simulation_id', sort=False).size()
    # Fail closed if a run has more than the expected two initial observations.
    overfull = initial_counts[initial_counts.gt(2)].index
    if len(overfull):
        logging.warning('%s/%s: rejecting %d runs with >2 initial records', scenario, graph, len(overfull))
        d = d.loc[~d['simulation_id'].isin(overfull)].copy()
    if d.empty:
        raise ValueError('No simulations remain after initial-record validation')

    # Capture initial exposed seed count before keep-last deduplication.
    # For v2 this is a diagnostic only, NOT an infectious-count subtraction.
    first_positive_exposed = d['exposed'].where(d['exposed'].ne(0))
    seed_offsets = first_positive_exposed.groupby(d['simulation_id'], sort=False).first().fillna(0)

    # A positive seed exposure MUST occur at the initial time. Otherwise a
    # later newly exposed case could be mistaken for the seeding cohort and
    # silently corrupt the seed-count validation.
    initial_seed = d.loc[d['time'].eq(args.start_time)].groupby('simulation_id', sort=False)['exposed'].max()
    missing_seed = initial_seed[~initial_seed.gt(0)].index
    absent_start = d.loc[~d['simulation_id'].isin(initial_seed.index), 'simulation_id'].unique()
    invalid_seed_ids = np.union1d(missing_seed.to_numpy(), absent_start)
    if len(invalid_seed_ids):
        logging.warning('%s/%s: rejecting %d runs with missing positive time-zero seed exposure',
                        scenario, graph, len(invalid_seed_ids))
        d = d.loc[~d['simulation_id'].isin(invalid_seed_ids)].copy()
    if d.empty:
        raise ValueError('No simulations have a valid initial seed exposure record')

    # Keep the last state per (simulation_id, time) for a single trajectory.
    d = d.drop_duplicates(['simulation_id', 'time'], keep='last').copy()

    # Require a full observed sequence. A removed initial duplicate does not
    # count against the configured DISTINCT timestamps.
    unique_times = d.groupby('simulation_id', sort=False)['time'].nunique()
    good = unique_times[unique_times.eq(len(ts))].index
    d = d.loc[d['simulation_id'].isin(good)].copy()
    if d.empty:
        raise ValueError(f'No full-length simulations ({len(ts)} unique timestamps required)')

    # Duds = no NEW exposed individuals AFTER the seeding record has been
    # removed. Filtering before deduplication erroneously retains all runs.
    exposure = d.groupby('simulation_id', sort=False)['exposed'].max().gt(0)
    keep_ids = exposure[exposure].index
    d = d[d['simulation_id'].isin(keep_ids)].copy()
    if d.empty:
        raise ValueError('No full-length simulations with post-initialization exposure')

    # Retain the initial seed size as metadata; do not modify infectious counts.
    d['initial_exposed_offset'] = d['simulation_id'].map(seed_offsets).to_numpy(dtype=float)

    stats = []
    for sim_id, run in d.groupby('simulation_id', sort=False):
        observed = run.dropna(subset=['infectious'])
        if observed.empty:
            continue
        values = observed['infectious'].to_numpy(dtype=float)
        times = observed['time'].to_numpy(dtype=float)
        peak_idx = int(np.argmax(values))
        stats.append({
            'simulation_id': int(sim_id),
            'peak_infectious': float(values[peak_idx]),
            'mean_infectious': float(np.mean(values)),
            'time_to_peak_days': float((times[peak_idx] - args.start_time) / 86400.),
            'day60_infectious': float(observed.loc[observed['time'].eq(args.start_time + 60 * 86400), 'infectious'].iloc[0])
                if observed['time'].eq(args.start_time + 60 * 86400).any() else np.nan,
            'had_exposure': True,
            'peak_at_first_step': bool(peak_idx == 0),
            'peak_at_last_step': bool(peak_idx == len(values)-1),
            'n_steps': int(len(run)),
            'n_valid_observed_steps': int(len(observed)),
            'initial_exposed_offset': float(run['initial_exposed_offset'].iloc[0]),
            'initial_duplicate_records': int(initial_counts.get(sim_id, 0)),
            'adjustment_version': ADJUSTMENT_VERSION,
        })
    if not stats:
        raise ValueError('All simulations lack valid infectious observations')
    result = pd.DataFrame(stats)
    result.insert(0, 'graph', str(graph))
    result.insert(0, 'scenario', scenario)
    return result[RUN_COLS].sort_values('simulation_id').reset_index(drop=True)


def graph_summary(run_df, expected_runs):
    results = []
    for (scenario, graph), d in run_df.groupby(['scenario', 'graph'], sort=False):
        results.append({'scenario': scenario, 'graph': str(graph),
                        'n_runs': len(d), 'expected_runs': expected_runs,
                        'run_fraction': len(d) / expected_runs,
                        'median_peak_infectious': d['peak_infectious'].median(),
                        'q25_peak_infectious': d['peak_infectious'].quantile(.25),
                        'q75_peak_infectious': d['peak_infectious'].quantile(.75),
                        'median_mean_infectious': d['mean_infectious'].median(),
                         'median_day60_infectious': d['day60_infectious'].median(),
                         'n_day60_valid': int(d['day60_infectious'].notna().sum()),
                        'q25_mean_infectious': d['mean_infectious'].quantile(.25),
                        'q75_mean_infectious': d['mean_infectious'].quantile(.75),
                         'q25_day60_infectious': d['day60_infectious'].quantile(.25),
                         'q75_day60_infectious': d['day60_infectious'].quantile(.75),
                        'median_time_to_peak_days': d['time_to_peak_days'].median(),
                        'adjustment_version': ADJUSTMENT_VERSION,
                        'median_initial_exposed_offset': d['initial_exposed_offset'].median(),
                        'fraction_with_exposure': len(d) / expected_runs,
                        'fraction_peak_at_first_step': d['peak_at_first_step'].mean(),
                        'fraction_peak_at_last_step': d['peak_at_last_step'].mean()})
    return pd.DataFrame(results)


def scenario_summary(graphs):
    rec = []
    for scenario, d in graphs.loc[graphs.scenario.isin(SCENARIOS)].groupby('scenario', sort=False):
        item = {'scenario': scenario, 'n_graphs': len(d)}
        for metric in METRICS:
            item['median_graph_' + metric] = d[metric].median()
            item['q25_graph_' + metric] = d[metric].quantile(.25)
            item['q75_graph_' + metric] = d[metric].quantile(.75)
        rec.append(item)
    return pd.DataFrame(rec)


def save_fig(fig, stem, dpi):
    stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(stem.with_suffix('.png'), dpi=dpi, bbox_inches='tight')
    fig.savefig(stem.with_suffix('.pdf'), bbox_inches='tight')
    plt.close(fig)


def plot_epidemics(graphs, out, dpi):
    emp = graphs.loc[graphs.scenario.eq(BASELINE)]
    for metric, label in METRICS.items():
        fig, ax = plt.subplots(figsize=(10.5, 5.4), layout='constrained')
        samples, names, original_indexes = [], [], []
        for j, scenario in enumerate(SCENARIOS):
            vals = graphs.loc[graphs.scenario.eq(scenario), metric].dropna()
            if not vals.empty:
                samples.append(vals.to_numpy(float))
                names.append(SHORT[j])
                original_indexes.append(j)
        if not samples:
            plt.close(fig)
            continue
        boxes = ax.boxplot(samples, vert=False, tick_labels=names, showfliers=False, patch_artist=True,
                           medianprops={'color': '#1f2937', 'linewidth': 1.7})
        colors = plt.get_cmap('tab10')
        for j, (patch, values) in enumerate(zip(boxes['boxes'], samples)):
            patch.set_facecolor(colors(original_indexes[j] % 10))
            patch.set_alpha(.50)
            rng = np.random.default_rng(3125 + j)
            ax.scatter(values, j+1+rng.uniform(-.15, .15, len(values)), color='#334155',
                       alpha=.38, s=13, linewidths=0)
        if len(emp) == 1 and pd.notna(emp[metric].iloc[0]):
            ax.axvline(float(emp[metric].iloc[0]), color='#111827', ls='--', lw=1.9,
                       label='Empirical baseline')
            ax.legend(loc='best')
        ax.invert_yaxis()
        ax.grid(axis='x', alpha=.20)
        ax.set_xlabel(label)
        ax.set_title('Between-network variation in epidemic outcome')
        save_fig(fig, out / f'epidemic_{"peak" if metric.startswith("median_peak") else ("day60" if metric.startswith("median_day60") else "mean")}_by_scenario', dpi)


def main():
    args = parse_args()
    if min(args.graphs, args.expected_runs, args.steps, args.step_size) <= 0:
        raise SystemExit('Graph, run, step counts, and step size must be positive')
    if args.steps <= 360:
        raise SystemExit('Need at least 361 four-hour samples to evaluate infectious count at day 60.')
    if not (0 < args.minimum_run_fraction <= 1):
        raise SystemExit('--minimum-run-fraction must be in (0,1]')
    generated = args.generated_root or args.root / 'generated'
    baseline = args.baseline_csv or args.root / '2000_NHSN_sequences.csv'
    out = args.output_dir or generated / 'paper_extension' / 'epidemics_v2_raw'
    out.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=out / 'epidemic_analysis.log', level=logging.INFO, force=True,
                        format='%(asctime)s %(levelname)s %(message)s')
    jobs = [(BASELINE, 'empirical', baseline)] + [(s, str(i), generated / s / f'{i}.csv')
                                                   for i in range(args.graphs) for s in SCENARIOS]
    parts, states = [], []
    for j, (scenario, graph, raw) in enumerate(jobs, 1):
        cache = out / 'per_graph' / scenario / f'{graph}.csv'
        meta = cache.with_suffix('.metadata.json')
        state, error = '', ''
        try:
            if not raw.is_file():
                raise FileNotFoundError(str(raw))
            fingerprint = cache_identity(raw, args)
            if (not args.overwrite and cache.is_file() and meta.is_file()
                    and json.loads(meta.read_text(encoding='utf-8')) == fingerprint):
                rows = pd.read_csv(cache, dtype={'scenario':str, 'graph':str})
                if not set(RUN_COLS).issubset(rows.columns) or not len(rows):
                    raise ValueError('Cached run summary is malformed. Use --overwrite.')
                state = 'cached'
            else:
                rows = read_and_summarize(raw, scenario, graph, args)
                atomic_csv(rows, cache)
                atomic_json(fingerprint, meta)
                state = 'computed'
            parts.append(rows[RUN_COLS])
            if len(rows) < args.expected_runs * args.minimum_run_fraction:
                logging.warning('%s/%s: only %d/%d exposure-conditioned simulations; note fraction for later sensitivity analysis', scenario, graph, len(rows), args.expected_runs)
            if rows['peak_at_first_step'].mean() > 0.10:
                logging.warning('%s/%s: %.1f%% peaks at first analyzed step. Check initialization.',
                                scenario, graph, 100 * rows['peak_at_first_step'].mean())
        except Exception as exc:
            state = 'missing_input' if isinstance(exc, FileNotFoundError) else 'failed'
            error = str(exc)
            logging.exception('%s %s/%s raw=%s', state, scenario, graph, raw)
        states.append({'scenario': scenario, 'graph': graph, 'status': state,
                       'n_runs': len(rows) if state in ('cached', 'computed') else 0,
                       'source_csv': str(raw), 'cache_csv': str(cache), 'error': error})
        print(f'[{j}/{len(jobs)}] {scenario}/{graph}: {state}' + (f' {error}' if error else ''), flush=True)
        atomic_csv(pd.DataFrame(states), out / 'epidemic_analysis_status.csv')
    if not parts:
        raise SystemExit('No REPLAY summaries available; see epidemic_analysis.log')
    runs = pd.concat(parts, ignore_index=True)
    atomic_csv(runs, out / 'epidemic_run_summary.csv')
    graphs = graph_summary(runs, args.expected_runs)
    atomic_csv(graphs, out / 'epidemic_graph_summary.csv')
    atomic_csv(scenario_summary(graphs), out / 'epidemic_scenario_summary.csv')
    plot_epidemics(graphs, out / 'figures', args.dpi)
    print(f'[DONE] Epidemic summaries and figures: {out}')
    print(f'       {len(runs):,} usable simulations from {len(graphs)} networks.')
    print('       Initialization handled by keep-last deduplication; RAW infectious counts; onset kept; duds excluded.')
    print(f'       Adjustment schema: {ADJUSTMENT_VERSION}')
    print('       Outcomes are calculated over the full REPLAY interval, NOT only days 5–17.')
    flagged = graphs.loc[graphs.fraction_peak_at_first_step.gt(.1), ['scenario', 'graph', 'fraction_peak_at_first_step']]
    if len(flagged):
        print(f'[WARN] {len(flagged)} graphs have >10% of raw simulations peaking at their first valid step.')
    emp = graphs.loc[graphs.scenario.eq(BASELINE)]
    if len(emp) == 1:
        peak = float(emp.median_peak_infectious.iloc[0])
        print(f'[CHECK] Empirical RAW median peak: {peak:g} (expected from inspected raw baseline: 207)')
        if abs(peak - 207) > 0.01:
            print('[WARNING] Empirical peak differs from inspected raw reference (207); verify input version and preprocessing.')


if __name__ == '__main__':
    main()
