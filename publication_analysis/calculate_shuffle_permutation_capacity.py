#!/usr/bin/env python3
"""Time-dependent normalized Shuffle permutation-space capacity.

Default --mode publication reproduces the original ten-rule experiment.
--mode selected --rule "Shuffle by Year" [--rule ...] calculates one chosen combination.

Use beside the SAME shuffle.py/rules_registry.py and DRG plugin used for generation.
Only the original (unshuffled) JSONL is read; donor pools ALWAYS span the entire
input file, irrespective of --start/--end. No generated graphs or REPLAY needed.

Presence is defined by chronological EXIT state transitions throughout each JSONL
trajectory. Event sorting changes ONLY presence reconstruction, never the
first-event timestamp used for Shuffle pool membership. Each unsplit JSONL row is one shuffleable unit, even across repeated
admissions. If Shuffle was run with --exit-gap-seconds, pass the same option.

For rule r, the entire-source pool sizes are N_g and total N. Among the a_g(t)
original trajectories active at time t, the donor assignments (distinct donor
IDENTITIES) count is P(N_g,a_g)=N_g!/(N_g-a_g)!. Capacity is
 I_r(t) = sum_g log P(N_g,a_g(t)) / log P(N,a(t)).
Global capacity is sum_g log(N_g!)/log(N!).

This is a logarithmic permutation-space ratio, NOT the fraction of actual
permutations allowed and NOT a measure of observed patient-to-patient contacts.
The snapshots condition on the ORIGINAL active cohort (whose membership changes
under shuffling), not the ensemble of all possible shuffled hospital censuses.
Timestamp duplications are treated as DISTINCT donor identities.

Exports:
  shuffle_permutation_capacity_series.csv
  shuffle_permutation_capacity_summary.csv
Use --resolution event to output every unique EXIT/entry transition (large file),
--resolution 4h for REPLAY alignment, or --resolution daily (default).
"""
from __future__ import annotations

import argparse
import csv
import math
import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import shuffle as shuff
from rules_registry import RuleContext, all_rules

SCENARIOS = (
    ('Unconstrained Shuffle', ()),
    ('Same Year', ('Shuffle by Year',)),
    ('Month', ('Shuffle by Month',)),
    ('Year + Month', ('Shuffle by Year', 'Shuffle by Month')),
    ('Weekday + Time of Day', ('Shuffle by Day of the Week', 'Shuffle by Time of Day')),
    ('Year + Month + Weekday + Time of Day', ('Shuffle by Year', 'Shuffle by Month', 'Shuffle by Day of the Week', 'Shuffle by Time of Day')),
    ('DRG', ('__DRG__',)),
    ('DRG + Weekday + Time of Day', ('__DRG__', 'Shuffle by Day of the Week', 'Shuffle by Time of Day')),
    ('Year + Month + DRG', ('Shuffle by Year', 'Shuffle by Month', '__DRG__')),
    ('Year + Month + Weekday + Time of Day + DRG', ('Shuffle by Year', 'Shuffle by Month', 'Shuffle by Day of the Week', 'Shuffle by Time of Day', '__DRG__')),
)
DEFAULT_ROOT = Path(r'C:\Users\green\Desktop\Research\shuffle_git\NHSN_unit_dataset')


def epoch(dt):
    return int(dt.replace(tzinfo=timezone.utc).timestamp())


def parse_boundary(s):
    # Date alone is midnight UTC. Naive ISO timestamps treated as UTC.
    dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return epoch(dt)


def load_rule_functions(extra_plugins=()):
    """Load registered rule functions without demanding a DRG plugin.

    Custom/single-rule runs work even when the publication DRG plugin is absent.
    """
    auto = Path(__file__).resolve().parent / 'user_plugins.py'
    plugins = ([str(auto)] if auto.is_file() else []) + list(extra_plugins)
    shuff.ensure_plugins_loaded(plugins)
    return {name: rule.fn for name, rule in all_rules().items()}, plugins


def select_scenarios(funcs, *, mode='publication', selected_rules=(), drg_rule=None,
                     scenario_name=None):
    """Return (scenario_label, tuple(rule_names)) pairs.

    'publication' preserves precisely the historical ten-scenario definitions/order,
    including the month-only-across-years check. 'selected' evaluates exactly one
    user-chosen rule combination (empty = unconstrained).
    """
    if mode == 'selected':
        names = tuple(selected_rules)
        missing = [name for name in names if name not in funcs]
        if missing:
            raise ValueError(f'Selected shuffle rules missing from capacity registry: {missing}. Available: {list(funcs)}')
        if len(set(names)) != len(names):
            raise ValueError('Duplicate rules in selected capacity combination')
        return [(scenario_name or (' + '.join(names) if names else 'Unconstrained Shuffle'), names)]
    if mode != 'publication':
        raise ValueError(f'Unsupported capacity mode: {mode}')
    options = [name for name in funcs if 'drg' in name.lower()]
    if drg_rule is None:
        if len(options) != 1:
            raise ValueError('Expected one registered DRG rule for the publication preset; '
                             f'found {options}. Supply --drg-rule.')
        drg_rule = options[0]
    if drg_rule not in funcs:
        raise ValueError(f'DRG rule {drg_rule!r} not registered')
    scenarios = [(label, tuple(drg_rule if x == '__DRG__' else x for x in names))
                 for label, names in SCENARIOS]
    for label, names in scenarios:
        missing = [name for name in names if name not in funcs]
        if missing:
            raise ValueError(f'Missing rules for publication scenario {label}: {missing}')
    jan_a = shuff._evaluate_rule(funcs['Shuffle by Month'], RuleContext(datetime=datetime(2019, 1, 4), metadata={}))
    jan_b = shuff._evaluate_rule(funcs['Shuffle by Month'], RuleContext(datetime=datetime(2020, 1, 4), metadata={}))
    if jan_a != jan_b:
        raise ValueError('Month rule includes year; publication mode requires month-only across years.')
    return scenarios


def detect_rules(extra_plugins, drg_rule):
    """Backwards-compatible publication-mode resolver."""
    funcs, plugins = load_rule_functions(extra_plugins)
    return select_scenarios(funcs, mode='publication', drg_rule=drg_rule), funcs, plugins


def read_trajectories(source, threshold, exit_token, end, open_stays, event_order):
    """Read first-arrival rule keys and actual non-EXIT presence intervals.

    If a stay ends while in non-EXIT state without recorded EXIT, this is
    right-censored: fail by default; --open-stays through-end allows explicit
    carry-forward to the end of the selected plotting period.
    """
    split_threshold = timedelta(seconds=threshold) if threshold is not None else None
    trajectories = []     # (first datetime, metadata)
    intervals = []        # (entry Unix, exit Unix, trajectory index)
    censored = 0
    n_lines = 0
    unordered_segments = 0
    unordered_examples = []
    with source.open(encoding='utf-8') as handle:
        for lineno, raw in enumerate(handle, 1):
            if not raw.strip():
                continue
            n_lines += 1
            metadata, events = shuff._parse_input_row(raw, line_number=lineno)
            for segment in shuff._split_events_on_exit_gap(events, split_threshold, exit_token=exit_token):
                if not segment:
                    continue
                # Exact Shuffle eligibility: first EVENT, not each re-entry.
                idx = len(trajectories)
                trajectories.append((segment[0][1], metadata))
                # IMPORTANT: preserve segment[0] above for the Shuffle rule key.
                # Shuffle itself uses the first event in FILE order, even when
                # later event timestamps are not monotone. Only presence
                # reconstruction uses chronological order.
                timestamps = [dt for _, dt in segment]
                unordered = any(b < a for a, b in zip(timestamps, timestamps[1:]))
                if unordered:
                    unordered_segments += 1
                    if len(unordered_examples) < 10:
                        unordered_examples.append(lineno)
                    if event_order == 'strict':
                        raise ValueError(
                            f'Events out of order at input line {lineno}. '
                            'Use --event-order chronological to reconstruct '
                            'presence chronologically while retaining the '
                            'original first-event Shuffle anchor.')
                presence_events = (sorted(segment, key=lambda item: item[1])
                                   if event_order == 'chronological' else segment)
                active_start = None
                for room, dt in presence_events:
                    t = epoch(dt)
                    if room == exit_token:
                        if active_start is not None:
                            if t > active_start:
                                intervals.append((active_start, t, idx))
                            active_start = None
                    elif active_start is None:
                        active_start = t
                if active_start is not None:
                    censored += 1
                    if open_stays == 'through-end':
                        if end > active_start:
                            intervals.append((active_start, end, idx))
    if censored and open_stays == 'error':
        raise ValueError(
            f'{censored:,} trajectories end in a non-EXIT state. Presence end is unknown. '
            'Inspect input or use --open-stays through-end to carry them through '
            'the selected analysis end (explicit right-censoring assumption).')
    print(f'[ORDER] {unordered_segments:,} non-monotone trajectory segments; '
          f'example JSONL lines: {unordered_examples}', flush=True)
    if unordered_segments:
        print('[ORDER] Presence events sorted chronologically within each segment; '
              'first-event Shuffle anchor left unchanged.', flush=True)
    return trajectories, intervals, n_lines, censored


def initialize_pools(trajectories, scenario_rules, funcs):
    """Create per-scenario compact group IDs for ALL original trajectories."""
    identities = []
    sizes = []
    global_log = []
    for name, names in scenario_rules:
        index_by_key = {}
        group_sizes = []
        ids = []
        fns = [funcs[n] for n in names]
        for dt, metadata in trajectories:
            ctx = RuleContext(datetime=dt, metadata=metadata)
            key = tuple(shuff._evaluate_rule(fn, ctx) for fn in fns)
            gid = index_by_key.get(key)
            if gid is None:
                gid = len(group_sizes)
                index_by_key[key] = gid
                group_sizes.append(0)
            ids.append(gid)
            group_sizes[gid] += 1
        identities.append(ids)
        sizes.append(group_sizes)
        global_log.append(sum(math.lgamma(n + 1) for n in group_sizes))
        print(f'  [POOLS] {name}: {len(group_sizes):,} pools; largest {max(group_sizes):,}', flush=True)
    return identities, sizes, global_log


def prepare_events(intervals, start, end):
    """Build chronological changes including earlier admissions for active-at-start."""
    events = []
    for arrival, discharge, idx in intervals:
        if discharge <= start or arrival >= end:
            continue
        # Clip at start; entry effective at start if already present then.
        arrival = max(arrival, start)
        discharge = min(discharge, end)
        if discharge > arrival:
            events.append((arrival, +1, idx))
            events.append((discharge, -1, idx))
    events.sort(key=lambda z: (z[0], z[1]))  # EXIT before entry at same instant
    return events


def calculate(args, trajectories, intervals, rules, funcs, outdir, censored):
    n = len(trajectories)
    if n <= 1:
        raise ValueError('Need at least 2 total shuffleable trajectories')
    ids, sizes, logs_global = initialize_pools(trajectories, rules, funcs)
    ng = len(rules)
    counts = [[0] * len(pools) for pools in sizes]
    numerator = [0.0] * ng
    a = 0
    total_log = math.lgamma(n + 1)
    events = prepare_events(intervals, args.start, args.end)
    print(f'[PRESENCE] {len(intervals):,} intervals; {len(events):,} clipped transitions; '
          f'{censored:,} censored trajectory segments', flush=True)

    def apply_event(delta, index):
        nonlocal a
        if delta == +1:
            if a >= n:
                raise ValueError('More active trajectories than global shuffle population')
            for j in range(ng):
                gid = ids[j][index]
                before = counts[j][gid]
                remaining = sizes[j][gid] - before
                if remaining <= 0:
                    raise ValueError('Active patients exceed size of shuffle pool')
                numerator[j] += math.log(remaining)
                counts[j][gid] = before + 1
            a += 1
        else:
            if a <= 0:
                raise ValueError('EXIT without an active trajectory')
            for j in range(ng):
                gid = ids[j][index]
                before = counts[j][gid]
                if before <= 0:
                    raise ValueError('EXIT without presence in rule pool')
                numerator[j] -= math.log(sizes[j][gid] - before + 1)
                counts[j][gid] = before - 1
            a -= 1

    def capacity_rows(ts):
        denom = math.lgamma(n + 1) - math.lgamma(n - a + 1) if a else 0.0
        # Numerical error can produce tiny negative values for 0 entropy.
        for j, (scenario, names) in enumerate(rules):
            val = min(1.0, max(0.0, numerator[j] / denom)) if denom > 0 else None
            yield {'scenario': scenario, 'timestamp_unix': ts,
                   'time_utc': datetime.fromtimestamp(ts, timezone.utc).isoformat(),
                   'day': (ts - args.start) / 86400.0,
                   'n_active': a,
                   'capacity': '' if val is None else round(val, 12),
                   'log_permitted': round(numerator[j], 9),
                   'log_unconstrained': round(denom, 9),
                   'global_capacity': round(logs_global[j] / total_log, 12),
                   'n_pools_global': len(sizes[j])}

    series_cols = ['scenario', 'timestamp_unix', 'time_utc', 'day', 'n_active', 'capacity',
                   'log_permitted', 'log_unconstrained', 'global_capacity', 'n_pools_global']
    summary = [{'scenario': name, 'total_trajectories': n,
                'n_pools_global': len(sizes[j]),
                'global_capacity': logs_global[j] / total_log,
                'n_censored_trajectories': censored,
                'n_sampled': 0, 'n_nonempty_snapshots': 0,
                'mean_capacity': None, 'weighted_capacity': None,
                'min_capacity': None, 'max_capacity': None,
                '_sum': 0.0, '_sum_weighted': 0.0, '_sum_weights': 0}
               for j, (name, _) in enumerate(rules)]
    output = outdir / 'shuffle_permutation_capacity_series.csv'
    partial = output.with_suffix('.csv.partial')
    with partial.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=series_cols)
        writer.writeheader()
        p = 0

        def emit(ts):
            for j, row in enumerate(capacity_rows(ts)):
                writer.writerow(row)
                item = summary[j]
                item['n_sampled'] += 1
                if row['capacity'] != '':
                    c = float(row['capacity'])
                    item['n_nonempty_snapshots'] += 1
                    item['_sum'] += c
                    item['_sum_weighted'] += c * a
                    item['_sum_weights'] += a
                    item['min_capacity'] = c if item['min_capacity'] is None else min(item['min_capacity'], c)
                    item['max_capacity'] = c if item['max_capacity'] is None else max(item['max_capacity'], c)

        if args.resolution == 'event':
            while p < len(events) and events[p][0] < args.start:
                apply_event(events[p][1], events[p][2]); p += 1
            # Capture the initial state and each state after all changes at that timestamp.
            ts = args.start
            while p < len(events) and events[p][0] == ts:
                apply_event(events[p][1], events[p][2]); p += 1
            emit(ts)
            while p < len(events):
                ts = events[p][0]
                if ts >= args.end:
                    break
                while p < len(events) and events[p][0] == ts:
                    apply_event(events[p][1], events[p][2]); p += 1
                emit(ts)
        else:
            stride = (86400 if args.resolution == 'daily' else
                      14400 if args.resolution == '4h' else args.interval_seconds)
            ts = args.start + (args.snapshot_hour * 3600 if args.resolution == 'daily' else 0)
            while ts < args.end:
                while p < len(events) and events[p][0] <= ts:
                    apply_event(events[p][1], events[p][2]); p += 1
                emit(ts)
                ts += stride
    os.replace(partial, output)

    for s in summary:
        n_snap = s['n_nonempty_snapshots']
        s['mean_capacity'] = s['_sum'] / n_snap if n_snap else ''
        s['weighted_capacity'] = s['_sum_weighted'] / s['_sum_weights'] if s['_sum_weights'] else ''
        for k in ('_sum', '_sum_weighted', '_sum_weights'):
            del s[k]
    summary_output = outdir / 'shuffle_permutation_capacity_summary.csv'
    temp = summary_output.with_suffix('.csv.partial')
    with temp.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(summary[0]))
        writer.writeheader()
        writer.writerows(summary)
    os.replace(temp, summary_output)
    print(f'[SAVED] {output}')
    print(f'[SAVED] {summary_output}')
    print('[NOTE] All source trajectories (including those outside the displayed range) were included in pool sizes.')


def write_capacity_plot(csv_path: Path, png_path: Path,
                        global_capacity: float | None = None) -> None:
    """Plot one or multiple scenarios separately, including event-resolution CSVs."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    import csv
    from collections import Counter
    counts = Counter()
    # Two streaming passes avoid reading millions of event-based samples into RAM.
    with csv_path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["capacity"] != "":
                counts[row["scenario"]] += 1
    by_scenario, seen = {}, Counter()
    with csv_path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["capacity"] == "":
                continue
            name = row["scenario"]
            index = seen[name]
            seen[name] += 1
            interval = max(1, counts[name] // 7999)
            if index % interval != 0 and index != counts[name] - 1:
                continue
            entry = by_scenario.setdefault(name, {"x": [], "y": [], "global": float(row["global_capacity"])})
            entry["x"].append(datetime.fromtimestamp(int(row["timestamp_unix"]), timezone.utc))
            entry["y"].append(float(row["capacity"]))
    if not by_scenario:
        raise ValueError("No active-trajectory snapshots available for plotting")
    fig, ax = plt.subplots(figsize=(10.5, 5.2))
    for name, entry in by_scenario.items():
        xs, ys = entry["x"], entry["y"]
        if len(xs) > 8000:
            stride = (len(xs) - 1) / 7999
            indices = sorted({round(i * stride) for i in range(8000)})
            xs, ys = [xs[i] for i in indices], [ys[i] for i in indices]
        ax.plot(xs, ys, linewidth=1, label=f"{name} (global {entry['global']:.3f})")
    ax.set_ylim(-0.025, 1.025)
    ax.set_xlabel("Time (UTC)")
    ax.set_ylabel("Normalized log permutation-space capacity")
    ax.set_title("SHUFFLE capacity — original active cohort")
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=4, maxticks=10))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m-%d", tz=timezone.utc))
    ax.legend(loc="best", fontsize=8)
    fig.autofmt_xdate(rotation=25, ha="right")
    fig.tight_layout()
    fig.savefig(png_path, dpi=180)
    plt.close(fig)



def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    p.add_argument('--input', type=Path, help='Original unshuffled JSONL (default ROOT/2000_NHSN_sequences.jsonl)')
    p.add_argument('--output-dir', type=Path, help='Default ROOT/generated/paper_mixing_capacity')
    p.add_argument('--auto-range', action='store_true',
                   help='Sample the complete observed presence range automatically; overrides --start/--end')
    p.add_argument('--start', default='2020-03-01', help='Analysis period start UTC; YYYY-MM-DD or ISO timestamp')
    p.add_argument('--end', default='2020-05-01', help='Analysis period exclusive end UTC')
    p.add_argument('--resolution', choices=['daily', '4h', 'custom', 'event'], default='daily',
                   help='Daily, four-hour, arbitrary positive seconds, or entry/exit events')
    p.add_argument('--interval-seconds', type=int, default=None,
                   help='Positive sampling stride in seconds for --resolution custom')
    p.add_argument('--snapshot-hour', type=int, default=12, help='UTC hour for daily snapshots; 0..23')
    p.add_argument('--exit-token', default='EXIT')
    p.add_argument('--event-order', choices=['chronological', 'strict'], default='chronological',
                   help='Sort events for presence reconstruction only (default), or fail on any non-monotone segment.')
    p.add_argument('--exit-gap-seconds', type=float, help='Use same splitting option, if any, used by Shuffle generation')
    p.add_argument('--open-stays', choices=['error', 'through-end'], default='error',
                   help='How to handle trajectories whose final event is not EXIT')
    p.add_argument('--plugin', action='append', default=[], help='Additional Shuffle rule plugin file')
    p.add_argument('--drg-rule', help='Exact registered DRG rule name if autodetection is ambiguous')
    p.add_argument('--list-rules', action='store_true')
    p.add_argument('--plot', action='store_true', help='Also write shuffle_permutation_capacity.png (requires matplotlib)')
    p.add_argument('--mode', choices=['publication', 'selected'], default='publication',
                   help='Publication = unchanged ten-rule experiment; selected = one rule combination')
    p.add_argument('--rule', action='append', default=[],
                   help='Registered rule name; repeat to combine (selected mode only)')
    p.add_argument('--scenario-name', help='Optional label for the selected rule combination')
    args = p.parse_args()
    if not 0 <= args.snapshot_hour <= 23:
        p.error('--snapshot-hour must be 0..23')
    if args.resolution == 'custom':
        if args.interval_seconds is None or args.interval_seconds <= 0:
            p.error('--resolution custom requires --interval-seconds to be a positive integer')
    elif args.interval_seconds is not None:
        p.error('--interval-seconds is only accepted with --resolution custom')
    if args.exit_gap_seconds is not None and args.exit_gap_seconds < 0:
        p.error('--exit-gap-seconds must be nonnegative')
    if not args.auto_range:
        args.start = parse_boundary(args.start)
        args.end = parse_boundary(args.end)
        if args.end <= args.start:
            p.error('--end must be after --start')
    else:
        # Only used for optional right-censoring; the GUI retains strict EXIT policy.
        args.start, args.end = None, 253402300799
    funcs, plugins = load_rule_functions(args.plugin)
    if args.list_rules:
        print('\n'.join(funcs))
        return
    if args.mode == 'publication' and args.rule:
        p.error('--rule is only valid with --mode selected')
    rules = select_scenarios(funcs, mode=args.mode, selected_rules=args.rule,
                             drg_rule=args.drg_rule, scenario_name=args.scenario_name)
    source = args.input or args.root / '2000_NHSN_sequences.jsonl'
    if not source.is_file():
        p.error(f'Original JSONL not found: {source}')
    outdir = args.output_dir or args.root / 'generated' / 'paper_mixing_capacity'
    outdir.mkdir(parents=True, exist_ok=True)
    print(f'[INPUT] {source}')
    print(f'[SHUFFLE] Registered rule definitions from {shuff.__file__}')
    print(f'[PLUGIN] {plugins}')
    trajectories, intervals, n_rows, censored = read_trajectories(
        source, args.exit_gap_seconds, args.exit_token, args.end, args.open_stays, args.event_order)
    if args.auto_range:
        if not intervals:
            p.error('No closed, nonempty occupancy intervals to determine automatic range')
        args.start = min(t0 for t0, _, _ in intervals)
        args.end = max(t1 for _, t1, _ in intervals) + 1
    print(f'[WINDOW] {datetime.fromtimestamp(args.start, timezone.utc).isoformat()} to '
          f'{datetime.fromtimestamp(args.end, timezone.utc).isoformat()} (exclusive); '
          f'resolution={args.resolution}; interval_seconds={args.interval_seconds}')
    print(f'[SOURCE] {n_rows:,} JSONL rows -> {len(trajectories):,} shuffle units; '
          f'{len(intervals):,} observed presence intervals')
    calculate(args, trajectories, intervals, rules, funcs, outdir, censored)
    if args.plot:
        plot_path = outdir / "shuffle_permutation_capacity.png"
        write_capacity_plot(outdir / "shuffle_permutation_capacity_series.csv", plot_path)
        print(f"[SAVED] {plot_path}")


if __name__ == '__main__':
    main()
