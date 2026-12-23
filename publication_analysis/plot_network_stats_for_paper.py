#!/usr/bin/env python3
"""Publication-ready monthly Shuffle network-statistic figures.

Reads existing combined calendar-month network statistics; does NOT recompute graphs.
Outputs to ROOT/generated/paper_epidemic_clean by default:
  network_stats_local_three_column.png/.pdf
  network_stats_global_three_column.png/.pdf
  network_stats_monthly_summary.csv
  network_stats_metric_screening.csv
  exploratory_network_stats/exploratory_monthly_<metric>.png/.pdf

Each main figure has 10 scenario rows and 3 statistic columns. Figures show the
empirical monthly value (black dashed), the median across generated graphs (solid
scenario color), and the 25th--75th percentile band across generated graphs.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import warnings
import math

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator, MultipleLocator, FuncFormatter
import numpy as np
import pandas as pd

ROOT = Path(r'C:\Users\green\Desktop\Research\shuffle_git\NHSN_unit_dataset')
BASELINE = 'Empirical baseline'

SCENARIOS = [
    ('Unconstrained Shuffle', '#0072B2'),
    ('Same Year', '#56B4E9'),
    ('Month', '#009E73'),
    ('DRG', '#228B45'),
    ('Weekday + Time of Day', '#C49A00'),
    ('Year + Month', '#7562A8'),
    ('DRG + Weekday + Time of Day', '#A05AC0'),
    ('Year + Month + DRG', '#4D948F'),
    ('Year + Month + Weekday + Time of Day', '#D55E00'),
    ('Year + Month + Weekday + Time of Day + DRG', '#B34E70'),
]

def _display_label(label):
    """Display labels for scenario rows."""
    return {
        'Unconstrained Shuffle': 'Unconstrained',
        'Same Year': 'Year',
        'Month': 'Month',
        'DRG': 'DRG',
        'Weekday + Time of Day': 'Weekday +\nTime of Day',
        'Year + Month': 'Year +\nMonth',
        'DRG + Weekday + Time of Day':
            'DRG +\nWeekday +\nTime of Day',
        'Year + Month + DRG':
            'Year +\nMonth +\nDRG',
        'Year + Month + Weekday + Time of Day':
            'Year +\nMonth +\nWeekday +\nTime of Day',
        'Year + Month + Weekday + Time of Day + DRG':
            'Year +\nMonth +\nWeekday +\nTime of Day +\nDRG',
    }.get(label, label)



# num_nodes in the monthly summary is really the active-patient count after EXIT filtering.
METRICS = {
    'num_nodes': ('Active patient count', 'patients'),
    'degree_mean': ('Mean degree', 'contacts per patient'),
    'strength_per_day': ('Mean strength per day', 'seconds of contact per patient per day'),
    'mean_edge_weight': ('Mean edge weight', 'seconds per contacting pair'),
    'unweighted_density': ('Unweighted density', 'fraction of possible ties present'),
    'weighted_density': ('Weighted density', 'average contact weight per possible pair'),
    'connected_components': ('Connected components', 'count'),
    'largest_component_fraction': ('Largest component fraction', 'fraction'),
    'eig_centrality_mean': ('Mean eigenvector centrality', 'score'),
}

# Three columns per figure.
LOCAL = ('degree_mean', 'strength_per_day', 'mean_edge_weight')
GLOBAL = ('num_nodes', 'unweighted_density', 'connected_components')


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--root', type=Path, default=ROOT)
    p.add_argument('--input', type=Path)
    p.add_argument('--output-dir', type=Path)
    p.add_argument('--local-metrics', nargs=3, metavar=('METRIC1', 'METRIC2', 'METRIC3'), default=LOCAL)
    p.add_argument('--global-metrics', nargs=3, metavar=('METRIC1', 'METRIC2', 'METRIC3'), default=GLOBAL)
    p.add_argument('--min-graphs-per-month', type=int, default=1)
    p.add_argument('--no-exploratory', action='store_true', help='Skip standalone exploratory figure sets')
    p.add_argument('--font-size', type=float, default=10.5)
    p.add_argument('--dpi', type=int, default=250)
    return p.parse_args(argv)


def load_data(path: Path) -> pd.DataFrame:
    if not path.is_file():
        raise FileNotFoundError(f'Missing monthly input: {path}')
    d = pd.read_csv(path, low_memory=False)
    required = {
        'scenario', 'graph', 'timestamp_unix', 'window_end_unix',
        'num_nodes', 'degree_mean', 'strength_mean', 'largest_component', 'unweighted_density'
    }
    missing = required - set(d.columns)
    if missing:
        raise ValueError(f'Missing monthly columns: {sorted(missing)}')

    if 'resolution' in d.columns:
        d = d.loc[d['resolution'].astype(str).eq('monthly')].copy()

    d['graph'] = d['graph'].astype(str)
    d['scenario'] = d['scenario'].astype(str)

    numeric_cols = set(required) - {'scenario', 'graph'}
    for col in numeric_cols:
        d[col] = pd.to_numeric(d[col], errors='coerce')
    for col in METRICS:
        if col in d.columns:
            d[col] = pd.to_numeric(d[col], errors='coerce')

    d['month_start'] = pd.to_datetime(d['timestamp_unix'], unit='s', utc=True)
    d['month_end'] = pd.to_datetime(d['window_end_unix'], unit='s', utc=True)
    if not (d['month_end'] == d['month_start'] + pd.offsets.MonthBegin(1)).all():
        raise ValueError('One or more rows are not exact UTC calendar-month windows')

    d['month'] = d['month_start'].dt.strftime('%Y-%m')
    if d.duplicated(['scenario', 'graph', 'month']).any():
        raise ValueError('Duplicate (scenario, graph, month) rows in input')

    window_days = (d['window_end_unix'] - d['timestamp_unix']) / 86400.0
    d['strength_per_day'] = d['strength_mean'] / window_days
    d['largest_component_fraction'] = d['largest_component'] / d['num_nodes'].replace(0, np.nan)

    for col in METRICS:
        if col in d.columns:
            d[col] = d[col].replace([np.inf, -np.inf], np.nan)
    return d


def summarize(d: pd.DataFrame) -> pd.DataFrame:
    allowed = {s for s, _ in SCENARIOS} | {BASELINE}
    d = d[d['scenario'].isin(allowed)].copy()

    records = []
    for (scenario, month), group in d.groupby(['scenario', 'month'], sort=False):
        for metric in METRICS:
            if metric not in group.columns:
                continue
            vals = group[metric].dropna()
            records.append({
                'scenario': scenario,
                'month': month,
                'metric': metric,
                'n_graphs': len(vals),
                'median': vals.median() if len(vals) else np.nan,
                'q25': vals.quantile(0.25) if len(vals) else np.nan,
                'q75': vals.quantile(0.75) if len(vals) else np.nan,
            })
    return pd.DataFrame.from_records(records).sort_values(['metric', 'scenario', 'month'])


def screen(summary: pd.DataFrame) -> pd.DataFrame:
    """Descriptive, scale-free screening diagnostics for metric selection."""
    records = []
    for metric in METRICS:
        sd = summary[summary['metric'].eq(metric)]
        if sd.empty:
            continue
        empirical = sd[sd['scenario'].eq(BASELINE)][['month', 'median']].rename(columns={'median': 'emp'})
        synth = sd[sd['scenario'].ne(BASELINE)].merge(empirical, on='month', how='left')
        if synth.empty:
            continue
        baseline_scale = max(float(empirical['emp'].abs().median()) if empirical['emp'].notna().any() else 0.0, 1e-12)
        deviations = (synth['median'] - synth['emp']).abs() / baseline_scale
        spread = synth.groupby('month')['median'].agg(lambda v: v.max() - v.min() if v.notna().any() else np.nan) / baseline_scale
        n = synth.groupby('month')['n_graphs'].min()
        records.append({
            'metric': metric,
            'display_name': METRICS[metric][0],
            'screening_score': float(spread.mean() * deviations.mean()),
            'mean_between_scenario_range': float(spread.mean() * baseline_scale),
            'mean_abs_dev_from_empirical': float(deviations.mean() * baseline_scale),
            'min_graphs_per_scenario_month': int(n.min()) if len(n) else 0,
        })
    return pd.DataFrame(records).sort_values('screening_score', ascending=False)


def series_for(summary: pd.DataFrame, metric: str, scenario: str, months: list[str]) -> pd.DataFrame:
    d = summary[(summary['metric'].eq(metric)) & (summary['scenario'].eq(scenario))]
    return d.set_index('month').reindex(months)


def apply_y_axis_style(ax, metric: str, upper: float):
    ax.set_ylim(0, upper)
    if metric == 'connected_components':
        step = 1 if upper <= 10 else 2
        ax.yaxis.set_major_locator(MultipleLocator(step))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda x, pos: f'{int(x)}'))
    elif metric in {'unweighted_density', 'largest_component_fraction', 'eig_centrality_mean'}:
        ax.yaxis.set_major_locator(MaxNLocator(nbins=5, min_n_ticks=4))
    else:
        ax.yaxis.set_major_locator(MaxNLocator(nbins=5, min_n_ticks=4))


def compute_upper(summary: pd.DataFrame, metric: str) -> float:
    subset = summary[summary['metric'].eq(metric)]
    values = pd.concat([subset['median'], subset['q25'], subset['q75']]).dropna().to_numpy(float)
    if len(values) == 0:
        return 1.0
    vmax = float(np.nanmax(values))
    if not np.isfinite(vmax) or vmax <= 0:
        return 1.0
    if metric == 'connected_components':
        return max(1.0, math.ceil(vmax * 1.10))
    return vmax * 1.06


def save(fig: plt.Figure, stem: Path, dpi: int):
    fig.savefig(stem.with_suffix('.png'), dpi=dpi, facecolor='white', bbox_inches='tight')
    fig.savefig(stem.with_suffix('.pdf'), facecolor='white', bbox_inches='tight')
    plt.close(fig)


def draw_triptych(summary: pd.DataFrame, metrics: tuple[str, str, str], stem: Path,
                  min_graphs: int, dpi: int, font_size: float):
    months = sorted(summary['month'].unique())
    xx = pd.to_datetime(months, format='%Y-%m', utc=True)
    metric_uppers = {metric: compute_upper(summary, metric) for metric in metrics}

    fig, axs = plt.subplots(10, 3, figsize=(16.0, 19.0), sharex=True, layout=None)
    fig.patch.set_facecolor('white')
    fig.subplots_adjust(left=0.16, right=0.992, top=0.962, bottom=0.072, hspace=0.16, wspace=0.18)

    for col, metric in enumerate(metrics):
        axs[0, col].set_title(METRICS[metric][0], fontsize=font_size + 2.0, weight='semibold', pad=12)
        emp = series_for(summary, metric, BASELINE, months)['median'].to_numpy(float)

        for row, (scenario, color) in enumerate(SCENARIOS):
            ax = axs[row, col]
            data = series_for(summary, metric, scenario, months)
            ok = data['n_graphs'].ge(min_graphs)
            med = data['median'].where(ok).to_numpy(float)
            qlo = data['q25'].where(ok).to_numpy(float)
            qhi = data['q75'].where(ok).to_numpy(float)

            ax.fill_between(xx, qlo, qhi, color=color, alpha=0.20, lw=0, zorder=2)
            ax.plot(xx, med, color=color, lw=1.85, zorder=3)
            ax.plot(xx, emp, color='#242424', ls='--', lw=1.45, zorder=4)

            ax.set_axisbelow(True)
            ax.grid(True, axis='both', color='#BBC4CD', alpha=0.30, lw=0.55)
            ax.spines[['top', 'right']].set_visible(False)
            ax.spines['left'].set_color('#666666')
            ax.spines['bottom'].set_color('#666666')
            ax.tick_params(axis='y', labelsize=font_size - 1.3, pad=2.5, length=2.5)
            ax.tick_params(axis='x', labelsize=font_size - 0.8, length=2.5)

            apply_y_axis_style(ax, metric, metric_uppers[metric])
            ax.xaxis.set_major_locator(mdates.YearLocator())
            ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y'))

            if col == 0:
                ax.set_ylabel(_display_label(scenario), rotation=0, ha='right', va='center',
                              fontsize=font_size - 0.7, fontweight='bold', labelpad=20)
            if row < 9:
                ax.tick_params(labelbottom=False)
            else:
                for label in ax.get_xticklabels():
                    label.set_rotation(35)
                    label.set_ha('right')
                ax.set_xlabel('Calendar month', fontsize=font_size + 0.2)

    # One legend for the whole figure.
    handles = [
        Patch(facecolor=SCENARIOS[0][1], edgecolor='none', alpha=0.20, label='Generated 25th–75th percentile'),
        Line2D([0], [0], color=SCENARIOS[0][1], lw=1.9, label='Generated median'),
        Line2D([0], [0], color='#242424', lw=1.45, ls='--', label='Empirical baseline'),
    ]
    fig.legend(handles=handles, loc='lower center', bbox_to_anchor=(0.5, 0.01),
               frameon=False, ncol=3, fontsize=font_size - 0.4)
    save(fig, stem, dpi)



def draw_exploratory(summary: pd.DataFrame, outdir: Path, min_graphs: int, dpi: int, font_size: float):
    outdir.mkdir(parents=True, exist_ok=True)
    months = sorted(summary['month'].unique())
    xx = pd.to_datetime(months, format='%Y-%m', utc=True)

    for metric in METRICS:
        if metric not in set(summary['metric']):
            continue
        upper = compute_upper(summary, metric)
        fig, axs = plt.subplots(10, 1, figsize=(10.2, 16.8), sharex=True)
        fig.subplots_adjust(left=0.20, right=0.99, top=0.965, bottom=0.055, hspace=0.13)
        emp = series_for(summary, metric, BASELINE, months)['median'].to_numpy(float)
        for row, (scenario, color) in enumerate(SCENARIOS):
            ax = axs[row]
            dat = series_for(summary, metric, scenario, months)
            ok = dat['n_graphs'].ge(min_graphs)
            ax.fill_between(xx, dat['q25'].where(ok).to_numpy(float), dat['q75'].where(ok).to_numpy(float),
                            color=color, alpha=0.20, lw=0)
            ax.plot(xx, dat['median'].where(ok).to_numpy(float), color=color, lw=1.6)
            ax.plot(xx, emp, '--', color='#242424', lw=1.35)
            apply_y_axis_style(ax, metric, upper)
            ax.set_ylabel(_display_label(scenario), rotation=0, ha='right', va='center',
                          fontsize=font_size - 2, fontweight='bold', labelpad=8)
            ax.grid(True, color='#BBC4CD', alpha=0.24, lw=0.5)
            ax.spines[['top', 'right']].set_visible(False)
            ax.tick_params(labelsize=font_size - 2)
            ax.xaxis.set_major_locator(mdates.YearLocator())
            ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y'))
        axs[0].set_title(METRICS[metric][0] + ' across calendar months',
                         fontsize=font_size + 2, weight='semibold')
        axs[-1].set_xlabel('Calendar month')
        save(fig, outdir / f'exploratory_monthly_{metric}', dpi)


def main(argv=None):
    args = parse_args(argv)
    if args.min_graphs_per_month < 1:
        raise SystemExit('--min-graphs-per-month must be >= 1')

    unknown = [m for m in list(args.local_metrics) + list(args.global_metrics) if m not in METRICS]
    if unknown:
        raise SystemExit('Unknown metric(s): ' + ', '.join(unknown))

    plt.rcParams.update({
        'font.family': 'DejaVu Sans',
        'font.size': args.font_size,
        'axes.facecolor': 'white',
        'savefig.facecolor': 'white',
        'pdf.fonttype': 42,
    })

    inp = args.input or args.root / 'generated' / 'network_stats_batch' / 'network_stats_monthly.csv'
    outdir = args.output_dir or args.root / 'generated' / 'paper_epidemic_clean'
    outdir.mkdir(parents=True, exist_ok=True)

    d = load_data(inp)
    summary = summarize(d)
    summary.to_csv(outdir / 'network_stats_monthly_summary.csv', index=False)
    screening = screen(summary)
    screening.to_csv(outdir / 'network_stats_metric_screening.csv', index=False)

    for metric in tuple(args.local_metrics) + tuple(args.global_metrics):
        counts = summary[(summary['metric'].eq(metric)) & (summary['scenario'].ne(BASELINE))]['n_graphs']
        if len(counts) and counts.min() < args.min_graphs_per_month:
            warnings.warn(f'{metric}: some scenario-months have fewer than {args.min_graphs_per_month} graphs')

    draw_triptych(summary, tuple(args.local_metrics), outdir / 'network_stats_local_three_column',
                  args.min_graphs_per_month, args.dpi, args.font_size)
    draw_triptych(summary, tuple(args.global_metrics), outdir / 'network_stats_global_three_column',
                  args.min_graphs_per_month, args.dpi, args.font_size)

    if not args.no_exploratory:
        draw_exploratory(summary, outdir / 'exploratory_network_stats',
                         args.min_graphs_per_month, args.dpi, args.font_size)

    print('[DONE] Monthly figures saved in', outdir)
    print('  Local : network_stats_local_three_column.(png|pdf)')
    print('  Global: network_stats_global_three_column.(png|pdf)')
    print('  Review: exploratory_network_stats/')
    print('  Monthly summaries: network_stats_monthly_summary.csv')
    print('  Screening metrics : network_stats_metric_screening.csv')
    print('\n[SCREENING RANKING]')
    print(screening.to_string(index=False))


if __name__ == '__main__':
    main()
