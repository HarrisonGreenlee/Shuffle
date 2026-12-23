#!/usr/bin/env python3
"""Generate IEEE-ready exploratory summary figures/tables using only aggregate EDA ZIPs.

Usage:
  py make_shuffle_tnse_final_figures.py --v4-zip correlation_temporal_sensitivity_v4.zip --v3-zip correlation_rule_followup_v3.zip
Or locate the folders below --root NHSN_unit_dataset/generated/paper_extension.

All association estimates are correlations of within-Shuffle-rule-centered ranks,
NOT ordinary pooled correlations or causal effects. The 32-test BH correction
is exploratory. All structural comparisons use existing March and April monthly
aggregate statistics, not time-resolved epidemic contact states.
"""
from __future__ import annotations
import argparse, io, zipfile
from pathlib import Path
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import Normalize
from matplotlib.cm import ScalarMappable

PERIODS=[('march','March'),('april','April'),('weighted','Mar–Apr')]
C={'march':'#2876A9','april':'#D17D36','weighted':'#68599A'}
STRUCT=[('strength_per_day','Strength / day'),('degree_mean','Mean degree')]
OUTCOMES=[('median_peak_infectious','Peak infectious'),('median_day60_infectious','Day-60 infectious')]


def load(root, name, filename, archive):
    if archive is not None:
        with zipfile.ZipFile(archive) as z:
            found=[n for n in z.namelist() if n.endswith('/'+filename) or n == filename]
            if len(found)!=1: raise RuntimeError(f'Expected one {filename} inside {archive}; found {found}')
            return pd.read_csv(io.BytesIO(z.read(found[0])))
    path=root/'generated'/'paper_extension'/name/filename
    if not path.is_file():raise FileNotFoundError(path)
    return pd.read_csv(path)


def styling():
    plt.rcParams.update({'font.family':'DejaVu Sans','font.size':8.0,'axes.labelsize':8,
        'axes.titlesize':9,'xtick.labelsize':7.2,'ytick.labelsize':8,'legend.fontsize':7.1,
        'axes.spines.top':False,'axes.spines.right':False,
        'figure.facecolor':'white','savefig.facecolor':'white',
        'pdf.fonttype':42,'ps.fonttype':42})

def save(fig, out, name, dpi):
    for suffix in ['pdf','png']:
        fig.savefig(out/(name+'.'+suffix), dpi=dpi, bbox_inches='tight', pad_inches=.10)
    plt.close(fig)


def main_figure(df,out,dpi):
    """One-column two-panel CI plot; April-only peak effects visible, not concealed."""
    fig,axs=plt.subplots(1,2,figsize=(7.10,3.0),sharex=True)
    y0={'strength_per_day':1.0,'degree_mean':0.0}
    shift={'march':-0.24,'april':0,'weighted':0.24}
    for j,(outcome,otitle) in enumerate(OUTCOMES):
        ax=axs[j]
        ax.axvline(0,color='#8B95A0',ls=(0,(3,3)),lw=.9,zorder=0)
        for met,mname in STRUCT:
            for period,label in PERIODS:
                row=df[(df.flavor=='raw')&(df.metric==met)&(df.outcome==outcome)&(df.window==period)]
                if len(row)!=1:raise ValueError(f'Missing or duplicate association: {met}, {outcome}, {period}')
                r=row.iloc[0]; y=y0[met]+shift[period]
                val=float(r.rule_conditioned_centered_rank_rho)
                lo=float(r.bootstrap_CI95_low);hi=float(r.bootstrap_CI95_high)
                q=float(r.q_BH_all_32_exploratory_tests)
                ax.plot([lo,hi],[y,y],lw=1.7,color=C[period],zorder=2)
                ax.plot([lo,lo],[y-.055,y+.055],lw=1,color=C[period])
                ax.plot([hi,hi],[y-.055,y+.055],lw=1,color=C[period])
                ax.scatter(val,y,s=30,color=C[period],zorder=3,marker='o' if q<.05 else 'o',
                           edgecolor='white' if q<.05 else C[period],linewidth=.65)
                if q<.05:ax.scatter(val,y,s=75,facecolor='none',edgecolor=C[period],linewidth=.8,zorder=4)
        ax.set_yticks([0,1],['Mean degree','Strength / day'])
        ax.set_ylim(-.55,1.57)
        ax.set_xlim(-.24,.67)
        ax.grid(axis='x',alpha=.17)
        ax.set_title(('A  ' if j==0 else 'B  ')+otitle,loc='left',fontweight='bold')
        ax.set_xlabel('Within-rule rank association')
        ax.tick_params(axis='both',length=2.0)
    from matplotlib.lines import Line2D
    hands=[Line2D([0],[0],color=C[k],lw=2.0,marker='o',markersize=4,label=name) for k,name in PERIODS]
    fig.legend(handles=hands,loc='lower center',bbox_to_anchor=(.5,-.075),ncol=3,frameon=False)
    fig.subplots_adjust(bottom=.23,wspace=.36,left=.14,right=.98,top=.89)
    save(fig,out,'fig_main_month_by_outcome',dpi)


def figure_1col(df,out,dpi):
    """Alternate compact true single IEEE column placement."""
    fig,axs=plt.subplots(2,1,figsize=(3.52,4.65),sharex=True)
    shift={'march':-.23,'april':0,'weighted':.23}
    for ax,(outcome,otitle) in zip(axs,OUTCOMES):
        ax.axvline(0,color='#84909B',ls='--',lw=.75)
        for k,(met,mname) in enumerate(STRUCT):
            for period,name in PERIODS:
                r=df[(df.flavor=='raw')&(df.metric==met)&(df.outcome==outcome)&(df.window==period)].iloc[0]
                yy=1-k+shift[period];lo=float(r.bootstrap_CI95_low);hi=float(r.bootstrap_CI95_high)
                val=float(r.rule_conditioned_centered_rank_rho)
                ax.plot([lo,hi],[yy,yy],color=C[period],lw=1.5,zorder=2)
                ax.scatter(val,yy,color=C[period],s=19,zorder=3,edgecolor='white',lw=.3)
                if r.q_BH_all_32_exploratory_tests<.05:
                    ax.scatter(val,yy,facecolor='none',edgecolor=C[period],s=45,lw=.65,zorder=4)
        ax.set_yticks([0,1],['Mean degree','Strength/day'])
        ax.set_ylim(-.52,1.53);ax.set_xlim(-.22,.65)
        ax.grid(axis='x',alpha=.18)
        ax.set_title(otitle,loc='left',fontweight='bold')
    axs[-1].set_xlabel('Within-rule rank association')
    from matplotlib.lines import Line2D
    handles=[Line2D([0],[0],color=C[k],lw=1.7,marker='o',markersize=3,label=name) for k,name in PERIODS]
    fig.legend(handles=handles,loc='lower center',bbox_to_anchor=(.5,.01),ncol=3,frameon=False,fontsize=7)
    fig.subplots_adjust(left=.29,right=.97,top=.95,bottom=.17,hspace=.42)
    save(fig,out,'fig_main_month_by_outcome_singlecolumn',dpi)


def heatmap(profiles, out, dpi):
    """IEEE full-width figure: uncolored capacity column plus seven error columns."""
    wanted = [
        ('weighted_absolute_relative_error_degree_mean', 'Degree'),
        ('weighted_absolute_relative_error_strength_per_day', 'Strength/day'),
        ('weighted_absolute_relative_error_unweighted_density', 'Density'),
        ('weighted_absolute_relative_error_mean_edge_weight', 'Edge wt.'),
        ('weighted_absolute_relative_error_num_nodes', 'Patients'),
        ('epidemic_abs_relerr_median_peak_infectious', 'Peak'),
        ('epidemic_abs_relerr_median_day60_infectious', 'Day 60'),
    ]
    # This is the exact order used in the paper's ten-row epidemic figure.
    rules = [
        ('Unconstrained Shuffle', 'Unconstrained'),
        ('Same Year', 'Year'),
        ('Month', 'Month'),
        ('Year + Month', 'Year +\nMonth'),
        ('Weekday + Time of Day', 'Weekday +\nTime of Day'),
        ('Year + Month + Weekday + Time of Day',
         'Year + Month +\nWeekday +\nTime of Day'),
        ('DRG', 'DRG'),
        ('DRG + Weekday + Time of Day', 'DRG +\nWeekday +\nTime of Day'),
        ('Year + Month + DRG', 'Year + Month +\nDRG'),
        ('Year + Month + Weekday + Time of Day + DRG',
         'Year + Month +\nWeekday +\nTime of Day + DRG'),
    ]
    keys = [key for key, _ in rules]
    meta = profiles[['rule', 'capacity_global_rounded']].drop_duplicates()
    if meta['rule'].duplicated().any():
        raise ValueError('Conflicting permutation capacities for a rule')
    capacities = meta.set_index('rule')['capacity_global_rounded']
    missing = set(keys) - set(capacities.index)
    if missing:
        raise ValueError(f'Missing Shuffle configurations: {sorted(missing)}')
    measures = profiles.pivot(index='rule', columns='metric', values='median').reindex(keys)
    missing_metrics = [key for key, _ in wanted if key not in measures.columns]
    if missing_metrics:
        raise ValueError(f'Missing metrics: {missing_metrics}')
    errors = 100.0 * measures[[key for key, _ in wanted]].to_numpy(dtype=float)
    caps = np.asarray([capacities.loc[key] for key in keys], dtype=float)
    if not np.isfinite(errors).all() or not np.isfinite(caps).all():
        raise ValueError('Heatmap contains missing or non-finite data')

    # One combined image grid guarantees exact alignment of every row and column.
    # A masked first column renders pure white, independent of the deviation colorbar.
    grid = np.full((len(keys), 8), np.nan)
    grid[:, 1:] = errors
    masked = np.ma.masked_invalid(grid)
    cmap = plt.get_cmap('YlOrBr').copy()
    cmap.set_bad('white')
    norm = Normalize(vmin=0, vmax=40)  # same range as v2

    fig, ax = plt.subplots(figsize=(9.65, 6.2))
    ax.imshow(masked, cmap=cmap, norm=norm, aspect='auto',
              interpolation='nearest')
    ax.set_yticks(range(len(rules)))
    ax.set_yticklabels([label for _, label in rules],
                       fontsize=8.7, fontweight='bold', linespacing=1.05)
    ax.set_xticks(range(8))
    ax.set_xticklabels(['', *[label for _, label in wanted]], fontsize=8.8)
    ax.tick_params(axis='both', length=0, pad=7)

    for i in range(len(rules)):
        ax.text(0, i, f'{caps[i]:.2f}', ha='center', va='center',
                fontsize=9.0, color='#26313B')
        for j, val in enumerate(errors[i], start=1):
            ax.text(j, i, f'{val:.1f}', ha='center', va='center',
                    fontsize=8.9,
                    color='white' if val >= 26 else '#262D36')

    # Thin border on the capacity column and separate structural/epidemic blocks.
    ax.vlines(-.5, -.5, 9.5, color='#9CA5AF', lw=.9, zorder=5)
    ax.vlines(.5, -.5, 9.5, color='#53616F', lw=1.2, zorder=5)
    ax.vlines(5.5, -.5, 9.5, color='white', lw=4.0, zorder=5)
    ax.vlines(5.5, -.5, 9.5, color='#53616F', lw=1.0, zorder=6)
    ax.set_xlim(-.5, 7.5)
    ax.set_ylim(9.5, -1.32)

    # Sentence-case block headers, no overall in-image title.
    ax.text(0, -1.02, 'Permutation\ncapacity', ha='center', va='center',
            fontsize=7.2, fontweight='bold', linespacing=1.05)
    ax.text(3, -1.02, 'Structural deviation', ha='center', va='center',
            fontsize=10.0, fontweight='bold')
    ax.text(6.5, -1.02, 'Epidemic deviation', ha='center', va='center',
            fontsize=9.5, fontweight='bold')

    for spine in ax.spines.values():
        spine.set_visible(False)
    bar = fig.colorbar(ScalarMappable(norm=norm, cmap=cmap),
                       ax=ax, pad=.018, fraction=.028)
    bar.set_label('Median absolute relative deviation (%)', fontsize=8.7)
    bar.ax.tick_params(labelsize=8.3)
    fig.subplots_adjust(left=.30, right=.935, bottom=.075, top=.93)
    save(fig, out, 'fig_rule_deviations_structure_epidemics_v4', dpi)

    exported = pd.DataFrame(errors, index=keys,
                            columns=[label for _, label in wanted])
    exported.insert(0, 'Permutation capacity', caps)
    exported.round(5).to_csv(out / 'rule_deviation_heatmap_values_v4.csv')


def supplementary_table(df,out):
    sel=df[(df.flavor=='absolute_error')&(df.window.isin(['march','april','weighted']))]
    lines=[r'\begin{table}[!t]',
           r'\caption{Within-rule associations between structural and epidemic fidelity.}',
           r'\label{tab:structural-epidemic-fidelity}',r'\centering',r'\footnotesize',
           r'\setlength{\tabcolsep}{3pt}',r'\renewcommand{\arraystretch}{1.15}',
           r'\begin{tabular}{@{}lrrr@{}}',r'\toprule',
           r'Structural error / outcome & Mar. & Apr. & Mar.--Apr. \\',r'\midrule']
    for outcome,otitle in OUTCOMES:
        for metric,mname in STRUCT:
            lookup=sel[(sel.metric==metric)&(sel.outcome==outcome)].set_index('window')
            values=[]
            for period in ['march','april','weighted']:
                r=lookup.loc[period]; x=float(r.rule_conditioned_centered_rank_rho)
                sig=r.q_BH_all_32_exploratory_tests<.05
                values.append(f'{x:+.2f}'+(r'$^{*}$' if sig else ''))
            short='Strength' if metric=='strength_per_day' else 'Degree'
            suffix='peak' if outcome=='median_peak_infectious' else 'day 60'
            lines.append(f'{short} / {suffix} & '+' & '.join(values)+r' \\')
        if outcome!=OUTCOMES[-1][0]:lines.append(r'\addlinespace[3pt]')
    lines += [r'\bottomrule',r'\end{tabular}',r'\vspace{3pt}',
        r'\begin{minipage}{\columnwidth}',r'\scriptsize',
        r'Entries are correlations of ranks centered within each Shuffle rule (500 generated networks). '
        r'Errors are absolute relative deviations from empirical network and epidemic summaries. '
        r'Mar.--Apr. uses calendar-day weights (31/61, 30/61). '
        r'$^{*}$ denotes BH-adjusted $q<0.05$ over 32 exploratory tests; '
        r'coefficients are descriptive and do not establish causation.',
        r'\end{minipage}',r'\end{table}']
    (out/'table_supplementary_fidelity.tex').write_text('\n'.join(lines)+'\n',encoding='utf-8')


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--root',type=Path,default=Path('NHSN_unit_dataset'))
    ap.add_argument('--v4-zip',type=Path)
    ap.add_argument('--v3-zip',type=Path)
    ap.add_argument('--output-dir',type=Path)
    ap.add_argument('--dpi',type=int,default=350)
    args=ap.parse_args()
    out=args.output_dir or args.root/'generated'/'paper_extension'/'tnse_final_refinement_v5_raw'
    out.mkdir(parents=True,exist_ok=True)
    d=load(args.root,'correlation_temporal_sensitivity_v5_raw','temporal_sensitivity_primary_associations.csv',args.v4_zip)
    p=load(args.root,'correlation_rule_followup_v4_raw','rule_metric_profiles.csv',args.v3_zip)
    if len(d)!=32:raise ValueError('Expected 32 rows (2 x 2 x 2 x 4 windows); got '+str(len(d)))
    styling()
    main_figure(d,out,args.dpi)
    figure_1col(d,out,args.dpi)
    heatmap(p,out,args.dpi)
    supplementary_table(d,out)
    (out/'README_NOTES.txt').write_text(
        'MAIN: fig_main_month_by_outcome_singlecolumn.pdf (IEEE one-column) or fig_main_month_by_outcome.pdf (two-column).\n'
        'OPTIONAL: fig_rule_deviations_structure_epidemics_v4.pdf (two-column heatmap, uncolored capacity column, canonical order).\n'
        'SUPPLEMENT: table_supplementary_fidelity.tex (one-column).\n\n'
        'Interpretation: Correlations are of ranks centered within each of 10 Shuffle rule groups, not pooled Spearman.\n'
        'Errors: median of network-level absolute relative deviations, not signed percent changes.\n'
        'March/April 2020 monthly graphs are observational summaries; not the 4h SEIRS step graph.\n'
        'Peak and day-60 are graph-level medians of raw infectious, exposure-conditioned REPLAY outcomes.\n'
        'Bootstrap CIs and BH q-values come from temporal_sensitivity_primary_associations.csv; 32 exploratory tests.\n'
        'Correlation differences across months are descriptive; do not claim significant differences without direct tests.\n'
        'The uncolored leftmost heatmap column displays rounded normalized-log permutation capacity, not permutation percentages.\n'
        'This package uses aggregated EDA CSVs only: no patient trajectories.\n',encoding='utf-8')
    print('Created:',out.resolve())
    for f in sorted(out.iterdir()):print(' -',f.name)

if __name__=='__main__':main()
