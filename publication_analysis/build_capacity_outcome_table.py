#!/usr/bin/env python3
"""Standalone v6: median-based capacity / epidemic comparison across 50 networks.
No plotting imports. Read each network's REPLAY runs, monthly stats and capacity.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(r'C:\Users\green\Desktop\Research\shuffle_git\NHSN_unit_dataset')
RULES = [
 ('Unconstrained Shuffle','Unconstrained'),
 ('Same Year','Year'),
 ('Month','Month'),
 ('Year + Month','Year+Month'),
 ('Weekday + Time of Day','Weekday+ToD'),
 ('Year + Month + Weekday + Time of Day','Y+M+W+ToD'),
 ('DRG','DRG'),
 ('DRG + Weekday + Time of Day','DRG+W+ToD'),
 ('Year + Month + DRG','Y+M+DRG'),
 ('Year + Month + Weekday + Time of Day + DRG','Y+M+W+ToD+DRG'),
]
BASELINE = 'Empirical baseline'
METRICS = ('degree_mean','strength_per_day')


def parse_args():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--root',type=Path,default=ROOT)
 p.add_argument('--output-dir',type=Path)
 p.add_argument('--generated-root',type=Path)
 p.add_argument('--baseline',type=Path)
 p.add_argument('--network-stats',type=Path)
 p.add_argument('--capacity-summary',type=Path)
 p.add_argument('--graphs',type=int,default=50)
 p.add_argument('--day',type=float,default=60)
 p.add_argument('--time-tolerance-days',type=float,default=1e-6)
 p.add_argument('--keep-duds', action='store_true', help='Include simulations without new exposure (default: exclude).')
 p.add_argument('--no-legacy-adjust',default=True, action='store_true')
 p.add_argument('--keep-onset-point',action='store_true',default=True, help='Keep first post-initialization exposure point (default).')
 p.add_argument('--drop-initial-steps',type=int,default=0)
 p.add_argument('--recompute',action='store_true',help='Ignore per-network cached result')
 return p.parse_args()


# Self-contained REPLAY CSV preprocessing, matching the previously used
# epidemic figure definitions. Versioned so cached results are invalidated if
# any of these conventions are changed in the future.
PREPROCESS_VERSION = 'standalone-replay-v1'

def load_replay_runs(path, legacy_adjust=True, drop_duds=True,
                     drop_initial_steps=0, mask_onset=True):
    required = {'simulation_id', 'time', 'exposed', 'infectious'}
    d = pd.read_csv(path, usecols=lambda c: c in required)
    missing = required - set(d.columns)
    if missing:
        raise ValueError(f'Missing REPLAY columns in {path}: {sorted(missing)}')
    for c in ('time', 'exposed', 'infectious'):
        d[c] = pd.to_numeric(d[c], errors='coerce')
    d = d.dropna(subset=list(required))
    if d.empty:
        raise ValueError(f'No valid REPLAY observations: {path}')
    d = d.sort_values(['simulation_id', 'time'], kind='stable')

    # Capture initial exposed offsets before removing duplicate time-zero
    # records. The final record at a duplicate timestamp is the REPLAY state.
    first_exposed = d['exposed'].where(d['exposed'].ne(0))
    offsets = first_exposed.groupby(d['simulation_id'], sort=False).first().fillna(0)
    d = d.drop_duplicates(['simulation_id', 'time'], keep='last').copy()

    if drop_duds:
        exposed_max = d.groupby('simulation_id')['exposed'].transform('max')
        d = d.loc[exposed_max > 0].copy()
        if d.empty:
            raise ValueError(f'No retained runs after exposure filter: {path}')

    if legacy_adjust:
        initial = d['simulation_id'].map(offsets).to_numpy(float)
        original = d['infectious'].to_numpy(float)
        delta = original - initial
        d['analysis_value'] = np.where(delta >= 0, delta, original)
    else:
        d['analysis_value'] = d['infectious'].to_numpy(float)

    if mask_onset:
        onset = d['exposed'].ne(0) & d.groupby('simulation_id')['exposed'].transform(
            lambda x: x.ne(0) & (x.ne(0).cumsum() == 1)
        )
        d.loc[onset, 'analysis_value'] = np.nan

    wide = d.pivot(index='simulation_id', columns='time', values='analysis_value')
    wide = wide.sort_index(axis=1)
    if drop_initial_steps:
        wide = wide.iloc[:, drop_initial_steps:]
    times = wide.columns.to_numpy(dtype=float)
    if len(times) < 2:
        raise ValueError(f'Fewer than two REPLAY time points after trimming: {path}')
    days = (times - d['time'].min()) / 86400.0
    return days, wide.to_numpy(dtype=float), wide.index.to_numpy()


def get_outcomes(path,args,cache_dir):
 stat=path.stat()
 settings={'source':str(path.resolve()),'bytes':stat.st_size,'mtime_ns':stat.st_mtime_ns,
           'day':args.day,'time_tolerance_days':args.time_tolerance_days,'keep_duds':args.keep_duds,'legacy_adjust':not args.no_legacy_adjust,
           'keep_onset':args.keep_onset_point,'drop_initial_steps':args.drop_initial_steps,
           'preprocess_version':PREPROCESS_VERSION}
 cache=cache_dir/(path.parent.name+'__'+path.stem+'.csv')
 meta=cache.with_suffix('.json')
 if not args.recompute and cache.exists() and meta.exists():
  if json.loads(meta.read_text(encoding='utf8'))==settings:
   return pd.read_csv(cache)
 days,values,ids=load_replay_runs(path,legacy_adjust=not args.no_legacy_adjust,
                               drop_duds=not args.keep_duds,
                               drop_initial_steps=args.drop_initial_steps,
                               mask_onset=not args.keep_onset_point)
 days=np.asarray(days,float)
 window=(days>=0)&(days<=args.day+args.time_tolerance_days)
 if not window.any(): raise ValueError(f'No observations in days 0..{args.day}: {path}')
 near=np.where(np.abs(days-args.day)<=args.time_tolerance_days)[0]
 if len(near)!=1: raise ValueError(f'{path}: expected exactly one day-{args.day} time step; got {len(near)}. Closest is {days[np.argmin(abs(days-args.day))]:.7f}.')
 endpoint=int(near[0])
 arr=np.asarray(values,float)
 peak=np.nanmax(arr[:,window],axis=1)
 final=arr[:,endpoint]
 keep=np.isfinite(peak)&np.isfinite(final)
 if not keep.any():raise ValueError(f'No retained runs with peak and endpoint in {path}')
 frame=pd.DataFrame({'simulation_id':np.asarray(ids)[keep].astype(str),
                     'peak_infectious':peak[keep], 'day60_infectious':final[keep]})
 cache_dir.mkdir(parents=True,exist_ok=True)
 tmp=cache.with_name(cache.name+'.partial')
 frame.to_csv(tmp,index=False);tmp.replace(cache)
 temp=meta.with_name(meta.name+'.partial')
 temp.write_text(json.dumps(settings,sort_keys=True),encoding='utf8');temp.replace(meta)
 return frame


def network_deviations(path,graphs):
 d=pd.read_csv(path,low_memory=False)
 required={'scenario','graph','timestamp_unix','window_end_unix','degree_mean','strength_mean'}
 if not required<=set(d):raise ValueError(f'Network CSV missing {required-set(d)}')
 if 'resolution' in d:d=d[d.resolution.astype(str)=='monthly'].copy()
 for c in required-{'scenario','graph'}:d[c]=pd.to_numeric(d[c],errors='raise')
 d['graph']=d.graph.astype(str)
 d['month']=pd.to_datetime(d.timestamp_unix,unit='s',utc=True).dt.strftime('%Y-%m')
 days=(d.window_end_unix-d.timestamp_unix)/86400.0
 if (days<=0).any():raise ValueError('Invalid network window length')
 d['strength_per_day']=d.strength_mean/days
 if d.duplicated(['scenario','graph','month']).any():raise ValueError('Duplicate monthly record')
 baseline=d[d.scenario.eq(BASELINE)]
 if baseline.empty or baseline.month.duplicated().any():raise ValueError('Missing or duplicate baseline months')
 refmonths=set(baseline.month)
 synth=d[d.scenario.isin(dict(RULES))]
 out=[]
 for metric in METRICS:
  ref=baseline[['month',metric]].rename(columns={metric:'baseline'})
  if not np.isfinite(ref.baseline).all() or (ref.baseline<=0).any():raise ValueError(f'Invalid empirical {metric}')
  joined=synth[['scenario','graph','month',metric]].merge(ref,on='month',validate='many_to_one')
  joined['signed_relative_difference']=(joined[metric]-joined.baseline)/joined.baseline
  joined['relative_deviation']=joined.signed_relative_difference.abs()
  if joined.relative_deviation.isna().any():raise ValueError(f'Missing network metric {metric}')
  gr=joined.groupby(['scenario','graph'])
  if not all(set(z.month)==refmonths for _,z in gr):raise ValueError(f'Incomplete graph months for {metric}')
  result=gr.agg(value=('relative_deviation','mean'), signed_value=('signed_relative_difference','mean')).reset_index()
  result['metric']=metric
  out.append(result)
 out=pd.concat(out,ignore_index=True)
 counts=out[out.metric==METRICS[0]].groupby('scenario').graph.nunique()
 for scenario,_ in RULES:
  if counts.get(scenario,0)!=graphs:raise ValueError(f'{scenario}: expected {graphs} network graphs, found {counts.get(scenario,0)}')
 return out



def summarize(args):
    out = args.output_dir or args.root / 'generated' / 'paper_epidemic_clean'
    out.mkdir(parents=True, exist_ok=True)
    gen = args.generated_root or args.root / 'generated'
    capacity_path = args.capacity_summary or gen / 'paper_mixing_capacity' / 'shuffle_permutation_capacity_summary.csv'
    stats_path = args.network_stats or gen / 'network_stats_batch' / 'network_stats_monthly.csv'
    baseline_path = args.baseline or args.root / '2000_NHSN_sequences.csv'

    capacity_df = pd.read_csv(capacity_path)
    if capacity_df['scenario'].duplicated().any():
        raise ValueError('Duplicate scenarios in capacity summary')
    capacity = capacity_df.set_index('scenario')['global_capacity']
    net = network_deviations(stats_path, args.graphs)

    # Reuse raw per-run outcome caches, but NEVER reuse Wasserstein discrepancies.
    cache = out / 'exploratory_capacity_fidelity' / 'epidemic_per_graph_cache'
    baseline = get_outcomes(baseline_path, args, cache)
    measures = ('peak_infectious', 'day60_infectious')
    empirical_medians = {m: float(baseline[m].median()) for m in measures}
    for metric, med in empirical_medians.items():
        if not np.isfinite(med) or med <= 0:
            raise ValueError(f'Cannot compute relative differences: empirical median {metric}={med}')
    print('[BASELINE]', len(baseline), 'retained runs', empirical_medians, flush=True)

    graph_records = []
    for rule, short in RULES:
        if rule not in capacity:
            raise ValueError(f'Missing global capacity for {rule}')
        for i in range(args.graphs):
            file = gen / rule / f'{i}.csv'
            if not file.is_file():
                raise FileNotFoundError(f'Missing REPLAY file: {file}')
            runs = get_outcomes(file, args, cache)
            record = {'scenario': rule, 'graph': str(i), 'n_retained_runs': len(runs)}
            for metric in measures:
                median = float(runs[metric].median())
                ref = empirical_medians[metric]
                record[f'{metric}_network_median'] = median
                record[f'{metric}_empirical_median'] = ref
                record[f'{metric}_absolute_relative_difference'] = abs(median - ref) / ref
                record[f'{metric}_signed_relative_difference'] = (median - ref) / ref
                record[f'{metric}_within_network_iqr'] = float(runs[metric].quantile(.75) - runs[metric].quantile(.25))
            graph_records.append(record)
        print('[DONE RULE]', rule, flush=True)

    epidemic = pd.DataFrame(graph_records)
    summaries = []
    for rule, short in RULES:
        networks = epidemic[epidemic.scenario.eq(rule)]
        if len(networks) != args.graphs or networks.graph.nunique() != args.graphs:
            raise ValueError(f'{rule}: missing generated networks')
        row = {'scenario': rule, 'short_label': short, 'global_capacity': float(capacity[rule]),
               'n_graphs': len(networks), 'n_retained_runs_min': int(networks.n_retained_runs.min()),
               'n_retained_runs_max': int(networks.n_retained_runs.max()),
               'n_retained_runs_total': int(networks.n_retained_runs.sum())}
        for metric in measures:
            diffs = networks[f'{metric}_absolute_relative_difference']
            signed = networks[f'{metric}_signed_relative_difference']
            medians = networks[f'{metric}_network_median']
            row[f'{metric}_empirical_median'] = empirical_medians[metric]
            row[f'{metric}_discrepancy_median'] = float(diffs.median())
            row[f'{metric}_discrepancy_q25'] = float(diffs.quantile(.25))
            row[f'{metric}_discrepancy_q75'] = float(diffs.quantile(.75))
            row[f'{metric}_signed_relative_median'] = float(signed.median())
            row[f'{metric}_median_of_network_medians'] = float(medians.median())
            row[f'{metric}_within_network_iqr_median'] = float(networks[f'{metric}_within_network_iqr'].median())
            row[f'{metric}_between_network_medians_iqr'] = float(medians.quantile(.75)-medians.quantile(.25))
        for metric in METRICS:
            values = net[(net.scenario.eq(rule)) & (net.metric.eq(metric))]
            if len(values) != args.graphs or values.graph.nunique() != args.graphs:
                raise ValueError(f'{rule}: incomplete network statistics {metric}')
            v = values.value
            signed_v = values.signed_value
            row[f'{metric}_signed_relative_median'] = float(signed_v.median())
            row[f'{metric}_signed_relative_q25'] = float(signed_v.quantile(.25))
            row[f'{metric}_signed_relative_q75'] = float(signed_v.quantile(.75))
            row[f'{metric}_discrepancy_median'] = float(v.median())
            row[f'{metric}_discrepancy_q25'] = float(v.quantile(.25))
            row[f'{metric}_discrepancy_q75'] = float(v.quantile(.75))
        summaries.append(row)

    # Highest global permutation capacity first. This order is used in both
    # the comparison CSV and LaTeX table, not just in their display.
    result = (pd.DataFrame(summaries)
              .sort_values(['global_capacity', 'scenario'],
                           ascending=[False, True], kind='stable')
              .reset_index(drop=True))
    comparison_path = out / 'capacity_outcome_comparison_v6.csv'
    result.to_csv(comparison_path, index=False)
    detail_dir = out / 'exploratory_capacity_fidelity'
    detail_dir.mkdir(parents=True, exist_ok=True)
    epidemic.to_csv(detail_dir / 'capacity_outcome_epidemic_per_graph_v7.csv', index=False)
    net.to_csv(detail_dir / 'capacity_outcome_network_per_graph_v7.csv', index=False)
    baseline.to_csv(detail_dir / 'capacity_outcome_baseline_runs_v7.csv', index=False)

    def signed_pct(value):
        pct = 100.0 * float(value)
        if abs(pct) < 0.05:
            pct = 0.0
        return f'{pct:+.1f}\\%'

    lines = []
    for record in result.itertuples():
        name = record.short_label.replace('&', r'\&').replace('_', r'\_')
        lines.append(f'{name} & {record.global_capacity:.2f} & '
                     f'{signed_pct(record.degree_mean_signed_relative_median)} & '
                     f'{signed_pct(record.peak_infectious_signed_relative_median)} & '
                     f'{signed_pct(record.day60_infectious_signed_relative_median)} ' + r'\\')

    preamble = r'''% Requires \usepackage{booktabs}
\begin{table}[!t]
\caption{Global shuffle capacity and signed percentage differences relative to the
empirical hospital. Positive values indicate higher outcomes than the empirical
reference; negative values indicate lower outcomes. Entries are medians across
50 shuffled networks.}
\label{tab:capacity-outcome-comparison}
\centering
\setlength{\tabcolsep}{2pt}
\renewcommand{\arraystretch}{1.05}
\scriptsize
\begin{tabular}{@{}lrrrr@{}}
\toprule
Rule & $I_r^{\mathrm{global}}$ & Degree $\Delta$ & Peak $\Delta$ & Day-60 $\Delta$ \\
\midrule
'''
    ending = r'''\bottomrule
\end{tabular}
\end{table}
'''
    latex_path = out / 'capacity_outcome_table_v6.tex'
    latex_path.write_text(preamble + '\n'.join(lines) + '\n' + ending, encoding='utf-8')

    print('\n[RESULTS] Median signed relative differences across networks, sorted by global capacity (descending)')
    print(result[['scenario', 'global_capacity', 'degree_mean_signed_relative_median',
                  'peak_infectious_signed_relative_median', 'day60_infectious_signed_relative_median']].to_string(index=False))
    print('[SAVED]', comparison_path)
    print('[SAVED]', latex_path)
    print('[SAVED] Per-network details in', detail_dir)
    print('[METHOD] Epidemic: median of runs per network, signed difference from empirical median, median of 50 differences.')
    print('[METHOD] Degree: mean signed monthly relative difference per network, median of 50 values.')
    print('[CAUTION] Monthly positive/negative degree differences can cancel; absolute discrepancies remain in CSV.')
    print('[NOTE] Day-60 counts currently infectious patients, not cumulative incidence.')
    if not args.keep_duds:
        print('[NOTE] Default excludes runs with no post-initialization exposure, matching epidemic figure.')


if __name__ == '__main__':
    summarize(parse_args())
