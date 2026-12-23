#!/usr/bin/env python3
"""Cleaner paper figures for REPLAY epidemic outputs.

Expected layout:
  ROOT/2000_NHSN_sequences.csv
  ROOT/generated/<configuration folder>/{0,...,29}.csv

Outputs:
  epidemic_three_levels_capacity.(png|pdf)
      One tall 10-row x 3-column figure covering all configurations
      Left column: one example graph per scenario, showing median + IQR of runs
                   against the empirical baseline median + IQR.
      Right column: all graph medians within the scenario (thin lines) plus
                    the across-graph median trajectory (thick line) against the
                    empirical baseline median.
  Third column: original-cohort shuffle permutation capacity from a separate CSV.
  graph_peak_summary_clean.(png|pdf)
      Horizontal box plots of per-graph median peak values, with an empirical
      reference line.
  epidemic_run_summary.csv
  epidemic_graph_summary.csv

Initialization behavior (corrected for duplicate REPLAY time-zero records):
  - Drop simulations without new post-initialization exposures.
  - Save the first exposed seeding count BEFORE deduplicating the initial timestamp.
  - By default, preserve RAW infectious counts without subtracting the
    initial seed cohort, and keep the first post-initialization exposure point.
  - The legacy adjustment and onset masking remain in load_runs() only for
    backward compatibility; the CLI defaults disable both.
  - Display a tighter time range, the full recorded period by default (beginning at day 0).
"""

from __future__ import annotations

import argparse
import warnings
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator, MultipleLocator

# Directory names match batch_generate_shuffle_v4.py.
SCENARIOS = [
    ('Unconstrained Shuffle', 'Unconstrained Shuffle', '#0072B2'),
    ('Same Year', 'Same Year', '#56B4E9'),
    ('Month', 'Month', '#009E73'),
    ('DRG', 'DRG', '#228B45'),
    ('Weekday + Time of Day', 'Weekday + Time of Day', '#C49A00'),
    ('Year + Month', 'Year + Month', '#7562A8'),
    ('DRG + Weekday + Time of Day', 'DRG + Weekday + Time of Day', '#A05AC0'),
    ('Year + Month + DRG', 'Year + Month + DRG', '#4D948F'),
    ('Year + Month + Weekday + Time of Day', 'Year + Month + Weekday + Time of Day', '#D55E00'),
    ('Year + Month + Weekday + Time of Day + DRG', 'Year + Month + Weekday + Time of Day + DRG', '#B34E70'),
]


BASELINE_LINE = '#222222'
BASELINE_FILL = '#B8BDC6'
GRID_COLOR = '#C8CDD3'
BG_COLOR = 'white'


def apply_style(font_size: int = 11):
    plt.rcParams.update({
        'figure.facecolor': BG_COLOR,
        'axes.facecolor': BG_COLOR,
        'savefig.facecolor': BG_COLOR,
        'font.size': font_size,
        'axes.titlesize': font_size + 0.5,
        'axes.labelsize': font_size,
        'xtick.labelsize': font_size - 1.5,
        'ytick.labelsize': font_size - 1.5,
        'legend.fontsize': font_size - 1,
        'axes.spines.top': False,
        'axes.spines.right': False,
    })


def _read_csv(path: Path, state: str) -> pd.DataFrame:
    needed = ['simulation_id', 'time', 'exposed', state]
    if state != 'infectious':
        needed.append('infectious')
    df = pd.read_csv(path, usecols=lambda c: c in set(needed))
    required = {'simulation_id', 'time', 'exposed', state}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f'Missing columns in {path}: {sorted(missing)}')
    for col in ['time', 'exposed', state]:
        df[col] = pd.to_numeric(df[col], errors='coerce')
    df = df.dropna(subset=['simulation_id', 'time', 'exposed', state])
    # IMPORTANT: retain duplicate time-zero initialization records here.
    # The first contains the seed offset; the last represents the state at time zero.
    if df.empty:
        raise ValueError(f'No valid rows: {path}')
    return df


def load_runs(path: Path, state: str, legacy_adjust: bool = True, drop_duds: bool = True, drop_initial_steps: int = 0, mask_onset: bool = True):
    """Return days, values matrix, and simulation ids.

    days are relative to the first recorded step, preserving the prior behavior
    of removing the empty time segment before contacts begin.
    """
    df = _read_csv(path, state)
    df = df.sort_values(['simulation_id', 'time'], kind='stable')

    # REPLAY writes TWO records at its initial timestamp: an exposed-seed
    # record followed by a seeded-infectious record.  Capture each run's
    # initial exposed offset BEFORE removing duplicate timestamps.  Otherwise
    # the seeded count (~thousands) is lost and a later new exposure (~1)
    # incorrectly becomes the offset.
    first_exposed = df['exposed'].where(df['exposed'].ne(0))
    seed_offsets = first_exposed.groupby(df['simulation_id'], sort=False).first().fillna(0)

    # Keep the final state per simulation/time for a well-defined trajectory.
    df = df.drop_duplicates(['simulation_id', 'time'], keep='last').copy()

    if drop_duds:
        # Determine whether any NEW exposure occurred AFTER initial seeding.
        # The initialization record is no longer present in this dataframe.
        exposed_max = df.groupby('simulation_id')['exposed'].transform('max')
        df = df.loc[exposed_max > 0].copy()
        if df.empty:
            raise ValueError(f'All simulations have no post-initialization exposure: {path}')

    if legacy_adjust:
        offset = df['simulation_id'].map(seed_offsets).to_numpy(dtype=float)
        original = df[state].to_numpy(dtype=float)
        subtracted = original - offset
        # Preserve the pre-existing conditional subtraction convention exactly.
        # Once the seed cohort recovers, original counts may be smaller than
        # its original size, and must remain unadjusted rather than zeroed.
        df['plot_state'] = np.where(subtracted >= 0, subtracted, original)
    else:
        df['plot_state'] = df[state].to_numpy(dtype=float)

    if mask_onset:
        # Mask the first NEW nonzero exposure after initialization, not the
        # duplicate first seed record (which has already been deduplicated).
        onset = df['exposed'].ne(0) & df.groupby('simulation_id')['exposed'].transform(
            lambda x: x.ne(0) & (x.ne(0).cumsum() == 1)
        )
        df.loc[onset, 'plot_state'] = np.nan

    wide = df.pivot(index='simulation_id', columns='time', values='plot_state').sort_index(axis=1)
    # The initialization record can contain the seeded infectious population.
    # Remove it only AFTER applying the exact legacy visualization adjustment.
    # This also prevents the initialization artifact from entering peak statistics.
    if drop_initial_steps:
        wide = wide.iloc[:, drop_initial_steps:]
    times = wide.columns.to_numpy(dtype=float)
    if len(times) < 2:
        raise ValueError(f'Fewer than two time points after trimming: {path}')
    # Preserve the original timeline, so all runs stay aligned to the common origin.
    origin = df['time'].min()
    days = (times - origin) / 86400.0
    return days, wide.to_numpy(dtype=float), wide.index.to_numpy()


def quantiles(v: np.ndarray):
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', message='All-NaN slice encountered', category=RuntimeWarning)
        return np.nanpercentile(v, [25, 50, 75], axis=0)


def summarize_runs(days, values, ids, scenario, graph, state, x_min, x_max):
    """Calculate peaks over the displayed analysis window using values
    already processed by load_runs() without any additional adjustment.
    """
    days = np.asarray(days, dtype=float)
    in_window = np.ones(len(days), dtype=bool)
    if x_min is not None:
        in_window &= days >= x_min
    if x_max is not None:
        in_window &= days <= x_max
    if not np.any(in_window):
        raise ValueError('No recorded time steps fall within the selected analysis window')
    rows = []
    for i, sim_id in enumerate(ids):
        y = np.asarray(values[i], dtype=float)
        valid = np.isfinite(y) & in_window
        if not np.any(valid):
            continue
        y_valid = y[valid]
        d_valid = np.asarray(days)[valid]
        peak_idx = int(np.nanargmax(y_valid))
        area = float(np.trapezoid(y_valid, d_valid) if hasattr(np, 'trapezoid') else np.trapz(y_valid, d_valid))
        rows.append({
            'scenario': scenario,
            'graph': str(graph),
            'simulation_id': str(sim_id),
            f'peak_{state}': float(y_valid[peak_idx]),
            'time_to_peak_days': float(d_valid[peak_idx]),
            f'{state}_person_days': area,
        })
    return rows


def save(fig, directory: Path, stem: str, dpi: int):
    for ext in ('png', 'pdf'):
        fig.savefig(directory / f'{stem}.{ext}', dpi=dpi, bbox_inches='tight')
    plt.close(fig)


def load_capacity_series(path: Path, expected_scenarios):
    """Read output from calculate_shuffle_permutation_capacity_v2.py.

    Each scenario gets a deterministic series derived from the original JSONL;
    this is NOT a distribution across randomized contact graphs.
    """
    if not path.is_file():
        raise FileNotFoundError(
            f'Missing capacity CSV: {path}. Run calculate_shuffle_permutation_capacity_v2.py first.'
        )
    d = pd.read_csv(path)
    required = {'scenario', 'day', 'capacity', 'n_active'}
    if not required.issubset(d.columns):
        raise ValueError(f'Capacity CSV lacks {sorted(required-set(d.columns))}: {path}')
    for col in ('day', 'capacity', 'n_active', 'global_capacity'):
        if col in d:
            d[col] = pd.to_numeric(d[col], errors='coerce')
    out = {}
    for scenario in expected_scenarios:
        part = d.loc[d['scenario'] == scenario].sort_values('day').drop_duplicates('day')
        if part.empty:
            raise ValueError(f'No capacity data for scenario {scenario!r} in {path}')
        part = part.dropna(subset=['day', 'capacity'])
        if part.empty:
            raise ValueError(f'No valid capacity observations for {scenario!r}')
        out[scenario] = part
    return out


def _display_label(label):
    """Consistent scenario labels across all paper figures."""
    return {
        'Unconstrained Shuffle': 'Unconstrained',
        'Same Year': 'Year',
        'Month': 'Month',
        'DRG': 'DRG',
        'Weekday + Time of Day':
            'Weekday +\nTime of Day',
        'Year + Month':
            'Year +\nMonth',
        'DRG + Weekday + Time of Day':
            'DRG +\nWeekday +\nTime of Day',
        'Year + Month + DRG':
            'Year +\nMonth +\nDRG',
        'Year + Month + Weekday + Time of Day':
            'Year +\nMonth +\nWeekday +\nTime of Day',
        'Year + Month + Weekday + Time of Day + DRG':
            'Year +\nMonth +\nWeekday +\nTime of Day +\nDRG',
    }.get(label, label)



def plot_clean_three_levels(data, days, baseline_q, capacities, outdir: Path, state: str,
                            example_graph: int, y_max: float | None, x_min: float | None,
                            x_max: float | None, dpi: int, stem: str, font_size: int):
    """Compact portrait plate with a dedicated text column and three graph columns.

    The first GridSpec column contains labels ONLY (not y-axis labels). The
    remaining three columns have aligned, readable axes and minimal outer margins.
    """
    b25, b50, b75 = baseline_q
    nrows = len(data)
    lo = float(days.min()) if x_min is None else float(x_min)
    hi = float(days.max()) if x_max is None else float(x_max)
    if hi <= lo:
        raise ValueError('Invalid x-axis limits')

    # Ratio ~0.71: a portrait full-page plate, not a landscape poster.
    # Larger source dimensions retain readable labels when scaled to print.
    fig = plt.figure(figsize=(10.4, max(12.3, 1.30 * nrows + 0.8)))
    gs = fig.add_gridspec(
        nrows, 4,
        width_ratios=[0.83, 1.48, 1.48, 1.12],
        left=0.012, right=0.994, top=0.940, bottom=0.120,
        wspace=0.25, hspace=0.21,
    )
    axarr = np.empty((nrows, 3), dtype=object)
    label_axes = []
    for rr in range(nrows):
        label_axes.append(fig.add_subplot(gs[rr, 0]))
        for cc in range(3):
            axarr[rr, cc] = fig.add_subplot(gs[rr, cc + 1])

    if y_max is None:
        all_y = [np.nanmax(b75)]
        for _, _, _, graphs in data:
            all_y.extend(np.nanmax(g['q'][2]) for g in graphs.values())
        raw_ylim = max(all_y) * 1.045
        # Uniform round limits improve cross-row comparison and avoid cutoffs.
        step = 40 if raw_ylim <= 280 else 50
        ylim = np.ceil(raw_ylim / step) * step
    else:
        ylim = y_max

    # Decoupled row label column, left aligned in each narrow text area.
    for row, (_, label, color, graphs) in enumerate(data):
        lab = label_axes[row]
        lab.set_axis_off()
        lab.text(0.985, 0.5, _display_label(label), ha='right', va='center',
                 transform=lab.transAxes, fontsize=font_size-0.2,
                 weight='semibold', linespacing=1.12, color='#30343B')

        ax_l, ax_m, ax_c = axarr[row]
        chosen = example_graph if example_graph in graphs else min(graphs)
        q25, med, q75 = graphs[chosen]['q']

        # Stochastic variation within a single generated graph.
        ax_l.fill_between(days, b25, b75, color=BASELINE_FILL, alpha=.31, lw=0, zorder=1)
        ax_l.fill_between(days, q25, q75, color=color, alpha=.24, lw=0, zorder=2)
        ax_l.plot(days, b50, color=BASELINE_LINE, linestyle=(0, (4, 2.5)), lw=1.55, zorder=4)
        ax_l.plot(days, med, color=color, lw=1.85, zorder=5)

        # Graph-to-graph variation: light curves behind one thick median.
        med_stack = []
        for idx in sorted(graphs):
            gm = graphs[idx]['q'][1]
            med_stack.append(gm)
            ax_m.plot(days, gm, color=color, lw=.58, alpha=.17, zorder=2)
        with warnings.catch_warnings():
            warnings.filterwarnings('ignore', message='All-NaN slice encountered')
            across_med = np.nanmedian(np.vstack(med_stack), axis=0)
        ax_m.plot(days, b50, color=BASELINE_LINE, linestyle=(0, (4, 2.5)), lw=1.5, zorder=4)
        ax_m.plot(days, across_med, color=color, lw=1.9, zorder=5)

        # Permutation capacity is defined for the original active cohort.
        c = capacities[label]
        ax_c.plot(c['day'], c['capacity'], color=color, lw=1.9, zorder=4)
        if 'global_capacity' in c.columns and c['global_capacity'].notna().any():
            glob = float(c['global_capacity'].dropna().iloc[0])
            ax_c.text(.97, .94, f'Global {glob:.2f}', ha='right', va='top',
                      transform=ax_c.transAxes, fontsize=font_size-1.8,
                      color='#50555B', zorder=6,
                      bbox=dict(facecolor='white', edgecolor='none', alpha=.86, pad=1.4))

        for a in (ax_l, ax_m, ax_c):
            a.set_xlim(lo, hi)
            a.set_axisbelow(True)
            a.grid(True, color=GRID_COLOR, alpha=.4, linewidth=.48)
            a.xaxis.set_major_locator(MultipleLocator(5 if hi-lo <= 30 else 10))
            a.tick_params(axis='both', which='major', length=2.3, width=.7, pad=1.6,
                          labelsize=font_size-1.5, colors='#34383E')
            a.spines['left'].set_color('#777E85')
            a.spines['bottom'].set_color('#777E85')
            a.spines['left'].set_linewidth(.65)
            a.spines['bottom'].set_linewidth(.65)
            if row != nrows-1:
                a.tick_params(axis='x', labelbottom=False)
            else:
                a.set_xlabel('Day', fontsize=font_size, labelpad=3)

        for a in (ax_l, ax_m):
            a.set_ylim(0, ylim)
            a.yaxis.set_major_locator(MaxNLocator(nbins=4, integer=True))
        # Hide only labels, not ticks/grid, on the middle epidemic axis.
        ax_m.tick_params(axis='y', labelleft=False)
        ax_c.set_ylim(0, 1.01)
        ax_c.set_yticks([0, .25, .5, .75, 1])
        ax_c.set_yticklabels(['0', '.25', '.5', '.75', '1'])

    axarr[0, 0].set_title('Within-network infections\nMedian and IQR across runs',
                          weight='semibold', fontsize=font_size-0.2, pad=9, linespacing=1.15)
    axarr[0, 1].set_title('Between-network infections\nOne median per network',
                          weight='semibold', fontsize=font_size-0.2, pad=9, linespacing=1.15)
    axarr[0, 2].set_title('Permutation capacity\nOriginal active cohort',
                          weight='semibold', fontsize=font_size-0.2, pad=9, linespacing=1.15)

    # The shared epidemic y-axis unit is given in the column titles / caption.
    # A rotated label here would obscure the row names or waste an extra gutter.

    items = [
        Patch(facecolor=BASELINE_FILL, edgecolor='none', alpha=.31, label='Empirical IQR'),
        Line2D([0], [0], color=BASELINE_LINE, linestyle=(0, (4, 2.5)), lw=1.5, label='Empirical median'),
        Patch(facecolor='#737C84', edgecolor='none', alpha=.24, label='Scenario IQR (left)'),
        Line2D([0], [0], color='#737C84', lw=1.9, label='Scenario median'),
        Line2D([0], [0], color='#737C84', alpha=.3, lw=.8,
               label='Individual network medians (middle)'),
    ]
    fig.legend(handles=items, loc='lower center', bbox_to_anchor=(.57, .018),
               ncol=3, columnspacing=1.75, handlelength=2.2,
               fontsize=font_size-1.1, frameon=False)
    save(fig, outdir, stem, dpi)


def plot_peak_summary(graph_df: pd.DataFrame, scenarios_meta, empirical_median_peak: float,
                      outdir: Path, state: str, dpi: int):
    """Horizontal box plots of graph-level median peaks for each scenario.

    Updated for IEEE page use:
      - wider plotting region with tighter outer margins,
      - x-axis anchored at zero,
      - slightly roomier horizontal scale for the box-plot values,
      - same scenario order/labels used elsewhere in the paper.
    """
    order = [label for _, label, _ in scenarios_meta if label in set(graph_df['scenario'])]
    colors = {label: color for _, label, color in scenarios_meta}
    data = []
    valid_labels = []
    for label in order:
        vals = (graph_df.loc[graph_df['scenario'] == label]
                .sort_values('graph')['median_peak']
                .to_numpy(float))
        if len(vals) == 0:
            continue
        data.append(vals)
        valid_labels.append(label)

    # Wider source figure to better fill the IEEE column/page width.
    fig_h = max(7.0, len(valid_labels) * 0.95 + 1.0)
    fig, ax = plt.subplots(figsize=(13.8, fig_h), constrained_layout=False)
    # Extra left margin for multiline scenario labels; keep the plotting region wide.
    fig.subplots_adjust(left=0.27, right=0.985, top=0.90, bottom=0.12)

    positions = np.arange(1, len(valid_labels) + 1)

    # Subtle alternating row bands make long, multiline labels easier to track
    # across the full horizontal plotting region. Neutral gray avoids competing
    # with scenario-specific box colors. Keep bands behind all plotted data.
    for row_idx, ypos in enumerate(positions):
        if row_idx % 2 == 1:
            ax.axhspan(ypos - 0.5, ypos + 0.5,
                       facecolor='#F2F4F6', alpha=0.65,
                       edgecolor='none', zorder=0)

    bp = ax.boxplot(
        data,
        positions=positions,
        vert=False,
        patch_artist=True,
        widths=0.60,
        tick_labels=[_display_label(label) for label in valid_labels],
        manage_ticks=False,
        medianprops=dict(color='#222222', linewidth=2.0),
        whiskerprops=dict(color='#666666', linewidth=1.2),
        capprops=dict(color='#666666', linewidth=1.2),
        boxprops=dict(linewidth=1.2, color='#666666'),
        flierprops=dict(marker='o', markersize=3.8, markerfacecolor='#666666',
                        markeredgecolor='white', alpha=0.75),
    )
    for patch, label in zip(bp['boxes'], valid_labels):
        patch.set_facecolor(colors[label])
        patch.set_alpha(0.55)

    # Overlay all graph medians so the sample size remains visible.
    xmax = float(empirical_median_peak)
    for pos, label in zip(positions, valid_labels):
        vals = (graph_df.loc[graph_df['scenario'] == label]
                .sort_values('graph')['median_peak']
                .to_numpy(float))
        if len(vals):
            xmax = max(xmax, float(np.nanmax(vals)))
        jitter = np.linspace(-0.14, 0.14, len(vals)) if len(vals) > 1 else np.array([0.0])
        ax.scatter(vals, np.full(len(vals), pos) + jitter, s=18, color=colors[label],
                   alpha=0.75, edgecolors='white', linewidths=0.35, zorder=3)

    ax.axvline(empirical_median_peak, linestyle='--', linewidth=1.8, color=BASELINE_LINE,
               label=f'Empirical median peak ({empirical_median_peak:g})')
    ax.set_yticks(positions, [_display_label(label) for label in valid_labels])
    plt.setp(ax.get_yticklabels(), fontweight='bold')
    ax.invert_yaxis()

    # Start at zero as requested; keep a modest right-side padding.
    right = max(10.0, np.ceil(xmax * 1.06 / 10.0) * 10.0)
    ax.set_xlim(0, right)
    ax.xaxis.set_major_locator(MaxNLocator(nbins=8, integer=True))

    ax.set_xlabel(f'Per-graph median peak {state} count')
    # ax.set_title('Between-network variation in epidemic peak magnitude', weight='semibold')
    ax.grid(True, axis='x', color=GRID_COLOR, alpha=0.45, linewidth=0.6)
    ax.set_axisbelow(True)
    ax.tick_params(axis='x', pad=2.2)
    ax.tick_params(axis='y', pad=6)
    ax.legend(frameon=False, loc='upper right')
    save(fig, outdir, 'graph_peak_summary_clean', dpi)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--root', type=Path, default=Path(r'C:\Users\green\Desktop\Research\shuffle_git\NHSN_unit_dataset'), help='Dataset root containing baseline CSV and generated/ folder.')
    p.add_argument('--generated-root', type=Path, default=None, help='Default: ROOT/generated.')
    p.add_argument('--baseline', type=Path, default=None)
    p.add_argument('--output-dir', type=Path, default=None)
    p.add_argument('--state', choices=['infectious', 'exposed', 'resistant'], default='infectious')
    p.add_argument('--graphs', type=int, default=50)
    p.add_argument('--example-graph', type=int, default=0)
    p.add_argument('--y-max', type=float, default=None)
    p.add_argument('--x-min', type=float, default=0.0, help='Left bound of BOTH trajectory plot and peak-analysis window (default: day 0).')
    p.add_argument('--x-max', type=float, default=60, help='Right bound of BOTH trajectory plot and peak-analysis window (default: entire recorded period).')
    p.add_argument('--drop-initial-steps', type=int, default=0, help='Optionally exclude N earliest timestamps (default: 0).')
    p.add_argument('--keep-onset-point', action='store_true', default=True, help='Keep first post-initialization exposure point (default).')
    p.add_argument('--dpi', type=int, default=300)
    p.add_argument('--font-size', type=int, default=11)
    p.add_argument('--capacity-series', type=Path, default=None,
                   help='Default: ROOT/generated/paper_mixing_capacity/shuffle_permutation_capacity_series.csv')
    p.add_argument('--no-legacy-adjust', action='store_true', default=True, help='Disable initial-nonzero-exposed subtraction.')
    p.add_argument('--keep-duds', action='store_true', help='Retain never-exposed simulations.')
    args = p.parse_args()

    if args.graphs < 1:
        p.error('--graphs must be positive')
    if args.y_max is not None and args.y_max <= 0:
        p.error('--y-max must be positive')
    if args.drop_initial_steps < 0:
        p.error('--drop-initial-steps cannot be negative')
    if args.x_max is not None and args.x_min is not None and args.x_max <= args.x_min:
        p.error('--x-max must be greater than --x-min')

    apply_style(args.font_size)
    generated_root = args.generated_root or args.root / 'generated'
    outdir = args.output_dir or generated_root / 'paper_epidemic_clean'
    outdir.mkdir(parents=True, exist_ok=True)

    bpath = args.baseline or args.root / '2000_NHSN_sequences.csv'
    if not bpath.is_file():
        p.error(f'Empirical baseline not found: {bpath}')

    legacy_adjust = not args.no_legacy_adjust
    drop_duds = not args.keep_duds

    days, bv, bids = load_runs(bpath, args.state, legacy_adjust=legacy_adjust, drop_duds=drop_duds, drop_initial_steps=args.drop_initial_steps, mask_onset=not args.keep_onset_point)
    baseline_q = quantiles(bv)
    all_rows = summarize_runs(days, bv, bids, 'Empirical baseline', 'empirical', args.state, args.x_min, args.x_max)

    data = []
    for slug, label, color in SCENARIOS:
        graphs = {}
        for i in range(args.graphs):
            path = generated_root / slug / f'{i}.csv'
            if not path.is_file():
                warnings.warn(f'Missing {path}')
                continue
            d, v, ids = load_runs(path, args.state, legacy_adjust=legacy_adjust, drop_duds=drop_duds, drop_initial_steps=args.drop_initial_steps, mask_onset=not args.keep_onset_point)
            if d.shape != days.shape or not np.allclose(d, days, atol=1e-8):
                raise ValueError(f'Time axis differs from baseline in {path}')
            graphs[i] = {'q': quantiles(v), 'n_runs': len(ids)}
            all_rows.extend(summarize_runs(d, v, ids, label, i, args.state, args.x_min, args.x_max))
        if graphs:
            data.append((slug, label, color, graphs))
        else:
            warnings.warn(f'No readable graphs for {label}')

    if not data:
        raise SystemExit('No generated graph summaries found.')

    capacity_path = args.capacity_series or generated_root / 'paper_mixing_capacity' / 'shuffle_permutation_capacity_series.csv'
    capacities = load_capacity_series(capacity_path, [d[1] for d in data])
    plot_clean_three_levels(data, days, baseline_q, capacities, outdir, args.state,
                            args.example_graph, args.y_max, args.x_min, args.x_max, args.dpi,
                            'epidemic_three_levels_capacity_v11', args.font_size)
    print(f'[FIGURE] epidemic_three_levels_capacity_v11 ({len(data)} configurations)')

    run_df = pd.DataFrame(all_rows)
    run_df.to_csv(outdir / 'epidemic_run_summary.csv', index=False)
    peak_col = f'peak_{args.state}'
    area_col = f'{args.state}_person_days'
    graph_df = (run_df.groupby(['scenario', 'graph'], as_index=False)
                .agg(n_runs=(peak_col, 'count'),
                     median_peak=(peak_col, 'median'),
                     q25_peak=(peak_col, lambda s: s.quantile(0.25)),
                     q75_peak=(peak_col, lambda s: s.quantile(0.75)),
                     median_time_to_peak_days=('time_to_peak_days', 'median'),
                     median_person_days=(area_col, 'median')))
    graph_df.to_csv(outdir / 'epidemic_graph_summary.csv', index=False)
    scenario_df = (graph_df.loc[graph_df['graph'] != 'empirical']
                   .groupby('scenario', as_index=False)
                   .agg(n_graphs=('median_peak', 'count'),
                        retained_simulations=('n_runs', 'sum'),
                        median_graph_peak=('median_peak', 'median'),
                        min_graph_peak=('median_peak', 'min'),
                        max_graph_peak=('median_peak', 'max'),
                        q25_graph_peak=('median_peak', lambda v: v.quantile(0.25)),
                        q75_graph_peak=('median_peak', lambda v: v.quantile(0.75))))
    scenario_df.to_csv(outdir / 'epidemic_scenario_peak_summary.csv', index=False)
    print('\n[GRAPH-LEVEL PEAK SUMMARY]')
    print(scenario_df.to_string(index=False))

    empirical_median_peak = float(run_df.loc[run_df['scenario'] == 'Empirical baseline', peak_col].median())
    plot_peak_summary(graph_df.loc[graph_df['graph'] != 'empirical'], SCENARIOS,
                      empirical_median_peak, outdir, args.state, args.dpi)

    print(f'[SAVED] {outdir}')
    if legacy_adjust:
        print('Initialization adjustment: seed offset captured before timestamp deduplication; conditional subtraction preserved.')
    else:
        print('Legacy visualization adjustment disabled.')
    print(f'First post-initialization exposure point masked: {not args.keep_onset_point}.')
    print(f'Other leading timestamps excluded: {args.drop_initial_steps}.')
    end_label = 'end of recording' if args.x_max is None else f'day {args.x_max:g}'
    print(f'Trajectory and peak-analysis window: day {args.x_min:g} through {end_label} since first recorded step.')
    print('Peak and person-day summaries use the same selected raw/legacy preprocessing as the plotted trajectories.')


if __name__ == '__main__':
    main()
