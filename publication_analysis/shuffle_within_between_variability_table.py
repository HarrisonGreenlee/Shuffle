#!/usr/bin/env python3
"""IEEE table: within-rule vs between-rule variation of monthly Shuffle metrics.

Reads aggregate network statistics only (no patient sequences/contact data).
Input preference:
 ROOT/generated/paper_extension/structure/structural_monthly_clean.csv
otherwise ROOT/generated/network_stats_batch/network_stats_monthly.csv

For each month and metric:
  within = median over 10 rules of IQR across independent networks in that rule
  between = IQR of the 10 rule-specific medians
To compare different metrics, both spreads are divided by the absolute median
across all synthetic networks that month and expressed in percent. The between/
within ratio uses the *unscaled* spreads and is then summarized across months.

The output table contains medians of these quantities over the covered months;
these are descriptive comparisons, not independent-replicate hypothesis tests.
"""
from __future__ import annotations
import argparse
from pathlib import Path
import numpy as np
import pandas as pd

RULES = [
    'Unconstrained Shuffle', 'Same Year', 'Month', 'Year + Month',
    'Weekday + Time of Day', 'Year + Month + Weekday + Time of Day',
    'DRG', 'DRG + Weekday + Time of Day', 'Year + Month + DRG',
    'Year + Month + Weekday + Time of Day + DRG',
]
METRICS = [
    ('degree_mean', 'Mean degree'),
    ('strength_per_day', 'Strength/day'),
    ('unweighted_density', 'Unweighted density'),
    ('mean_edge_weight', 'Mean edge weight'),
    ('num_nodes', 'Patient count'),
    ('connected_components', 'Components'),
]

def args_parse():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('--root', type=Path, default=Path('NHSN_unit_dataset'))
    a.add_argument('--input', type=Path, help='Override input aggregate monthly network metrics CSV')
    a.add_argument('--output-dir', type=Path)
    a.add_argument('--min-graphs', type=int, default=45,
                   help='Minimum distinct generated graphs per rule/month/metric (default: 45)')
    a.add_argument('--start-month', default='2016-01')
    a.add_argument('--end-month', default='2021-12')
    return a.parse_args()

def load_data(path):
    d = pd.read_csv(path, low_memory=False, dtype={'graph': str})
    required = {'scenario', 'graph'}
    if required - set(d):
        raise ValueError(f'Missing columns: {sorted(required - set(d))}')
    if 'resolution' in d:
        d = d.loc[d.resolution.astype(str).str.lower().eq('monthly')].copy()
    if 'month' in d:
        d['month'] = d.month.astype(str).str.slice(0, 7)
    elif 'timestamp_unix' in d:
        d['month'] = pd.to_datetime(d.timestamp_unix, unit='s', utc=True).dt.strftime('%Y-%m')
    else:
        raise ValueError('Expected month or timestamp_unix column')
    if 'strength_per_day' not in d and {'strength_mean', 'window_end_unix', 'timestamp_unix'} <= set(d):
        days = (pd.to_numeric(d.window_end_unix) - pd.to_numeric(d.timestamp_unix)) / 86400
        d['strength_per_day'] = pd.to_numeric(d.strength_mean, errors='coerce') / days.replace(0, np.nan)
    if 'connected_components' not in d and 'num_components' in d:
        d['connected_components'] = d.num_components
    if 'mean_edge_weight' not in d:
        if 'edge_weight_mean' in d:
            d['mean_edge_weight'] = d.edge_weight_mean
        elif {'total_weight', 'num_edges'} <= set(d):
            d['mean_edge_weight'] = pd.to_numeric(d.total_weight, errors='coerce') / pd.to_numeric(d.num_edges, errors='coerce').replace(0, np.nan)
    # The identity of a synthetic graph is the pair (scenario, graph).
    d = d[d.scenario.isin(RULES)].copy()
    if d.duplicated(['scenario', 'graph', 'month']).any():
        examples = d.loc[d.duplicated(['scenario', 'graph', 'month'], keep=False), ['scenario', 'graph', 'month']].head(5)
        raise ValueError('Duplicate graph-month rows; check collector output:\n' + str(examples))
    return d

def calculate(d, metric, minimum):
    records = []
    for month, g in d.groupby('month', sort=True):
        rule_medians, rule_iqrs, n_graphs = [], [], []
        for rule in RULES:
            q = pd.to_numeric(g.loc[g.scenario.eq(rule), metric], errors='coerce').replace([np.inf, -np.inf], np.nan).dropna()
            n_graphs.append(len(q))
            if len(q) < minimum:
                break
            rule_medians.append(float(q.median()))
            rule_iqrs.append(float(q.quantile(.75) - q.quantile(.25)))
        if len(rule_medians) != len(RULES):
            continue
        pooled = pd.to_numeric(g[metric], errors='coerce').replace([np.inf, -np.inf], np.nan).dropna()
        denominator = abs(float(pooled.median()))
        within = float(np.median(rule_iqrs))
        between = float(np.quantile(rule_medians, .75) - np.quantile(rule_medians, .25))
        if denominator <= 0:
            within_pct = between_pct = np.nan
        else:
            within_pct = 100 * within / denominator
            between_pct = 100 * between / denominator
        ratio = between / within if within > 0 else np.nan
        records.append(dict(month=month, metric=metric, within_iqr=within,
                            between_iqr=between, within_pct=within_pct,
                            between_pct=between_pct, ratio=ratio,
                            between_exceeds_within=int(between > within),
                            n_rules=len(RULES), min_n_graphs=min(n_graphs),
                            within_zero=int(within == 0),
                            denom_zero=int(denominator == 0)))
    return records

def latex_table(d):
    def fmt(x, places=1):
        return '--' if not np.isfinite(x) else f'{x:.{places}f}'
    rows = [
        r'\begin{table}[!t]',
        r'\caption{Within- and between-rule variation in monthly contact-network statistics.}',
        r'\label{tab:within-between-rule-variability}',
        r'\centering',
        r'\footnotesize',
        r'\setlength{\tabcolsep}{3pt}',
        r'\renewcommand{\arraystretch}{1.12}',
        r'\begin{tabular}{@{}lrrr@{}}',
        r'\toprule',
        r'Statistic & Within (\%) & Between (\%) & Ratio \\',
        r'\midrule',
    ]
    for _, v in d.iterrows():
        rows.append(f"{v['label']} & {fmt(v['within_pct'])} & {fmt(v['between_pct'])} & {fmt(v['ratio'])} " + r'\\')
    rows += [
        r'\bottomrule', r'\end{tabular}', r'\vspace{2pt}',
        r'\begin{minipage}{\columnwidth}', r'\scriptsize',
        r'For each calendar month, within-rule spread is the median of the',
        r'10 interquartile ranges (IQRs) across 50 shuffled networks;',
        r'between-rule spread is the IQR of the 10 rule medians.',
        r'Both are divided by the monthly pooled synthetic median.',
        r'Entries are medians across months; Ratio is the median monthly',
        r'between/within IQR ratio (not the quotient of reported medians).',
        r'\end{minipage}', r'\end{table}',
    ]
    return '\n'.join(rows) + '\n'

def main():
    a = args_parse()
    p = a.input or (a.root / 'generated/paper_extension/structure/structural_monthly_clean.csv')
    if not p.exists() and a.input is None:
        p = a.root / 'generated/network_stats_batch/network_stats_monthly.csv'
    if not p.exists():
        raise FileNotFoundError(f'Cannot find monthly input: {p}\nUse --input with your aggregated monthly CSV.')
    out = a.output_dir or (a.root / 'generated/paper_extension/within_between_rule_variability_v1')
    out.mkdir(parents=True, exist_ok=True)
    d = load_data(p)
    d = d.loc[d.month.between(a.start_month, a.end_month)].copy()
    expected = sorted(set(pd.period_range(a.start_month, a.end_month, freq='M').astype(str)))
    if len(expected) == 0: raise ValueError('Empty requested month interval')
    monthly = []
    for key, _ in METRICS:
        if key not in d.columns:
            print(f'[SKIP] {key}: unavailable')
            continue
        monthly.extend(calculate(d, key, a.min_graphs))
    if not monthly: raise ValueError('No complete month/rule/metric observations found')
    per_month = pd.DataFrame(monthly)
    per_month.to_csv(out / 'monthly_within_between_spreads.csv', index=False)
    summary = []
    for key, label in METRICS:
        x = per_month.loc[per_month.metric.eq(key)]
        if x.empty: continue
        summary.append(dict(metric=key, label=label, n_months=len(x),
            within_pct=x.within_pct.median(), between_pct=x.between_pct.median(),
            ratio=x.ratio.median(), n_valid_ratio=int(x.ratio.notna().sum()),
            fraction_months_between_gt_within=x.between_exceeds_within.mean(),
            n_zero_within=int(x.within_zero.sum()),
            n_zero_denominator=int(x.denom_zero.sum())))
    tab = pd.DataFrame(summary)
    tab.to_csv(out / 'variability_summary.csv', index=False)
    (out / 'table_within_between_variability.tex').write_text(latex_table(tab), encoding='utf-8')
    issues = []
    for k in tab.itertuples():
        if k.n_months != len(expected):
            issues.append(f'{k.metric}: only {k.n_months}/{len(expected)} eligible months')
        if k.n_zero_within: issues.append(f'{k.metric}: {k.n_zero_within} months with zero median within-rule IQR; ratios undefined there')
        if k.n_zero_denominator: issues.append(f'{k.metric}: {k.n_zero_denominator} months with zero pooled median; percent spreads undefined there')
    if d.scenario.nunique() != 10: issues.append('Dataset does not contain all 10 rules')
    diagnostics = [f'Source: {p}', f'Input rows (synthetic, selected months): {len(d)}',
                   f'Unique graph identities: {d[["scenario","graph"]].drop_duplicates().shape[0]}',
                   f'Expected months: {len(expected)}', f'Rules available: {d.scenario.nunique()}',
                   f'Minimum graphs required per rule-month: {a.min_graphs}',
                   f'Notes: {issues if issues else "All metrics have full month coverage; no zero-IQR or zero-denominator issues."}',
                   'Only aggregate network statistics are processed; no patient records or raw contact events are loaded.']
    (out / 'README_DIAGNOSTICS.txt').write_text('\n'.join(diagnostics)+'\n', encoding='utf-8')
    print(tab[['label', 'n_months', 'within_pct', 'between_pct', 'ratio', 'fraction_months_between_gt_within']].round(2).to_string(index=False))
    print('\n' + '\n'.join(diagnostics))
    print(f'\n[DONE] CSV, diagnostics, and IEEE LaTeX table saved to: {out}')

if __name__ == '__main__': main()
