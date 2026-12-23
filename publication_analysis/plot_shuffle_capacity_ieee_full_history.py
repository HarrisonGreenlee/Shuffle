#!/usr/bin/env python3
"""IEEE single-column (~3.45 in) full-history figure for Shuffle permutation-space capacity.

Reads: ROOT/generated/paper_mixing_capacity/shuffle_permutation_capacity_series.csv
Produces next to epidemic figures:
  shuffle_capacity_ieee_full_history.pdf/.png  (10 aligned mini-panels)

The calculator's event-level samples are plotted using an exact staircase; when
an event-level CSV is large, the plotted path is rasterized within an otherwise
vector PDF. All trajectories use the original full-dataset pool definitions.
"""
from __future__ import annotations
import argparse
from pathlib import Path
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from datetime import datetime, timezone
from matplotlib.ticker import MultipleLocator, FuncFormatter
from matplotlib.lines import Line2D

ROOT=Path(r'C:\Users\green\Desktop\Research\shuffle_git\NHSN_unit_dataset')
# Scenario keys remain unchanged; these labels are visual only.
SCENARIOS=[
 ('Unconstrained Shuffle','#2C7FB8','Unconstrained'),
 ('Same Year','#4D96C4','Year'),
 ('Month','#17A398','Month'),
 ('Year + Month','#7E71B7','Year +\n Month'),
 ('Weekday + Time of Day','#D49D3E','Weekday +\nTime of Day'),
 ('Year + Month + Weekday + Time of Day','#C96B28','Year +\nMonth +\nWeekday +\nTime of Day'),
 ('DRG','#2E8B57','DRG'),
 ('DRG + Weekday + Time of Day','#8E59C2','DRG +\nWeekday +\nTime of Day'),
 ('Year + Month + DRG','#4D9E97','Year +\nMonth +\nDRG'),
 ('Year + Month + Weekday + Time of Day + DRG','#BB5575','Year +\nMonth +\nWeekday +\nTime of Day +\nDRG'),
]


def load_data(path):
    if not path.is_file():
        raise FileNotFoundError(f'Capacity CSV missing: {path}')
    d=pd.read_csv(path,usecols=lambda c:c in {'scenario','day','capacity','global_capacity','timestamp_unix'})
    required={'scenario','day','capacity'}
    if not required.issubset(d):
        raise ValueError(f'Missing required columns: {required-set(d.columns)}')
    d['day']=pd.to_numeric(d['day'],errors='coerce')
    d['capacity']=pd.to_numeric(d['capacity'],errors='coerce')
    d=d.dropna(subset=['scenario','day','capacity'])
    if not len(d): raise ValueError('No valid capacity rows found')
    present=set(d.scenario)
    missing=[s for s,_,_ in SCENARIOS if s not in present]
    if missing: raise ValueError(f'Capacity CSV missing these scenarios: {missing}')
    d=d.sort_values(['scenario','day'],kind='stable')
    outside=((d.capacity < -1e-8)|(d.capacity > 1+1e-8)).sum()
    if outside: raise ValueError(f'{outside} capacity values are outside [0, 1]')
    return d

def set_style():
    plt.rcParams.update({
       'font.family':'DejaVu Sans', 'font.size':7.5,
       'axes.titlesize':8.5,'axes.labelsize':7.5,
       'xtick.labelsize':7.0,'ytick.labelsize':7.0,
       'axes.spines.top':False,'axes.spines.right':False,
       'pdf.fonttype':42,'ps.fonttype':42,
       'savefig.facecolor':'white','axes.facecolor':'white',
    })

def save(fig, stem, dpi):
    fig.savefig(stem.with_suffix(".png"), dpi=dpi, bbox_inches="tight", pad_inches=0.02)
    fig.savefig(stem.with_suffix(".pdf"), bbox_inches="tight", pad_inches=0.02)
    plt.close(fig)
    print('[SAVED]', stem.with_suffix('.pdf'))
    print('[SAVED]', stem.with_suffix('.png'))

def plot_column(d, outdir, dpi, width, height):
    # Full-history event timestamps, not the day offset used for epidemic figures.
    d = d.copy()
    if 'timestamp_unix' not in d.columns:
        raise ValueError('Full-history plotting requires timestamp_unix')
    d['when'] = pd.to_datetime(d['timestamp_unix'], unit='s', utc=True)
    lo, hi = d['when'].min(), d['when'].max()
    if lo >= hi:
        raise ValueError('Need more than one distinct timestamp for the time axis')
    # Keep the scenario labels close to the y-ticks and maximize plot width.
    fig, axs = plt.subplots(10, 1, figsize=(width, height), sharex=True,
                           gridspec_kw={'left':.30, 'right':.985, 'top':.953,
                                        'bottom':.065, 'hspace':.20})
    for idx, (scenario, color, label) in enumerate(SCENARIOS):
        ax = axs[idx]
        sub = d.loc[d.scenario.eq(scenario)]
        if sub.empty:
            raise ValueError(f'Missing scenario: {scenario}')
        x = sub['when'].to_numpy()
        y = sub['capacity'].to_numpy(float)
        ax.plot(x, y, color=color, lw=.95, drawstyle='steps-post',
                rasterized=len(x)>10000, solid_capstyle='butt')
        ax.set_xlim(lo, hi)
        ax.set_ylim(0, 1.02)
        ax.set_yticks([0, .5, 1])
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v,_: f'{v:g}'))
        ax.xaxis.set_major_locator(mdates.YearLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y'))
        ax.grid(color='#C3CBD2', alpha=.4, lw=.42)
        ax.set_axisbelow(True)
        ax.tick_params(axis='both', length=2, pad=2)
        if idx<9:
            ax.tick_params(labelbottom=False)
        # Outside the plot, centered vertically and right-aligned like the
        # scenario labels in the network-statistic figures.
        ax.set_ylabel(label, rotation=0, ha='right', va='center',
                      fontsize=6.6, fontweight='bold', labelpad=0,
                      linespacing=1.05)
        ax.yaxis.set_label_coords(-0.13, 0.5)
    axs[-1].set_xlabel('Calendar year (UTC)')
    # Horizontal, bold Y-axis quantity above the mini-panels.
    fig.text(.30, .988, r'Normalized capacity $I_r(t)$',
             ha='left', va='top', fontsize=8, fontweight='bold')

    save(fig,outdir/'shuffle_capacity_ieee_full_history',dpi)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,default=ROOT)
    p.add_argument('--input',type=Path)
    p.add_argument('--output-dir',type=Path)
    p.add_argument('--width',type=float,default=3.45,
                  help='One IEEE column, inches (default 3.45)')
    p.add_argument('--height',type=float,default=8.4,
                  help='10-panel figure height, inches (default 8.4)')
    p.add_argument('--dpi',type=int,default=350)
    args=p.parse_args()
    if args.width<2 or args.height<5 or args.dpi<72:
        p.error('Expected --width >=2, --height >=5, --dpi >=72')
    input_path=args.input or args.root/'generated'/'paper_mixing_capacity'/'shuffle_permutation_capacity_series.csv'
    outdir=args.output_dir or args.root/'generated'/'paper_epidemic_clean'
    outdir.mkdir(parents=True,exist_ok=True)
    set_style()
    d=load_data(input_path)
    print(f'[INPUT] {input_path}: {len(d):,} records for {d.scenario.nunique()} configurations')
    plot_column(d,outdir,args.dpi,args.width,args.height)
    print('[INFO] Full event-level period shown, with calendar-year ticks.')
    print('[INFO] No smoothing or averaging of event-level values is applied.')
if __name__=='__main__':
    main()
