#!/usr/bin/env python3
"""Shuffle temporal-aggregation sensitivity analysis (final EDA stage).

Reads ONLY aggregate graph-level results created by shuffle_correlation_marapr_eda.py:
  ROOT/generated/paper_extension/correlation_marapr_eda_v3_raw/
      monthly_matched_with_empirical.csv
      network_level_join.csv
      README_DIAGNOSTICS.txt

Produces aggregate, privacy-conscious CSV reports. No raw patient movements,
patient IDs, edge lists, or REPLAY per-simulation records are read or exported.

Tests rule-conditioned *rank* associations for four structural time summaries:
  2020-03, 2020-04, equal (50/50), and calendar-day weighted (31/61, 30/61).
Structural metrics: mean strength/day, mean degree (primary hypotheses).
Outcomes: graph-level median epidemic peak and median day-60 infectious count.
Two forms: raw structure vs epidemic outcome, and structural absolute relative
error vs epidemic absolute relative error.

The empirical denominator is computed for each calendar month *before* errors
are averaged. For missing/zero empirical denominators, errors become NaN rather
than silently replacing the denominator with 1.

Statistical inference is descriptive/conditional on these particular Shuffle
rules and graphs, not independent hospital replication or evidence of causality.
"""
from __future__ import annotations
import argparse
from pathlib import Path
import sys
import math
import numpy as np
import pandas as pd
from scipy.stats import rankdata, spearmanr

RULES = [
 'Unconstrained Shuffle', 'Same Year', 'Month', 'Year + Month',
 'Weekday + Time of Day', 'Year + Month + Weekday + Time of Day',
 'DRG', 'DRG + Weekday + Time of Day', 'Year + Month + DRG',
 'Year + Month + Weekday + Time of Day + DRG',
]
METRICS = ['strength_per_day','degree_mean']
OUTCOMES = ['median_peak_infectious','median_day60_infectious']
WINDOWS = ['march','april','equal','weighted']
DAY_WEIGHTS = {'march':31., 'april':30.}


def rank_corr(groups):
    """Pooled correlation of centered *within-rule ranks* (not partial Spearman)."""
    xy=[]
    for x,y in groups:
        if len(x)<4:
            continue
        a=rankdata(x,method='average');b=rankdata(y,method='average')
        xy.append((a-a.mean(),b-b.mean()))
    if not xy: return np.nan
    den=math.sqrt(sum(float(a@a) for a,b in xy)*sum(float(b@b) for a,b in xy))
    return float(sum(float(a@b) for a,b in xy)/den) if den>0 else np.nan


def groups_for(df,x,y):
    groups=[]
    for rule in RULES:
        g=df.loc[df.scenario.eq(rule),[x,y]].apply(pd.to_numeric,errors='coerce')
        g=g.replace([np.inf,-np.inf],np.nan).dropna()
        if len(g)>=4: groups.append((g[x].to_numpy(float),g[y].to_numpy(float)))
    return groups


def calculate_test(groups,rng,nperm,nboot):
    estimate=rank_corr(groups)
    if not np.isfinite(estimate):return estimate,np.nan,np.nan,np.nan
    cr=[]
    for x,y in groups:
        a=rankdata(x,method='average');b=rankdata(y,method='average')
        cr.append((a-a.mean(),b-b.mean()))
    den=math.sqrt(sum(float(a@a) for a,b in cr)*sum(float(b@b) for a,b in cr))
    if den==0: return estimate,np.nan,np.nan,np.nan
    extreme=0
    for _ in range(nperm):
        val=sum(float(a@rng.permutation(b)) for a,b in cr)/den
        if abs(val)>=abs(estimate)-1e-12:extreme+=1
    p=(extreme+1)/(nperm+1)
    boot=np.empty(nboot)
    for i in range(nboot):
        sample=[]
        for x,y in groups:
            take=rng.integers(0,len(x),len(x))
            sample.append((x[take],y[take]))
        boot[i]=rank_corr(sample)
    boot=boot[np.isfinite(boot)]
    lo,hi=np.quantile(boot,[.025,.975]) if len(boot)>20 else (np.nan,np.nan)
    return float(estimate),float(p),float(lo),float(hi)


def bh(pvals):
    p=np.asarray(pvals,float);out=np.full(len(p),np.nan)
    ii=np.where(np.isfinite(p))[0]
    if len(ii):
        order=ii[np.argsort(p[ii])]
        values=p[order]*len(order)/np.arange(1,len(order)+1)
        out[order]=np.minimum(1,np.minimum.accumulate(values[::-1])[::-1])
    return out


def parse():
    ap=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--root',type=Path,default=Path('NHSN_unit_dataset'))
    ap.add_argument('--input-dir',type=Path,help='correlation_marapr_eda_v3_raw folder override')
    ap.add_argument('--output-dir',type=Path,help='Output folder override')
    ap.add_argument('--permutations',type=int,default=9999)
    ap.add_argument('--bootstrap',type=int,default=2000)
    ap.add_argument('--seed',type=int,default=20260301)
    ap.add_argument('--skip-empirical-peak-check',action='store_true',help='Only for independent test fixtures')
    return ap.parse_args()


def main():
    args=parse()
    if args.permutations<99 or args.bootstrap<100:sys.exit('Require --permutations >= 99, --bootstrap >= 100')
    inp=args.input_dir or args.root/'generated'/'paper_extension'/'correlation_marapr_eda_v3_raw'
    out=args.output_dir or inp.parent/'correlation_temporal_sensitivity_v5_raw'
    mpath=inp/'monthly_matched_with_empirical.csv'
    gpath=inp/'network_level_join.csv'
    for path in (mpath,gpath):
        if not path.is_file():sys.exit(f'Missing {path}. Restore the FIRST-stage EDA folder.')
    diagnostic=(inp/'README_DIAGNOSTICS.txt').read_text(encoding='utf-8',errors='replace') if (inp/'README_DIAGNOSTICS.txt').exists() else ''
    if not args.skip_empirical_peak_check and 'Empirical peak: 207 (expected 207)' not in diagnostic:
        sys.exit('Raw empirical peak=207 validation missing from first-stage README_DIAGNOSTICS.txt. Stop to verify results.')
    if not args.skip_empirical_peak_check and 'epidemics_v2_raw' not in diagnostic:
        sys.exit('First-stage diagnostics do not identify raw-count epidemic source.')
    monthly=pd.read_csv(mpath,dtype={'graph':str},low_memory=False)
    graphs=pd.read_csv(gpath,dtype={'graph':str},low_memory=False)
    required_g={'scenario','graph','eligible','join_status',*OUTCOMES,
                'epidemic_abs_relerr_median_peak_infectious',
                'epidemic_abs_relerr_median_day60_infectious'}
    required_m={'scenario','graph','month','month_days',*METRICS,
                *['absolute_relative_error_'+k for k in METRICS]}
    for name,d,cols in [('network_level_join',graphs,required_g),('monthly_matched_with_empirical',monthly,required_m)]:
        if missing:=cols-set(d.columns):sys.exit(f'{name}: missing columns {sorted(missing)}')
    if not args.skip_empirical_peak_check and ('adjustment_version' not in graphs or not graphs.loc[graphs.scenario.isin(RULES), 'adjustment_version'].astype(str).str.contains('v2_raw_infectious_keep_onset', regex=False).all()):
        sys.exit('Refusing mixed or legacy-adjusted epidemic inputs; expected v2 raw infectious prevalence.')
    if graphs.duplicated(['scenario','graph']).any():sys.exit('Duplicate graph identifiers in network_level_join.csv')
    if monthly.duplicated(['scenario','graph','month']).any():sys.exit('Duplicate scenario+graph+month in monthly CSV')
    keep=graphs.eligible.astype(str).str.lower().isin(['true','1','yes']) & graphs.scenario.isin(RULES)
    graphs=graphs.loc[keep].copy()
    if not (graphs.groupby('scenario').size().reindex(RULES,fill_value=0)==50).all():
        sys.exit('Expected exactly 50 eligible graphs for every one of the ten Shuffle rules')
    if graphs['join_status'].astype(str).str.lower().str.contains('unmatched|missing|error').any():
        sys.exit('Graph-level join_status has unmatched/missing/error rows')
    monthly=monthly.loc[monthly.month.isin(['2020-03','2020-04']) & monthly.scenario.isin(RULES)].copy()
    # Strict monthly duration check and graph-level coverage check.
    for month,expected in [('2020-03',31),('2020-04',30)]:
        q=monthly.loc[monthly.month.eq(month)]
        days=pd.to_numeric(q.month_days,errors='coerce')
        if len(q)!=500 or not days.eq(expected).all():
            sys.exit(f'Month {month} has {len(q)} graph rows, expected 500; or invalid calendar-day lengths')
    key=['scenario','graph']
    for month in ('2020-03','2020-04'):
        ids=monthly.loc[monthly.month.eq(month),key]
        if len(graphs.merge(ids,on=key,how='inner'))!=500:
            sys.exit(f'Unmatched graphs in {month}')
    merged=graphs[key+OUTCOMES+['epidemic_abs_relerr_'+o for o in OUTCOMES]].copy()
    for month,tag in [('2020-03','march'),('2020-04','april')]:
        q=monthly.loc[monthly.month.eq(month),key+METRICS+['absolute_relative_error_'+m for m in METRICS]].copy()
        q=q.rename(columns={m:f'{tag}_{m}' for m in METRICS} |
                     {'absolute_relative_error_'+m:f'{tag}_absolute_relative_error_{m}' for m in METRICS})
        merged=merged.merge(q,on=key,how='left',validate='one_to_one')
    for metric in METRICS:
        for col in (metric,'absolute_relative_error_'+metric):
            a=pd.to_numeric(merged['march_'+col],errors='coerce')
            b=pd.to_numeric(merged['april_'+col],errors='coerce')
            merged['equal_'+col]=(a+b)/2.
            merged['weighted_'+col]=(31*a+30*b)/61.
    out.mkdir(parents=True,exist_ok=True)
    rng=np.random.default_rng(args.seed)
    rows=[]; within=[]
    for flavor in ['raw','absolute_error']:
        for metric in METRICS:
            for outcome in OUTCOMES:
                y=outcome if flavor=='raw' else 'epidemic_abs_relerr_'+outcome
                for window in WINDOWS:
                    x=f'{window}_{metric}' if flavor=='raw' else f'{window}_absolute_relative_error_{metric}'
                    pairs=merged[[x,y]].apply(pd.to_numeric,errors='coerce').replace([np.inf,-np.inf],np.nan).dropna()
                    pooled=(float(spearmanr(pairs[x],pairs[y]).statistic)
                            if len(pairs)>=5 and pairs[x].nunique()>2 and pairs[y].nunique()>2 else np.nan)
                    groups=groups_for(merged,x,y)
                    stat,p,lo,hi=calculate_test(groups,rng,args.permutations,args.bootstrap)
                    rows.append({'flavor':flavor,'metric':metric,'outcome':outcome,'window':window,
                                 'n_graphs':len(pairs),'n_rules':len(groups),
                                 'pooled_spearman_rho':pooled,
                                 'rule_conditioned_centered_rank_rho':stat,
                                 'permutation_p_two_sided':p,'bootstrap_CI95_low':lo,'bootstrap_CI95_high':hi})
                    for rule in RULES:
                        g=merged.loc[merged.scenario.eq(rule),[x,y]].apply(pd.to_numeric,errors='coerce').dropna()
                        rho=(float(spearmanr(g[x],g[y]).statistic)
                             if len(g)>=5 and g[x].nunique()>2 and g[y].nunique()>2 else np.nan)
                        within.append({'flavor':flavor,'metric':metric,'outcome':outcome,'window':window,
                                       'rule':rule,'n_graphs':len(g),'within_rule_spearman_rho':rho})
                    print(f'{flavor:14s} {metric:16s} {outcome:26s} {window:8s} '
                          f'conditional rho={stat:+.3f} p={p:.5f}',flush=True)
    results=pd.DataFrame(rows)
    results['q_BH_all_32_exploratory_tests']=bh(results.permutation_p_two_sided)
    results['q_BH_four_windows_per_relationship']=np.nan
    for _,inds in results.groupby(['flavor','metric','outcome']).groups.items():
        results.loc[list(inds),'q_BH_four_windows_per_relationship']=bh(results.loc[list(inds),'permutation_p_two_sided'])
    results.to_csv(out/'temporal_sensitivity_primary_associations.csv',index=False)
    pd.DataFrame(within).to_csv(out/'within_rule_temporal_sensitivity.csv',index=False)
    # Show whether key qualitative associations survive alternative time aggregations.
    stability=[]
    for (flavor,metric,outcome),g in results.groupby(['flavor','metric','outcome'],sort=False):
        allpositive=g.rule_conditioned_centered_rank_rho.gt(0).all()
        weighted=g.set_index('window').loc['weighted']
        stability.append({'flavor':flavor,'metric':metric,'outcome':outcome,
            'weighted_rho':weighted.rule_conditioned_centered_rank_rho,
            'march_rho':float(g.set_index('window').loc['march','rule_conditioned_centered_rank_rho']),
            'april_rho':float(g.set_index('window').loc['april','rule_conditioned_centered_rank_rho']),
            'equal_rho':float(g.set_index('window').loc['equal','rule_conditioned_centered_rank_rho']),
            'min_rho':g.rule_conditioned_centered_rank_rho.min(),
            'max_rho':g.rule_conditioned_centered_rank_rho.max(),
            'all_four_positive':bool(allpositive),
            'all_four_q05_within_relationship':bool(g.q_BH_four_windows_per_relationship.le(.05).all()),
            'all_four_bootstrap_CI_exclude_zero':bool(((g.bootstrap_CI95_low>0) | (g.bootstrap_CI95_high<0)).all())})
    pd.DataFrame(stability).to_csv(out/'temporal_robustness_summary.csv',index=False)
    coverage=pd.DataFrame({'rule':RULES,'n_graphs':[int(graphs.scenario.eq(r).sum()) for r in RULES],
                           'n_march':[int(monthly.loc[monthly.month.eq('2020-03'),'scenario'].eq(r).sum()) for r in RULES],
                           'n_april':[int(monthly.loc[monthly.month.eq('2020-04'),'scenario'].eq(r).sum()) for r in RULES]})
    coverage.to_csv(out/'coverage.csv',index=False)
    checks=[
        'Shuffle temporal sensitivity EDA — aggregate data only',
        f'Input monthly: {mpath}',f'Input graph-level: {gpath}',
        f'Matched generated networks: {len(graphs)}; ten rules x 50 graphs',
        'Structural windows: March 2020; April 2020; equal mean; day-weighted mean (31/61 + 30/61).',
        'Absolute relative structural errors calculated against empirical separately per month, then averaged.',
        'Four primary metric/outcome combinations tested in both raw and absolute-fidelity space = 8 relationships.',
        'Four windows per relationship = 32 exploratory tests. BH q values for all 32 and within each set of four.',
        'Association statistic = pooled correlation of rule-centered within-rule ranks, NOT partial Spearman.',
        'Permutations shuffle epidemic outcome ranks only within each rule; stratified bootstrap resamples graphs within rule.',
        f'Permutation replicates per test: {args.permutations}; stratified bootstrap replicates per test: {args.bootstrap}.',
        'Correlations describe conditional associations, not prediction validity or causality.',
        'The ten rules share one source dataset and are not ten independent hospitals.',
        'March+April structure is a monthly aggregate approximation to REPLAY, not a 4-hour time-resolved representation.',
        'Only aggregated correlation/summary CSVs are written; no raw patient sequence or edge records exported.',
        'Empirical peak=207 (raw-count) first-stage diagnostics '+('bypassed' if args.skip_empirical_peak_check else 'verified'),
        'IMPORTANT: day-60 outcomes use raw infectious counts and are exposure-conditioned according to upstream pipeline.',
    ]
    (out/'README_DIAGNOSTICS.txt').write_text('\n'.join(checks)+'\n',encoding='utf-8')
    print('\n[DONE] Temporal sensitivity analyses saved to:',out.resolve())
    print('Files: README_DIAGNOSTICS.txt; coverage.csv; temporal_sensitivity_primary_associations.csv;')
    print('       temporal_robustness_summary.csv; within_rule_temporal_sensitivity.csv')
    print('Please ZIP this output folder and share it for interpretation.')

if __name__=='__main__':
    main()
