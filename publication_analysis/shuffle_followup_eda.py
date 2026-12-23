#!/usr/bin/env python3
"""Shuffle EDA phase 2: rule effects and rule-adjusted structure/epidemic relations.

Input: correlation_marapr_eda_v3_raw/network_level_join.csv (corrected raw-count stage 1).
Only graph-level aggregated measurements are used. No patient sequences, contacts,
or raw simulation files are opened. Produces aggregate summaries and figures.

Key cautions:
- 50 generated graphs per rule are experimental realizations, not independent hospitals.
- Global permutation capacity has 10 rule-level values, not 500 observations.
- Correlations here describe associations, not causation or external validation.
- March/April monthly summaries are NOT a reconstructed 61-day contact graph.
"""
from __future__ import annotations
import argparse
import math
from pathlib import Path
import sys
import numpy as np
import pandas as pd
from scipy.stats import kruskal, rankdata, spearmanr
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

RULES = [
 'Unconstrained Shuffle', 'Same Year', 'Month', 'Year + Month',
 'Weekday + Time of Day', 'Year + Month + Weekday + Time of Day',
 'DRG', 'DRG + Weekday + Time of Day', 'Year + Month + DRG',
 'Year + Month + Weekday + Time of Day + DRG',
]
SHORT = ['Unconstrained','Year','Month','Year + Month','Weekday + ToD',
         'Y + M + W + ToD','DRG','DRG + W + ToD','Y + M + DRG','All constraints']
LABELS = dict(zip(RULES,SHORT))
METRICS = {
 'degree_mean':'Mean degree',
 'strength_per_day':'Mean strength/day',
 'unweighted_density':'Unweighted density',
 'num_nodes':'Monthly patient count',
 'connected_components':'Connected components',
 'mean_edge_weight':'Mean edge weight',
 'largest_component_fraction':'Largest-component fraction',
}
OUTCOMES={
 'median_peak_infectious':'Median epidemic peak',
 'median_day60_infectious':'Median day-60 infectious',
 'median_mean_infectious':'Median mean infectious',
}
# Restricted primary hypotheses: duration-weighted structure vs peak and late prevalence.
PRIMARY_PAIRS = [
 ('strength_per_day','median_peak_infectious'),
 ('degree_mean','median_peak_infectious'),
 ('strength_per_day','median_day60_infectious'),
 ('degree_mean','median_day60_infectious'),
]

def bh_fdr(values):
    arr=np.asarray(values,dtype=float)
    result=np.full(len(arr),np.nan)
    ix=np.where(np.isfinite(arr))[0]
    if len(ix):
        order=ix[np.argsort(arr[ix])]
        corrected=arr[order]*len(ix)/np.arange(1,len(ix)+1)
        result[order]=np.minimum(1,np.minimum.accumulate(corrected[::-1])[::-1])
    return result

def corr(x,y):
    a=pd.DataFrame({'x':pd.to_numeric(x,errors='coerce'),
                    'y':pd.to_numeric(y,errors='coerce')}).replace([np.inf,-np.inf],np.nan).dropna()
    if len(a)<5 or a.x.nunique()<3 or a.y.nunique()<3:
        return len(a),np.nan,np.nan
    res=spearmanr(a.x,a.y)
    return len(a),float(res.statistic),float(res.pvalue)

def conditional_rank_correlation(groups):
    """Spearman-type within-rule association, by centering ranks WITHIN each rule.

    The statistic is the Pearson correlation of within-rule centered ranks,
    pooled over rules; it is NOT a partial correlation on uncentered ranks.
    """
    xv=[]; yv=[]
    for a,b in groups:
        if len(a)<4: continue
        ar=rankdata(a,method='average'); br=rankdata(b,method='average')
        ar=ar-ar.mean(); br=br-br.mean()
        xv.append(ar); yv.append(br)
    if not xv:return np.nan
    xall=np.concatenate(xv); yall=np.concatenate(yv)
    denom=np.linalg.norm(xall)*np.linalg.norm(yall)
    return float(np.dot(xall,yall)/denom) if denom else np.nan

def get_groups(df,x,y):
    groups=[]
    for rule in RULES:
        subset=df.loc[df.scenario.eq(rule),[x,y]].apply(pd.to_numeric,errors='coerce')
        subset=subset.replace([np.inf,-np.inf],np.nan).dropna()
        if len(subset)>3:
            groups.append((subset[x].to_numpy(float),subset[y].to_numpy(float)))
    return groups

def conditional_test(groups, rng, permutations, bootstrap):
    obs=conditional_rank_correlation(groups)
    if not np.isfinite(obs):return obs,np.nan,np.nan,np.nan
    # Center ranks ONCE. Permutation of observations simply permutes ranks.
    centered=[]
    for x,y in groups:
        rx=rankdata(x,method='average'); ry=rankdata(y,method='average')
        centered.append((rx-rx.mean(), ry-ry.mean()))
    denominator=math.sqrt(sum(float(np.dot(a,a)) for a,_ in centered) *
                          sum(float(np.dot(b,b)) for _,b in centered))
    count=0
    for _ in range(permutations):
        v=sum(float(np.dot(a,rng.permutation(b))) for a,b in centered)/denominator
        if abs(v)>=abs(obs)-1e-12:count+=1
    p=(count+1)/(permutations+1)
    # Stratified graph-level bootstrap. Descriptive CI conditional on rule labels.
    sims=[]
    for _ in range(bootstrap):
        samples=[]
        for x,y in groups:
            ix=rng.integers(0,len(x),size=len(x))
            samples.append((x[ix],y[ix]))
        sims.append(conditional_rank_correlation(samples))
    valid=np.asarray(sims,dtype=float)
    valid=valid[np.isfinite(valid)]
    lo,hi=(np.quantile(valid,[.025,.975]) if len(valid)>10 else (np.nan,np.nan))
    return obs,float(p),float(lo),float(hi)

def save(fig,path):
    fig.savefig(path.with_suffix('.png'),dpi=210,bbox_inches='tight')
    fig.savefig(path.with_suffix('.pdf'),bbox_inches='tight')
    plt.close(fig)

def main():
    ap=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--root',type=Path,default=Path('NHSN_unit_dataset'))
    ap.add_argument('--input',type=Path,help='Override network_level_join.csv path')
    ap.add_argument('--output-dir',type=Path)
    ap.add_argument('--permutations',type=int,default=999,
                    help='Within-rule permutation replicates per primary association')
    ap.add_argument('--bootstrap',type=int,default=300,
                    help='Stratified graph bootstrap replicates per primary association')
    ap.add_argument('--seed',type=int,default=20260301)
    ap.add_argument('--aggregation',choices=['weighted','equal'],default='weighted')
    args=ap.parse_args()
    if args.permutations<99 or args.bootstrap<100:sys.exit('Require >=99 permutations and >=100 bootstrap replicates')
    inp=args.input or args.root/'generated'/'paper_extension'/'correlation_marapr_eda_v3_raw'/'network_level_join.csv'
    out=args.output_dir or inp.parent.parent/'correlation_rule_followup_v4_raw'
    if not inp.is_file():sys.exit(f'Missing input: {inp}\nRun shuffle_correlation_marapr_eda_v2.py first.')
    df=pd.read_csv(inp,dtype={'graph':str},low_memory=False)
    required={'scenario','graph','eligible','median_peak_infectious','capacity_global_rounded','join_status'}
    missing=required-set(df.columns)
    if missing:sys.exit(f'Missing required fields: {sorted(missing)}')
    if df.duplicated(['scenario','graph']).any():sys.exit('Duplicate scenario/graph in input; refuse to proceed')
    eligible=df.eligible.astype(str).str.lower().isin(('true','1','yes'))
    data=df.loc[eligible & df.scenario.isin(RULES)].copy()
    counts=data.groupby('scenario').size().reindex(RULES,fill_value=0)
    if not (counts==50).all():sys.exit('Expected 50 eligible graphs for EACH of 10 rules; found '+str(counts.to_dict()))
    # This file is already graph-level and does not itself carry the empirical peak.
    # Require that the first-stage report verified the corresponding baseline.
    report=inp.parent/'README_DIAGNOSTICS.txt'
    diagnostics=report.read_text(encoding='utf-8',errors='replace') if report.exists() else ''
    if 'Empirical peak: 207 (expected 207)' not in diagnostics:
        sys.exit('First-stage raw empirical peak=207 validation not found in '+str(report)+'. Verify before running.')
    if 'epidemics_v2_raw' not in diagnostics:
        sys.exit('First-stage diagnostics do not identify raw-count epidemic input: '+str(report))
    if 'adjustment_version' not in data or not data['adjustment_version'].astype(str).str.contains('v2_raw_infectious_keep_onset', regex=False).all():
        sys.exit('Refusing mixed or legacy-adjusted epidemic inputs; expected v2 raw infectious prevalence.')
    for rule,g in data.groupby('scenario'):
        c=pd.to_numeric(g.capacity_global_rounded,errors='coerce').dropna().unique()
        if len(c)!=1:sys.exit('Global capacity must be constant within each rule: '+rule)
    metrics=[k for k in METRICS if args.aggregation+'_'+k in data and
             pd.to_numeric(data[args.aggregation+'_'+k],errors='coerce').notna().sum()>0]
    outcomes=[k for k in OUTCOMES if k in data and data[k].notna().sum()>0]
    if not metrics or not outcomes:sys.exit('No structural metrics or epidemic outcomes in input')
    out.mkdir(parents=True,exist_ok=True)
    rng=np.random.default_rng(args.seed)
    # Rule-level distribution profiles, rather than an arbitrary inferred rule ranking.
    profile=[]
    analysis_columns=[(args.aggregation+'_'+k,'raw_structure',METRICS[k]) for k in metrics]
    analysis_columns += [(args.aggregation+'_absolute_relative_error_'+k,'structural_abs_error',METRICS[k])
                        for k in metrics if args.aggregation+'_absolute_relative_error_'+k in data]
    analysis_columns += [(k,'raw_epidemic',OUTCOMES[k]) for k in outcomes]
    analysis_columns += [('epidemic_abs_relerr_'+k,'epidemic_abs_error',OUTCOMES[k])
                        for k in outcomes if 'epidemic_abs_relerr_'+k in data]
    for rule in RULES:
        group=data.loc[data.scenario.eq(rule)]
        for column,kind,label in analysis_columns:
            values=pd.to_numeric(group[column],errors='coerce').replace([np.inf,-np.inf],np.nan).dropna()
            profile.append({'rule':rule,'short_rule':LABELS[rule], 'capacity_global_rounded':float(group.capacity_global_rounded.iloc[0]),
                            'kind':kind,'metric':column,'description':label,'n_graphs':len(values),
                            'median':values.median(),'q25':values.quantile(.25),'q75':values.quantile(.75),
                            'mean':values.mean(),'std':values.std()})
    profile=pd.DataFrame(profile)
    profile.to_csv(out/'rule_metric_profiles.csv',index=False)
    # Between-rule heterogeneity: Kruskal-Wallis + eta-like rank effect (epsilon^2).
    heterogeneity=[]
    for col,kind,label in analysis_columns:
        groups=[pd.to_numeric(data.loc[data.scenario.eq(rule),col],errors='coerce').dropna().to_numpy(float)
                for rule in RULES]
        if min(map(len,groups))<5:continue
        if len(np.unique(np.concatenate(groups)))<2:continue
        result=kruskal(*groups)
        n=sum(map(len,groups)); k=len(groups)
        eps=max(0.,(float(result.statistic)-k+1)/(n-k))
        heterogeneity.append({'metric':col,'kind':kind,'description':label,
                              'n_graphs':n,'n_rules':k,'kruskal_H':float(result.statistic),
                              'p_value_exploratory':float(result.pvalue),
                              'epsilon_squared_rank_effect':eps})
    h=pd.DataFrame(heterogeneity)
    if len(h):h['q_value_BH_within_all_scanned_metrics']=bh_fdr(h.p_value_exploratory)
    h.to_csv(out/'between_rule_heterogeneity.csv',index=False)
    # Primary rule-conditioned structure/epidemic tests, raw & fidelity (8 preplanned tests).
    primary=[]
    for metric,outcome in PRIMARY_PAIRS:
        if metric not in metrics or outcome not in outcomes:continue
        for flavor in ('raw','abs_fidelity'):
            x=(args.aggregation+'_'+metric if flavor=='raw' else
               args.aggregation+'_absolute_relative_error_'+metric)
            y=(outcome if flavor=='raw' else 'epidemic_abs_relerr_'+outcome)
            if x not in data or y not in data:continue
            groups=get_groups(data,x,y)
            obs,p,lo,hi=conditional_test(groups,rng,args.permutations,args.bootstrap)
            n,pooled,pooled_p=corr(data[x],data[y])
            within=[]
            for rule in RULES:
                g=data.loc[data.scenario.eq(rule)]
                _,r,_=corr(g[x],g[y]);within.append(r)
            primary.append({'type':flavor,'structural_metric':metric,'epidemic_outcome':outcome,
                            'n_graphs':n,'n_rules':len(groups),
                            'pooled_spearman_rho':pooled,
                            'within_rule_centered_rank_rho':obs,
                            'within_rule_permutation_p':p,
                            'within_rule_bootstrap_ci_low':lo,'within_rule_bootstrap_ci_high':hi,
                            'median_of_within_rule_spearman_rho':float(np.nanmedian(within)),
                            'rules_positive_within_rho':sum(np.isfinite(within)&(np.asarray(within)>0))})
    primary=pd.DataFrame(primary)
    if len(primary):primary['q_value_BH_8_primary_tests']=bh_fdr(primary.within_rule_permutation_p)
    primary.to_csv(out/'primary_rule_adjusted_associations.csv',index=False)
    # All structural-epidemic correlations within each rule, descriptive only.
    byrule=[]
    for metric in metrics:
        for outcome in outcomes:
            for flavor in ('raw','abs_fidelity'):
                x=(args.aggregation+'_'+metric if flavor=='raw' else
                   args.aggregation+'_absolute_relative_error_'+metric)
                y=(outcome if flavor=='raw' else 'epidemic_abs_relerr_'+outcome)
                if x not in data or y not in data:continue
                for rule in RULES:
                    g=data.loc[data.scenario.eq(rule)]
                    n,r,p=corr(g[x],g[y])
                    byrule.append({'type':flavor,'rule':rule,'structural_metric':metric,
                                   'epidemic_outcome':outcome,'n_graphs':n,
                                   'rho':r,'p_value_exploratory':p})
    byrule=pd.DataFrame(byrule)
    byrule.to_csv(out/'within_rule_correlations_all_exploratory.csv',index=False)
    # Figure 1: which metric errors each rule has, benchmarked independently.
    selected=[m for m in ['degree_mean','strength_per_day','unweighted_density','mean_edge_weight','num_nodes'] if m in metrics]
    if selected:
        matrix=np.array([[profile.loc[(profile.rule.eq(rule)) &
                           (profile.metric.eq(args.aggregation+'_absolute_relative_error_'+m)),'median'].iloc[0]
                          for m in selected] for rule in RULES],dtype=float)
        fig,ax=plt.subplots(figsize=(8.6,5.2))
        im=ax.imshow(100*matrix,cmap='YlOrRd',aspect='auto',vmin=0)
        ax.set_yticks(range(len(RULES)),SHORT,fontsize=8)
        ax.set_xticks(range(len(selected)),[METRICS[m] for m in selected],rotation=28,ha='right',fontsize=8)
        for i in range(len(RULES)):
            for j in range(len(selected)):
                ax.text(j,i,f'{100*matrix[i,j]:.1f}',ha='center',va='center',fontsize=7.5,
                        color='white' if 100*matrix[i,j]>max(10,float(np.nanpercentile(100*matrix,70))) else '#222222')
        fig.colorbar(im,ax=ax,label='Median absolute relative deviation from empirical (%)',fraction=.036,pad=.03)
        ax.set_title('How Shuffle rules differ in structural fidelity',fontsize=11)
        save(fig,out/'figure_rule_structural_fidelity_heatmap')
    # Figure 2: primary pooled/conditional contrast.
    if len(primary):
        subset=primary.loc[primary.type.eq('raw')].copy()
        fig,ax=plt.subplots(figsize=(7.9,3.8))
        y=np.arange(len(subset)); wd=.32
        ax.barh(y-wd/2,subset.pooled_spearman_rho,wd,label='Pooled (all 500)')
        ax.barh(y+wd/2,subset.within_rule_centered_rank_rho,wd,label='Rule-conditioned')
        names=[f'{METRICS[r.structural_metric]} vs. {OUTCOMES[r.epidemic_outcome]}' for _,r in subset.iterrows()]
        ax.set_yticks(y,names,fontsize=8); ax.invert_yaxis()
        ax.axvline(0,color='#555',lw=.7)
        ax.set(xlim=(-1,1),xlabel='Rank association (descriptive)',
               title='Pooled versus within-rule structural–epidemic associations')
        ax.legend(fontsize=8,loc='lower right');ax.grid(axis='x',alpha=.15)
        save(fig,out/'figure_pooled_vs_rule_conditioned')
    # Figure 3: raw vs fidelity associations in faceted scatter, color by rule.
    if 'strength_per_day' in metrics and 'median_peak_infectious' in outcomes:
        fig,axs=plt.subplots(1,2,figsize=(10,4.2),layout='constrained')
        for i,rule in enumerate(RULES):
            g=data.loc[data.scenario.eq(rule)]
            for ax,x,y in [(axs[0],args.aggregation+'_strength_per_day','median_peak_infectious'),
                           (axs[1],args.aggregation+'_absolute_relative_error_strength_per_day',
                            'epidemic_abs_relerr_median_peak_infectious')]:
                ax.scatter(g[x],g[y],s=12,alpha=.55,color=plt.get_cmap('tab10')(i),label=LABELS[rule])
        axs[0].set(xlabel='Mean strength per day (March–April)',ylabel='Median epidemic peak',
                   title='Raw outcomes')
        axs[1].set(xlabel='Absolute structural relative error',ylabel='Absolute peak relative error',
                   title='Fidelity to empirical')
        for ax in axs:ax.grid(alpha=.16)
        fig.legend(*axs[0].get_legend_handles_labels(),loc='outside lower center',ncol=5,fontsize=7)
        save(fig,out/'figure_strength_peak_raw_vs_fidelity')
    diag=[
        'SHUFFLE EDA phase 2 — preliminary exploratory analyses',
        f'Input: {inp}',f'Output: {out}',
        f'Aggregation: {args.aggregation} (March/April 2020 monthly statistics)',
        f'Eligible generated graphs: {len(data)}; rules: {len(RULES)}; 50 each',
        'Verified stage-1 empirical median epidemic peak 207 (raw infectious prevalence).',
        'No sequence files, temporal contact edges, or raw REPLAY files were read.',
        'Global mixing capacity is rule-level (10 values), NOT 500 independent values.',
        'Between-rule heterogeneity tests treat shuffled graphs as Monte Carlo realizations',
 'of each fixed rule; they DO NOT support across-hospital inference.',
        'Conditional association = correlation of ranks centered WITHIN each rule.',
        'Permutation test randomizes the outcome WITHIN each rule (conditional null).',
        f'Permutation replicates: {args.permutations}; bootstrap: {args.bootstrap}; seed: {args.seed}',
        'Bootstrap CI is conditional on the ten rule configurations (not ten new hospitals).',
        'Eight primary tests: four pairings, each raw and fidelity; BH adjustment included.',
        'Exploratory many-metric scans are descriptive; avoid cherry-picking small p-values.',
        'Fidelity uses separately computed March/April absolute relative deviations.',
        'Monthly metrics are not a merged 61-day graph or a time-resolved exposure analysis.',
        'DO NOT treat correlation as causal inference, calibrated epidemic prediction,',
        'or evidence that an individual Shuffle rule generalizes to other hospitals.',
        'Recommended next figure candidates: structural-fidelity heatmap and',
        'pooled-versus-rule-conditioned association comparison.',
    ]
    (out/'README_DIAGNOSTICS.txt').write_text('\n'.join(diag)+'\n',encoding='utf-8')
    print('[DONE]',out)
    print('[CHECK] 500/500 generated graphs and raw empirical peak=207 confirmed')
    print('[OUTPUT] primary_rule_adjusted_associations.csv; between_rule_heterogeneity.csv; rule_metric_profiles.csv')
    print('[OUTPUT] within_rule_correlations_all_exploratory.csv; figures PNG and PDF')
    if len(primary):
        print('\nPrimary conditional associations:')
        print(primary[['type','structural_metric','epidemic_outcome','pooled_spearman_rho',
                      'within_rule_centered_rank_rho','within_rule_permutation_p',
                      'q_value_BH_8_primary_tests']].to_string(index=False))

if __name__=='__main__': main()
