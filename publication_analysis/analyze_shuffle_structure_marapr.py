#!/usr/bin/env python3
"""Shuffle paper extension (1/3): monthly structural fidelity, with figures.

Input: ROOT/generated/network_stats_batch/network_stats_monthly.csv
       (from batch_collect_network_stats_full_and_epi_fixed.py)
Output: ROOT/generated/paper_extension/structure/
        structural_monthly_clean.csv         # one row per network and month
        structural_graph_deviations.csv      # one row per network and statistic
        structural_scenario_deviations.csv   # summaries of graph-level deviations
        structural_monthly_summary.csv      # monthly median/IQR across graphs
        structural_status.csv
        figures/*.png and *.pdf

No contact graphs, DLL, or epidemic files are read.
Initialization adjustments do not apply to structural statistics.

Primary statistics: mean degree, mean strength per calendar day, unweighted
network density, largest-component fraction, and active-node count. Each graph
contributes ONE average monthly absolute deviation to scenario comparisons.
"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path
import warnings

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
BASELINE = 'Empirical baseline'
METRICS = {
    'degree_mean': 'Mean degree',
    'strength_per_day': 'Mean strength per day',
    'unweighted_density': 'Unweighted density',
    'largest_component_fraction': 'Largest component fraction',
    'num_nodes': 'Active patient count',
    'connected_components': 'Connected components',
    'mean_edge_weight': 'Mean edge weight',
}
SHORT = ['Unconstrained', 'Same year', 'Month', 'Year + month', 'Weekday + time',
         'Year + month + weekday + time', 'DRG', 'DRG + weekday + time',
         'Year + month + DRG', 'All constraints']


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--root', type=Path, default=ROOT)
    p.add_argument('--input', type=Path, help='Override the combined monthly statistics CSV')
    p.add_argument('--output-dir', type=Path)
    p.add_argument('--min-month-fraction', type=float, default=0.90,
                   help='Minimum fraction of empirical months represented in each generated graph for its deviation summary')
    p.add_argument('--min-graphs-per-month', type=int, default=1,
                   help='Do not plot configuration/month values with fewer graphs than this')
    p.add_argument('--dpi', type=int, default=190)
    return p.parse_args()


def save_fig(fig, stem: Path, dpi: int):
    stem.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(stem.with_suffix('.png'), dpi=dpi, bbox_inches='tight')
    fig.savefig(stem.with_suffix('.pdf'), bbox_inches='tight')
    plt.close(fig)


def quantify(df: pd.DataFrame) -> pd.DataFrame:
    cols = ['scenario', 'graph', 'timestamp_unix', 'window_end_unix',
            'num_nodes', 'degree_mean', 'strength_mean', 'unweighted_density', 'largest_component']
    missing = set(cols) - set(df.columns)
    if missing:
        raise ValueError(f'Monthly CSV missing required columns: {sorted(missing)}')
    d = df.copy()
    d['scenario'] = d['scenario'].astype(str)
    d['graph'] = d['graph'].astype(str)
    for k in cols[2:]:
        d[k] = pd.to_numeric(d[k], errors='coerce')
    if 'resolution' in d.columns:
        d = d.loc[d['resolution'].astype(str).eq('monthly')].copy()
    if d.duplicated(['scenario', 'graph', 'timestamp_unix']).any():
        raise ValueError('Duplicate (scenario, graph, month) rows in monthly stats; correct the input before analysis')
    d['month'] = pd.to_datetime(d['timestamp_unix'], unit='s', utc=True).dt.strftime('%Y-%m')
    d['month_days'] = (d['window_end_unix'] - d['timestamp_unix']) / 86400.0
    expected_end = pd.to_datetime(d['timestamp_unix'], unit='s', utc=True) + pd.offsets.MonthBegin(1)
    actual_end = pd.to_datetime(d['window_end_unix'], unit='s', utc=True)
    if not (actual_end == expected_end).all():
        raise ValueError('At least one input window is NOT an exact UTC calendar month; check the collector')
    d['strength_per_day'] = d['strength_mean'] / d['month_days']
    d['largest_component_fraction'] = d['largest_component'] / d['num_nodes'].replace(0, np.nan)
    # Batch collector versions differ: derive common aliases when available.
    if 'connected_components' not in d and 'num_components' in d:
        d['connected_components'] = d['num_components']
    if 'mean_edge_weight' not in d and 'edge_weight_mean' in d:
        d['mean_edge_weight'] = d['edge_weight_mean']
    if 'mean_edge_weight' not in d and {'total_weight', 'num_edges'}.issubset(d.columns):
        d['mean_edge_weight'] = pd.to_numeric(d['total_weight'], errors='coerce') / pd.to_numeric(d['num_edges'], errors='coerce').replace(0, np.nan)
    # Keep unavailable optional metrics as NaN and report which were missing.
    for metric in METRICS:
        if metric not in d:
            d[metric] = np.nan
        d[metric] = pd.to_numeric(d[metric], errors='coerce').replace([np.inf, -np.inf], np.nan)
    # Keep a row even if some metrics are NaN; each outcome gets its own denominator.
    return d


def make_monthly_summary(d: pd.DataFrame) -> pd.DataFrame:
    synthetic = d[d.scenario.isin(SCENARIOS)]
    results = []
    for (scenario, month), g in synthetic.groupby(['scenario', 'month'], sort=False):
        for metric in METRICS:
            v = g[metric].dropna()
            results.append({'scenario': scenario, 'month': month, 'metric': metric,
                            'n_graphs': len(v), 'median': v.median() if len(v) else np.nan,
                            'q25': v.quantile(.25) if len(v) else np.nan,
                            'q75': v.quantile(.75) if len(v) else np.nan})
    return pd.DataFrame(results, columns=['scenario', 'month', 'metric', 'n_graphs', 'median', 'q25', 'q75'])


def make_deviations(d: pd.DataFrame, min_fraction: float) -> tuple[pd.DataFrame, pd.DataFrame]:
    baseline = d.loc[d.scenario.eq(BASELINE)]
    if baseline.empty:
        warnings.warn('Empirical baseline not found. Cannot calculate structural deviations.', stacklevel=2)
        return pd.DataFrame(), pd.DataFrame()
    if baseline['month'].duplicated().any():
        raise ValueError('Multiple empirical baselines exist for the same month')
    months = sorted(baseline['month'].unique().tolist())
    synth = d[d.scenario.isin(SCENARIOS)].copy()
    emp = baseline.set_index('month')
    records = []
    for (scenario, graph), rows in synth.groupby(['scenario', 'graph'], sort=False):
        r = rows.set_index('month').reindex(months)
        for metric in METRICS:
            reference = emp[metric].reindex(months)
            valid = r[metric].notna() & reference.notna()
            nref = int(reference.notna().sum())
            n = int(valid.sum())
            frac = n / nref if nref else 0
            difference = (r.loc[valid, metric] - reference.loc[valid])
            records.append({'scenario': scenario, 'graph': graph, 'metric': metric,
                            'n_months': n, 'n_reference_months': nref,
                            'month_fraction': frac, 'eligible': frac >= min_fraction and n > 0,
                            'mae': difference.abs().mean() if n else np.nan,
                            'mean_signed_error': difference.mean() if n else np.nan})
    out = pd.DataFrame(records)
    eligible = out.loc[out.eligible]
    results = []
    for (scenario, metric), g in eligible.groupby(['scenario', 'metric'], sort=False):
        v = g['mae'].dropna()
        results.append({'scenario': scenario, 'metric': metric, 'n_graphs': len(v),
                        'median_mae': v.median(), 'q25_mae': v.quantile(.25),
                        'q75_mae': v.quantile(.75),
                        'median_signed_error': g['mean_signed_error'].median()})
    summary = pd.DataFrame(results, columns=['scenario', 'metric', 'n_graphs', 'median_mae',
                                              'q25_mae', 'q75_mae', 'median_signed_error'])
    return out, summary


def draw_monthly(d, summary, figures, min_graphs, dpi):
    emp = d.loc[d.scenario.eq(BASELINE)].set_index('month')
    months = sorted(d.month.dropna().unique())
    if not months:
        return
    time = pd.to_datetime(months, format='%Y-%m', utc=True)
    colors = plt.get_cmap('tab10')
    for metric, ylabel in METRICS.items():
        nrows = int(np.ceil(len(SCENARIOS) / 3))
        fig, axs = plt.subplots(nrows, 3, figsize=(14.2, 3.35*nrows), sharex=True, sharey=True,
                                layout='constrained')
        for unused_ax in axs.flat[len(SCENARIOS):]:
            unused_ax.set_visible(False)
        for j, (scenario, short) in enumerate(zip(SCENARIOS, SHORT)):
            ax = axs.flat[j]
            series = summary.loc[(summary.scenario == scenario) & (summary.metric == metric)]
            series = series.set_index('month').reindex(months)
            enough = series.n_graphs.ge(min_graphs)
            mid = series['median'].where(enough).to_numpy(dtype=float)
            low = series['q25'].where(enough).to_numpy(dtype=float)
            high = series['q75'].where(enough).to_numpy(dtype=float)
            color = colors(j % 10)
            ax.fill_between(time, low, high, color=color, alpha=.20, linewidth=0)
            ax.plot(time, mid, color=color, lw=1.7, label='Generated median')
            if not emp.empty:
                b = emp[metric].reindex(months).to_numpy(dtype=float)
                ax.plot(time, b, color='#222222', lw=1.5, linestyle='--', label='Empirical')
            ax.set_title(short, fontsize=10)
            ax.grid(alpha=.18)
            ax.tick_params(axis='x', rotation=35, labelsize=8)
            ax.tick_params(axis='y', labelsize=8)
        fig.suptitle(ylabel + ' across calendar months', fontsize=15)
        fig.supxlabel('Calendar month (UTC)')
        fig.supylabel(ylabel)
        handles, labels = axs.flat[0].get_legend_handles_labels()
        fig.legend(handles, labels, loc='outside lower center', ncol=2, fontsize=9)
        save_fig(fig, figures / f'monthly_{metric}', dpi)


def draw_deviation_boxes(d, figures, dpi):
    if d.empty or not d['eligible'].any():
        return
    for metric, ylabel in METRICS.items():
        fig, ax = plt.subplots(figsize=(10.6, 5.5), layout='constrained')
        # Matplotlib boxplot expects sequence of nonempty arrays.
        valid_scenarios = []
        samples = []
        for s, short in zip(SCENARIOS, SHORT):
            v = d.loc[d.scenario.eq(s) & d.metric.eq(metric) & d.eligible, 'mae'].dropna()
            if len(v):
                valid_scenarios.append(short)
                samples.append(v.to_numpy(dtype=float))
        if not samples:
            plt.close(fig)
            continue
        box = ax.boxplot(samples, vert=False, tick_labels=valid_scenarios, patch_artist=True,
                         showfliers=False, medianprops={'color': '#1f2937', 'linewidth': 1.8})
        color = plt.get_cmap('tab10')
        for j, (patch, values) in enumerate(zip(box['boxes'], samples)):
            patch.set_facecolor(color(SHORT.index(valid_scenarios[j]) % 10))
            patch.set_alpha(.46)
            # Reproducible jitter rather than hiding the 50 graph observations.
            rng = np.random.default_rng(2000 + j)
            ax.scatter(values, j + 1 + rng.uniform(-.16, .16, len(values)), s=11,
                       alpha=.38, color='#334155', linewidths=0)
        ax.invert_yaxis()
        ax.set_xlabel(f'Mean monthly absolute deviation: {ylabel}')
        ax.set_title('Deviation from empirical network across generated graphs')
        ax.grid(axis='x', alpha=.20)
        save_fig(fig, figures / f'deviation_{metric}', dpi)


def main():
    args = parse_args()
    if not (0 < args.min_month_fraction <= 1) or args.min_graphs_per_month < 1:
        raise SystemExit('ERROR: min-month-fraction must be (0, 1] and min-graphs-per-month >= 1')
    inp = args.input or args.root / 'generated' / 'network_stats_batch' / 'network_stats_monthly.csv'
    out = args.output_dir or args.root / 'generated' / 'paper_extension' / 'structure'
    out.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=out / 'structure_analysis.log', level=logging.INFO, force=True,
                        format='%(asctime)s %(levelname)s %(message)s')
    if not inp.is_file():
        raise SystemExit(f'Monthly stats CSV missing: {inp}. Finish the stats batch collector first.')
    raw = pd.read_csv(inp, low_memory=False)
    d = quantify(raw)
    missing_optional = [m for m in ('connected_components', 'mean_edge_weight') if d[m].isna().all()]
    if missing_optional:
        print('[WARN] Optional structural metrics unavailable:', ', '.join(missing_optional))
        print('       Check collector CSV column names before interpreting correlations.')
    d.to_csv(out / 'structural_monthly_clean.csv', index=False)
    counts = d[d.scenario.isin(SCENARIOS)].groupby(['scenario', 'graph']).agg(
        months_available=('num_nodes', 'count'), months_total=('month', 'count')).reset_index()
    counts.to_csv(out / 'structural_status.csv', index=False)
    monthly = make_monthly_summary(d)
    monthly.to_csv(out / 'structural_monthly_summary.csv', index=False)
    dev, scen = make_deviations(d, args.min_month_fraction)
    dev.to_csv(out / 'structural_graph_deviations.csv', index=False)
    scen.to_csv(out / 'structural_scenario_deviations.csv', index=False)
    figs = out / 'figures'
    draw_monthly(d, monthly, figs, args.min_graphs_per_month, args.dpi)
    draw_deviation_boxes(dev, figs, args.dpi)
    print(f'[DONE] Monthly structural analysis: {out}')
    print(f'       {len(counts)} distinct generated graphs; {len(d)} graph/month rows.')
    print(f'       {len(dev)} graph/metric deviation rows; {int(dev.eligible.sum()) if not dev.empty else 0} eligible.')
    if d.scenario.eq(BASELINE).sum() == 0:
        print('[WARN] No empirical baseline. Monthly figures still generated, but structural deviations unavailable.')


if __name__ == '__main__':
    main()
