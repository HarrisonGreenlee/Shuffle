#!/usr/bin/env python3
"""Collect temporal network statistics, with no epidemic analysis or plotting.

Two independently cached time resolutions, for the empirical baseline and every
synthetic contact graph:

  monthly: Jan 2016--Dec 2021, calendar-aligned monthly contact windows.
  epi:     183 nonoverlapping 4-hour contact windows, starting 2020-03-01 UTC.

A calendar-month statistic describes contacts accumulated DURING that month,
not a sample from a single day. Patients present are determined by the backend.

Default inputs:
  ROOT/2000_NHSN_sequences.txt
  ROOT/generated/<scenario>/<graph>.txt, graphs 0..49, nine scenarios.

Default outputs, under ROOT/generated/network_stats_batch/:
  series/monthly/<scenario>/<graph>.csv       (resumable independent files)
  series/epi/<scenario>/<graph>.csv
  network_stats_monthly.csv                   (all monthly rows)
  network_stats_epi.csv                       (all four-hour rows)
  network_stats_batch_status.csv
  network_stats_batch.log

The two combined CSVs are rebuilt at the end from the individual cached CSVs.
No REPLAY data are opened. No correlations or figures are computed.

Run with Python next to network_stats.py, with the native temporal-contact DLL
and its dependencies available as required by that existing backend.
"""
from __future__ import annotations

import argparse
import importlib.util
import logging
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

SCENARIOS = (
    'Unconstrained Shuffle',
    'Same Year',
    'Month',
    'Year + Month',
    'Weekday + Time of Day',
    'Year + Month + Weekday + Time of Day',
    'DRG',
    'DRG + Weekday + Time of Day',
    'Year + Month + DRG',
    'Year + Month + Weekday + Time of Day + DRG',
)
DEFAULT_ROOT = Path(r'C:\Users\green\Desktop\Research\shuffle_git\NHSN_unit_dataset')
DEFAULT_EPI_START = 1583020800  # 2020-03-01T00:00:00Z
METRICS = (
    'num_nodes', 'total_weight', 'num_edges', 'strength_mean', 'strength_max',
    'strength_min', 'degree_mean', 'degree_max', 'mean_edge_weight',
    'weighted_density', 'unweighted_density', 'connected_components',
    'largest_component', 'eig_centrality_mean', 'eig_centrality_max',
)
COLUMNS = (
    'scenario', 'graph', 'resolution', 'timestamp_unix', 'window_end_unix',
    'time_utc', 'window_end_utc', 'day', 'present_snapshot', *METRICS,
)


def arguments(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    p.add_argument('--generated-root', type=Path)
    p.add_argument('--output-dir', type=Path)
    p.add_argument('--baseline-graph', type=Path)
    p.add_argument('--stats-module', type=Path, default=Path(__file__).resolve().parent / 'network_stats.py')
    p.add_argument('--graphs', type=int, default=50)
    p.add_argument('--monthly-start', default='2016-01', metavar='YYYY-MM',
                   help='First full-history calendar month (inclusive).')
    p.add_argument('--monthly-end', default='2022-01', metavar='YYYY-MM',
                   help='Calendar month boundary after last month (exclusive).')
    p.add_argument('--epi-start-time', type=int, default=DEFAULT_EPI_START)
    p.add_argument('--epi-step', type=int, default=14400)
    p.add_argument('--epi-window', type=int, default=14400)
    p.add_argument('--epi-steps', type=int, default=183)
    p.add_argument('--resolution', choices=('both', 'monthly', 'epi'), default='both')
    p.add_argument('--exit-token', default='EXIT')
    p.add_argument('--overwrite', action='store_true')
    p.add_argument('--no-baseline', action='store_true')
    return p.parse_args(argv)


def logger_for(folder):
    folder.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger('shuffle_stats_full_and_epi')
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    h = logging.FileHandler(folder / 'network_stats_batch.log', encoding='utf-8')
    h.setFormatter(logging.Formatter('%(asctime)s | %(levelname)s | %(message)s'))
    logger.addHandler(h)
    logger.propagate = False
    return logger


def import_backend(path):
    if not path.is_file():
        raise FileNotFoundError(f'Cannot find network_stats.py: {path}')
    spec = importlib.util.spec_from_file_location('shuffle_network_stats_backend', path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f'Cannot load stats backend: {path}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def time_grids(args):
    try:
        begin = pd.Period(args.monthly_start, freq='M')
        end = pd.Period(args.monthly_end, freq='M')
    except Exception as exc:
        raise ValueError('Monthly boundaries must be YYYY-MM') from exc
    if end <= begin:
        raise ValueError('--monthly-end must be later than --monthly-start')
    month_periods = pd.period_range(start=begin, end=end - 1, freq='M')
    boundaries = pd.to_datetime([x.start_time for x in month_periods] + [end.start_time], utc=True)
    # Do NOT divide DatetimeIndex.asi8 by 10**9: Pandas 3 can use
    # microsecond-resolution datetime storage instead of nanoseconds.
    # Timestamp.timestamp() returns Unix seconds independent of storage unit.
    epoch_seconds = np.asarray([int(item.timestamp()) for item in boundaries], dtype=np.int64)
    monthly_ts = epoch_seconds[:-1]
    monthly_end = epoch_seconds[1:]
    # Fail immediately rather than silently sweeping January 1970.
    if (monthly_ts[0] < 946684800 or monthly_end[-1] > 4102444800
            or np.any(monthly_end <= monthly_ts)
            or np.any(monthly_ts[1:] != monthly_end[:-1])):
        raise ValueError("Implausible or invalid monthly Unix-second boundaries; "
                         "check --monthly-start and --monthly-end (supported 2000-2099).")
    epi_ts = args.epi_start_time + np.arange(args.epi_steps, dtype=np.int64) * args.epi_step
    epi_end = epi_ts + args.epi_window
    return {
        'monthly': (np.asarray(monthly_ts, dtype=np.int64), np.asarray(monthly_end, dtype=np.int64)),
        'epi': (np.asarray(epi_ts, dtype=np.int64), np.asarray(epi_end, dtype=np.int64)),
    }


def standardize(raw, ts, ends, scenario, graph, resolution, day_origin):
    if raw is None or raw.empty or 'time' not in raw:
        raise ValueError('Statistics backend returned no usable snapshot rows')
    data = raw.copy()
    data['time'] = pd.to_numeric(data['time'], errors='raise').astype(np.int64)
    if data['time'].duplicated().any():
        raise ValueError('Duplicate timestamps returned by statistics backend')
    if not data['time'].isin(ts).all():
        raise ValueError('Backend returned times outside expected grid')
    data = data.set_index('time').reindex(ts)
    for metric in METRICS:
        if metric not in data:
            data[metric] = np.nan
        data[metric] = pd.to_numeric(data[metric], errors='coerce')
    data['scenario'] = scenario
    data['graph'] = str(graph)
    data['resolution'] = resolution
    data['timestamp_unix'] = ts
    data['window_end_unix'] = ends
    data['time_utc'] = pd.to_datetime(ts, unit='s', utc=True).strftime('%Y-%m-%dT%H:%M:%SZ')
    data['window_end_utc'] = pd.to_datetime(ends, unit='s', utc=True).strftime('%Y-%m-%dT%H:%M:%SZ')
    data['day'] = (ts - day_origin) / 86400.0
    data['present_snapshot'] = data[list(METRICS)].notna().any(axis=1)
    return data[list(COLUMNS)].reset_index(drop=True)


def load_cache(path, ts, ends, scenario, graph, resolution):
    d = pd.read_csv(path)
    if not set(COLUMNS).issubset(d.columns) or len(d) != len(ts):
        raise ValueError('Cache is missing expected columns or snapshot rows')
    if not np.array_equal(pd.to_numeric(d['timestamp_unix']).to_numpy(dtype=np.int64), ts):
        raise ValueError('Cached timestamp grid does not match')
    if not np.array_equal(pd.to_numeric(d['window_end_unix']).to_numpy(dtype=np.int64), ends):
        raise ValueError('Cached snapshot window ends do not match')
    if not (d['scenario'].astype(str) == scenario).all():
        raise ValueError('Cached scenario differs')
    if not (d['graph'].astype(str) == str(graph)).all():
        raise ValueError('Cached graph ID differs')
    if not (d['resolution'].astype(str) == resolution).all():
        raise ValueError('Cached resolution differs')
    return d[list(COLUMNS)]


def save_csv(df, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.partial')
    try:
        df.to_csv(tmp, index=False)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def compute(backend, gen, ts, ends, scenario, graph, resolution):
    if resolution == 'epi':
        raw = backend.temporal_sweep(
            gen, t_start=int(ts[0]), step=int(ts[1] - ts[0]) if len(ts) > 1 else int(ends[0] - ts[0]),
            num_steps=len(ts), window_size=int(ends[0] - ts[0]), directed=False,
        )
    else:
        # Month lengths vary, so each call must use that calendar month's window.
        pieces = []
        for i, (start, stop) in enumerate(zip(ts, ends), 1):
            print(f'    monthly {i}/{len(ts)}: {pd.Timestamp(start, unit="s", tz="UTC"):%Y-%m}', flush=True)
            df = backend.temporal_sweep(gen, t_start=int(start), step=1,
                                        num_steps=1, window_size=int(stop - start), directed=False)
            if df is not None and not df.empty:
                pieces.append(df)
        raw = pd.concat(pieces, ignore_index=True) if pieces else pd.DataFrame()
    return standardize(raw, ts, ends, scenario, graph, resolution, int(ts[0]))


def main(argv=None):
    args = arguments(argv)
    if args.graphs <= 0 or args.epi_steps <= 0 or args.epi_step <= 0 or args.epi_window <= 0:
        raise SystemExit('ERROR: Graph count and epidemic grid parameters must be positive')
    if not args.exit_token:
        raise SystemExit('ERROR: --exit-token cannot be empty')
    try:
        grids = time_grids(args)
    except ValueError as exc:
        raise SystemExit(f'ERROR: {exc}') from exc
    resolutions = ('monthly', 'epi') if args.resolution == 'both' else (args.resolution,)
    generated = args.generated_root or args.root / 'generated'
    output = args.output_dir or generated / 'network_stats_batch'
    baseline = args.baseline_graph or args.root / '2000_NHSN_sequences.txt'
    log = logger_for(output)
    work = []
    if not args.no_baseline:
        work.append(('Empirical baseline', 'empirical', baseline))
    work += [(s, str(i), generated / s / f'{i}.txt')
             for i in range(args.graphs) for s in SCENARIOS]
    print(f'Collecting {len(work)} graphs, resolutions={", ".join(resolutions)}', flush=True)
    for res in resolutions:
        ts, ends = grids[res]
        print(f'  {res}: {len(ts)} windows, {pd.Timestamp(ts[0], unit="s", tz="UTC")} to '
              f'{pd.Timestamp(ends[-1], unit="s", tz="UTC")}', flush=True)
    log.info('Start: graphs=%d resolutions=%s, monthly=[%s,%s) epi_start=%s',
             len(work), resolutions, args.monthly_start, args.monthly_end, args.epi_start_time)
    missing_at_start = [(s, g) for s, g, path in work if not path.is_file()]
    if missing_at_start:
        print(f'[WARN] {len(missing_at_start)} graph files missing at startup; will check each when reached.', flush=True)
        log.warning('Missing at startup: %s', missing_at_start)
    backend = None
    collected = {res: [] for res in resolutions}
    statuses = []
    for ix, (scenario, graph, path) in enumerate(work, 1):
        print(f'[{ix}/{len(work)}] {scenario}/{graph}', flush=True)
        gen = None
        for res in resolutions:
            ts, ends = grids[res]
            cache = output / 'series' / res / scenario / f'{graph}.csv'
            data = None
            status = 'computed'
            error = ''
            try:
                if cache.is_file() and not args.overwrite:
                    try:
                        data = load_cache(cache, ts, ends, scenario, graph, res)
                        status = 'cached'
                    except Exception as exc:
                        log.warning('Invalid cache %s: %s. Recomputing.', cache, exc)
                if data is None:
                    if not path.is_file():
                        status = 'missing_input'
                    else:
                        if backend is None:
                            backend = import_backend(args.stats_module)
                        if gen is None:
                            gen = backend.AdjacencyMatrixGenerator(str(path), exit_token=args.exit_token)
                        data = compute(backend, gen, ts, ends, scenario, graph, res)
                        save_csv(data, cache)
                if data is not None:
                    available = int(data['present_snapshot'].astype(str).str.lower().eq('true').sum())
                    collected[res].append(data)
                    if available < len(ts):
                        log.warning('Incomplete %s/%s %s: %d/%d windows', scenario, graph, res, available, len(ts))
                else:
                    available = 0
            except Exception as exc:
                status, error, available = 'failed', str(exc), 0
                log.error('FAILED %s/%s (%s) input=%s\n%s',
                          scenario, graph, res, path, traceback.format_exc())
            statuses.append({
                'scenario': scenario, 'graph': graph, 'resolution': res,
                'status': status, 'snapshots_expected': len(ts),
                'snapshots_available': available,
                'input_graph': str(path), 'series_csv': str(cache) if data is not None else '',
                'error': error,
            })
            print(f'  {res}: {status}, {available}/{len(ts)} windows' + (f' ERROR: {error}' if error else ''), flush=True)
            log.info('%s %s/%s %s available=%d/%d %s', status, scenario, graph, res, available, len(ts), error)
            save_csv(pd.DataFrame(statuses), output / 'network_stats_batch_status.csv')
        if gen is not None:
            try:
                gen.shutdown()
            except Exception:
                log.error('FAILED shutdown for %s/%s\n%s', scenario, graph, traceback.format_exc())
    for res in resolutions:
        if collected[res]:
            destination = output / f'network_stats_{res}.csv'
            result = pd.concat(collected[res], ignore_index=True)
            save_csv(result, destination)
            print(f'[DONE] {destination}: {len(result):,} rows', flush=True)
            log.info('Saved %s rows=%d', destination, len(result))
        else:
            print(f'[WARN] No data collected for {res}', flush=True)
    counts = pd.Series([x['status'] for x in statuses]).value_counts().to_dict()
    print(f'Status counts: {counts}', flush=True)
    log.info('Completed: %s', counts)
    return 0 if any(collected.values()) else 1


if __name__ == '__main__':
    sys.exit(main())
