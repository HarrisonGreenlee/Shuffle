#!/usr/bin/env python3
"""Shuffle March-April 2020 structural/epidemic/capacity EDA (raw-count v2).

Requires the *FINAL* 50x10 REPLAY runs and 72-month network statistics summaries.
Main structural summary: 31/61 March + 30/61 April 2020 monthly metrics.
Sensitivity summary: equal-weight mean of the two months.
Fidelity: weighted/equal averages of MONTH-SPECIFIC ABSOLUTE RELATIVE ERRORS
(not absolute error after averaging months, which would allow cancellation).
Global permutation capacity is a RULE-level characteristic (n=10), entered
from manuscript-rounded values. Do not treat as 500 independent observations.
No graphs are concatenated; two monthly graph measurements are averaged.
"""
from __future__ import annotations
import argparse
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from scipy.stats import spearmanr

SCENARIOS = [
 'Unconstrained Shuffle','Same Year','Month','Year + Month',
 'Weekday + Time of Day','Year + Month + Weekday + Time of Day',
 'DRG','DRG + Weekday + Time of Day','Year + Month + DRG',
 'Year + Month + Weekday + Time of Day + DRG',
]
CAPACITY = {
 'Unconstrained Shuffle':1.00,'Same Year':.83,'Month':.79,'Year + Month':.63,
 'Weekday + Time of Day':.73,'Year + Month + Weekday + Time of Day':.36,
 'DRG':.77,'DRG + Weekday + Time of Day':.51,'Year + Month + DRG':.42,
 'Year + Month + Weekday + Time of Day + DRG':.21,
}
BASELINE='Empirical baseline'
MONTHS=('2020-03','2020-04')
DAYS={'2020-03':31.,'2020-04':30.}
METRICS=('degree_mean','strength_per_day','unweighted_density','num_nodes',
         'connected_components','mean_edge_weight','largest_component_fraction')
OUTCOMES=('median_peak_infectious','median_day60_infectious','median_mean_infectious')


def spearman(x,y):
    a=pd.DataFrame({'x':pd.to_numeric(x,errors='coerce'),
                    'y':pd.to_numeric(y,errors='coerce')}).replace([np.inf,-np.inf],np.nan).dropna()
    if len(a)<5 or a.x.nunique()<3 or a.y.nunique()<3:
        return len(a),np.nan,np.nan
    r,p=spearmanr(a.x,a.y)
    return len(a),float(r),float(p)


def export_plot(fig,path):
    fig.savefig(path.with_suffix('.png'),dpi=230,bbox_inches='tight')
    fig.savefig(path.with_suffix('.pdf'),bbox_inches='tight')
    plt.close(fig)


def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--root',type=Path,default=Path('NHSN_unit_dataset'))
    p.add_argument('--structure-csv',type=Path)
    p.add_argument('--epidemic-csv',type=Path)
    p.add_argument('--output-dir',type=Path)
    p.add_argument('--expected-empirical-peak',type=float,default=207.,
                   help='Sanity check: raw REPLAY empirical median peak (default: 207)')
    p.add_argument('--expected-graphs-per-rule',type=int,default=50)
    p.add_argument('--min-retained-fraction',type=float,default=0.)
    p.add_argument('--primary',choices=['weighted','equal'],default='weighted',
                   help='Which March-April average to use in the primary correlations')
    args=p.parse_args()
    base=args.root/'generated'/'paper_extension'
    sp=args.structure_csv or base/'structure'/'structural_monthly_clean.csv'
    ep=args.epidemic_csv or base/'epidemics_v2_raw'/'epidemic_graph_summary.csv'
    out=args.output_dir or base/'correlation_marapr_eda_v3_raw'
    missing=[str(x) for x in (sp,ep) if not x.is_file()]
    if missing:
        sys.exit('Missing prerequisite CSV(s): '+', '.join(missing))
    out.mkdir(parents=True,exist_ok=True)
    s=pd.read_csv(sp,dtype={'graph':str},low_memory=False)
    e=pd.read_csv(ep,dtype={'graph':str},low_memory=False)
    problems=[]
    def warning(message):
        problems.append(message)
        print('[WARNING]',message,flush=True)
    for name,df,columns in [('structure',s,['scenario','graph','month']),
                             ('epidemics',e,['scenario','graph','median_peak_infectious'])]:
        required=set(columns)-set(df.columns)
        if required:sys.exit(f'{name} missing columns: {sorted(required)}')
    s=s.loc[s.month.astype(str).isin(MONTHS)].copy()
    if s.empty:sys.exit('No March/April 2020 monthly structural rows')
    if 'month_days' in s:
        check=s.month.map(DAYS)
        if not np.allclose(pd.to_numeric(s.month_days,errors='coerce').to_numpy(),check.to_numpy(),atol=1e-6):
            sys.exit('Calendar month durations do not match 31 days for March and 30 for April')
    else:
        warning('No month_days field; deriving 31/30-day weights from calendar month labels')
    if s.duplicated(['scenario','graph','month']).any():
        sys.exit('Structural CSV has duplicate scenario/graph/month keys')
    if e.duplicated(['scenario','graph']).any():
        sys.exit('Epidemic CSV has duplicate scenario/graph keys')
    available=[m for m in METRICS if m in s and pd.to_numeric(s[m],errors='coerce').notna().any()]
    absent=[m for m in METRICS if m not in available]
    if absent: warning('Missing/unpopulated optional structural metrics: '+', '.join(absent))
    for m in available:s[m]=pd.to_numeric(s[m],errors='coerce')
    empirical=s.loc[s.scenario.eq(BASELINE)]
    if len(empirical)!=2 or set(empirical.month)!=set(MONTHS):
        sys.exit('Require exactly one empirical structural row in EACH of March and April 2020')
    emp=empirical.set_index('month')
    if 'num_nodes' in available and empirical.num_nodes.median()<100:
        warning('Empirical monthly node counts <100: these files may be TEST fixtures')
    for m in available:
        ref=s.month.map(emp[m])
        s[f'absolute_relative_error_{m}']=(s[m]-ref).abs()/ref.abs().where(ref.abs()>0,np.nan)
        s[f'signed_relative_error_{m}']=(s[m]-ref)/ref.abs().where(ref.abs()>0,np.nan)
    # Save monthly matched data to permit independent inspection.
    s.to_csv(out/'monthly_matched_with_empirical.csv',index=False)
    # Require March and April for a graph. Do not fill absent months with zero.
    rows=[]
    measures=[m for m in available]+[f'{kind}_{m}' for kind in
                  ('absolute_relative_error','signed_relative_error') for m in available]
    for (scenario,graph),g in s.groupby(['scenario','graph'],sort=False):
        row={'scenario':scenario,'graph':graph,
             'months_available':int(g.month.nunique()),
             'months':','.join(sorted(g.month.astype(str).unique()))}
        both=(len(g)==2 and set(g.month)==set(MONTHS))
        for metric in measures:
            v=pd.to_numeric(g[metric],errors='coerce')
            ok=both and v.notna().all() and np.isfinite(v.to_numpy()).all()
            row[f'weighted_{metric}']=(float(np.average(v,weights=g.month.map(DAYS).astype(float))) if ok else np.nan)
            row[f'equal_{metric}']=(float(v.mean()) if ok else np.nan)
        rows.append(row)
    agg=pd.DataFrame(rows)
    agg.to_csv(out/'structural_marapr_both_averages.csv',index=False)
    empirical_agg=agg.loc[agg.scenario.eq(BASELINE)]
    if len(empirical_agg)!=1:sys.exit('Could not construct the aggregated empirical structural comparison')
    el=e.loc[e.scenario.eq(BASELINE)]
    if len(el)!=1:sys.exit(f'Expected one empirical epidemic row; found {len(el)}')
    actual_peak=float(el.median_peak_infectious.iloc[0])
    if not np.isclose(actual_peak,args.expected_empirical_peak):
        sys.exit(f'RAW RESULTS MISMATCH: empirical median peak {actual_peak:g} != expected {args.expected_empirical_peak:g}; verify input epidemic CSV')
    if 'adjustment_version' in e:
        versions=e.adjustment_version.dropna().astype(str).unique()
        if len(versions)!=1 or not all('v2_raw_infectious_keep_onset' in v for v in versions):
            sys.exit('Refusing mixed/legacy epidemic data: '+repr(versions.tolist())+'; expected raw-count v2 analysis')
    else:
        sys.exit('Epidemic preprocessing version missing; cannot establish raw-count provenance')
    if 'expected_runs' in e and (pd.to_numeric(e.expected_runs,errors='coerce')!=1000).any():
        warning('Some graphs do not report 1,000 scheduled REPLAY runs')
    outcomes=[m for m in OUTCOMES if m in e]
    if 'median_day60_infectious' not in outcomes:
        warning('Missing median_day60_infectious; run updated REPLAY analysis')
    # Keep all structural/epidemic keys and label mismatches.
    synth=agg.loc[agg.scenario.isin(SCENARIOS)].copy()
    ei=e.loc[e.scenario.isin(SCENARIOS)].copy()
    joined=synth.merge(ei,on=['scenario','graph'],how='outer',indicator=True,validate='one_to_one')
    joined['join_status']=joined.pop('_merge').astype(str)
    joined['capacity_global_rounded']=joined.scenario.map(CAPACITY)
    joined['run_fraction']=pd.to_numeric(joined.get('run_fraction',np.nan),errors='coerce')
    joined['eligible']=joined.join_status.eq('both') & joined.months_available.eq(2)
    if args.min_retained_fraction:
        joined['eligible'] &= joined.run_fraction.ge(args.min_retained_fraction)
    for metric in outcomes:
        ref=float(el[metric].iloc[0])
        v=pd.to_numeric(joined[metric],errors='coerce')
        joined[f'epidemic_abs_relerr_{metric}']=(v-ref).abs()/abs(ref) if ref else np.nan
    joined.to_csv(out/'network_level_join.csv',index=False)
    coverage=joined.groupby('scenario').agg(
        rows=('graph','size'),matched=('join_status',lambda x:int((x=='both').sum())),
        eligible=('eligible','sum'),min_months=('months_available','min'),
        median_run_fraction=('run_fraction','median')).reset_index()
    coverage['expected_graphs_per_rule']=args.expected_graphs_per_rule
    coverage.to_csv(out/'coverage.csv',index=False)
    for rule in SCENARIOS:
        n=int(joined.loc[joined.scenario.eq(rule)&joined.eligible].shape[0])
        if n!=args.expected_graphs_per_rule:
            warning(f'{rule}: {n}/{args.expected_graphs_per_rule} eligible graph pairs')
    good=joined.loc[joined.eligible].copy()
    if good.empty:sys.exit('No matched March-April graph and epidemic results')
    # Correlations for both definitions, preserving rule membership.
    records=[]
    def add_correlation(d,weighting,scope,rule,x,y):
        n,rho,pval=spearman(d[x],d[y])
        records.append({'aggregation':weighting,'scope':scope,'rule':rule,'x':x,'y':y,
                        'n_graphs':n,'spearman_rho':rho,'p_value_exploratory':pval})
    for weighting in ('weighted','equal'):
        for metric in available:
            raw=f'{weighting}_{metric}'
            err=f'{weighting}_absolute_relative_error_{metric}'
            for outcome in outcomes:
                y=f'epidemic_abs_relerr_{outcome}'
                add_correlation(good,weighting,'pooled_raw','all',raw,outcome)
                add_correlation(good,weighting,'pooled_abs_fidelity','all',err,y)
                for rule in SCENARIOS:
                    part=good.loc[good.scenario.eq(rule)]
                    add_correlation(part,weighting,'within_rule_raw',rule,raw,outcome)
                    add_correlation(part,weighting,'within_rule_abs_fidelity',rule,err,y)
    pd.DataFrame(records).to_csv(out/'correlations_network_level.csv',index=False)
    # Capacity comparisons have precisely 10 rule-level points, not 500.
    rule_rows=[]
    for rule in SCENARIOS:
        g=good.loc[good.scenario.eq(rule)]
        r={'scenario':rule,'capacity_global_rounded':CAPACITY[rule],'n_graphs':len(g)}
        for weighting in ('weighted','equal'):
            for m in available:
                r[f'{weighting}_median_structure_abs_relerr_{m}']=g[f'{weighting}_absolute_relative_error_{m}'].median()
            for o in outcomes:
                r[f'median_epidemic_abs_relerr_{o}']=g[f'epidemic_abs_relerr_{o}'].median()
                r[f'median_{o}']=pd.to_numeric(g[o],errors='coerce').median()
        rule_rows.append(r)
    rule_table=pd.DataFrame(rule_rows)
    rule_table.to_csv(out/'rule_level_summary.csv',index=False)
    capacity_rows=[]
    dependent=[x for x in rule_table if 'structure_abs_relerr_' in x or x.startswith('median_epidemic_abs_relerr_')]
    for col in dependent:
        n,r,pval=spearman(rule_table.capacity_global_rounded,rule_table[col])
        capacity_rows.append({'x':'capacity_global_rounded','y':col,'n_rules':n,
                              'spearman_rho':r,'p_value_exploratory':pval})
    pd.DataFrame(capacity_rows).to_csv(out/'correlations_capacity_10_rules.csv',index=False)
    # Explicit equal-vs-weighted difference diagnostics.
    sensitivity=[]
    for m in available:
        a=good[f'weighted_{m}']; b=good[f'equal_{m}']
        sensitivity.append({'metric':m,'n_pairs':int((a.notna()&b.notna()).sum()),
                            'median_absolute_difference':float((a-b).abs().median()),
                            'max_absolute_difference':float((a-b).abs().max())})
    pd.DataFrame(sensitivity).to_csv(out/'aggregation_sensitivity.csv',index=False)
    # Two compact plotting targets per epidemic outcome.
    colors=plt.get_cmap('tab10')
    for outcome in outcomes:
        if 'degree_mean' not in available:break
        xx=f'{args.primary}_absolute_relative_error_degree_mean'
        yy=f'epidemic_abs_relerr_{outcome}'
        fig,ax=plt.subplots(figsize=(8,5.4))
        for j,rule in enumerate(SCENARIOS):
            d=good.loc[good.scenario.eq(rule)]
            ax.scatter(d[xx],d[yy],label=rule,color=colors(j),s=22,alpha=.64)
        ax.set(xlabel=f'{args.primary.capitalize()} March-April absolute relative degree error',
               ylabel=f'Absolute relative epidemic error: {outcome}',
               title='Structural vs. epidemic fidelity (one point per graph)')
        ax.grid(alpha=.18)
        ax.legend(fontsize=7,bbox_to_anchor=(1.02,1),loc='upper left')
        export_plot(fig,out/f'figure_{args.primary}_degree_error_vs_{outcome}')
        col=f'median_epidemic_abs_relerr_{outcome}'
        fig,ax=plt.subplots(figsize=(7.4,4.8))
        ax.scatter(rule_table.capacity_global_rounded,rule_table[col],s=48)
        for _,r in rule_table.iterrows():
            ax.annotate(r.scenario.replace('Year + Month + Weekday + Time of Day + DRG','All constraints'),
                        (r.capacity_global_rounded,r[col]),fontsize=6,xytext=(4,4),textcoords='offset points')
        ax.set(xlabel='Global normalized log permutation capacity (10 rules)',
               ylabel=f'Median absolute relative error: {outcome}',
               title='Rule-level capacity vs. epidemic error')
        ax.grid(alpha=.18)
        export_plot(fig,out/f'figure_capacity_vs_{outcome}')
    diagnostics=[
        f'Structure source: {sp}',f'Epidemic source: {ep}',
        f'Output directory: {out}',
        'Structural months: March 2020 (31 days) and April 2020 (30 days)',
        f'Primary averaging: {args.primary}',
        'Both weighted (31/61, 30/61) and equal (1/2, 1/2) summaries are exported.',
        'Fidelity is calculated within each calendar month first, then averaged; no signed-error cancellation.',
        'Monthly patient count means average patients PRESENT IN EACH MONTH, not 61-day unique patients.',
        'Monthly density/components are averaged monthly statistics, NOT statistics of a merged two-month graph.',
        'March-April is an approximation to the 61-day REPLAY time horizon, not a 4-hour network summary.',
        f'Empirical peak: {actual_peak:g} (expected {args.expected_empirical_peak:g})',
        f'Eligible network pairs: {len(good)}',
        'Capacities are rounded manuscript-level values; use full-precision pool-based capacity for final analysis.',
        'Global capacity has only 10 rule-level distinct observations.',
        'Pooled graph correlations may reflect differences BETWEEN rules; inspect within-rule results.',
        'Exploratory p-values are unadjusted and not evidence of causality.',
        *('WARNING: '+w for w in problems)
    ]
    (out/'README_DIAGNOSTICS.txt').write_text('\n'.join(diagnostics)+'\n',encoding='utf8')
    print('\n'.join(diagnostics))
    print('Saved:',out)
    print('Send back the entire output folder as ZIP, especially README_DIAGNOSTICS.txt, coverage.csv,')
    print('rule_level_summary.csv, correlations_network_level.csv, correlations_capacity_10_rules.csv.')

if __name__=='__main__':
    main()
