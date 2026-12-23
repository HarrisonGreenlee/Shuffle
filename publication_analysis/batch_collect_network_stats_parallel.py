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
  ROOT/generated/<scenario>/<graph>.txt, graphs 0..49, ten scenarios.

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
import csv
import json
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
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
    p.add_argument('--resolution', choices=('both', 'monthly', 'epi'), default='monthly')
    p.add_argument('--exit-token', default='EXIT')
    p.add_argument('--overwrite', action='store_true')
    p.add_argument('--no-baseline', action='store_true')
    p.add_argument('--workers', type=int, default=4, help='Concurrent isolated statistics processes (default: 2).')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--_worker', action='store_true', help=argparse.SUPPRESS)
    p.add_argument('--_scenario', help=argparse.SUPPRESS)
    p.add_argument('--_graph', help=argparse.SUPPRESS)
    p.add_argument('--_input', type=Path, help=argparse.SUPPRESS)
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




STATUS_FIELDS = ('scenario', 'graph', 'resolution', 'status', 'snapshots_expected',
                 'snapshots_available', 'input_graph', 'series_csv', 'seconds', 'error')


def safe_name(s):
    return ''.join(c if c.isalnum() or c in '._-' else '_' for c in str(s))


def result_path(output, scenario, graph):
    return output / 'worker_results' / safe_name(scenario) / f'{graph}.json'


def log_path(output, scenario, graph):
    return output / 'worker_logs' / safe_name(scenario) / f'{graph}.log'


def resolution_list(args):
    return ('monthly', 'epi') if args.resolution == 'both' else (args.resolution,)


def dll_path(module_file):
    return module_file.parent / 'temporal_contact_matrix' / 'temporal_contact_matrix.dll'


def fresh_cache(cache, source, stats_module, dll):
    """Invalidate cached results following input or implementation replacement."""
    if not cache.is_file() or not source.is_file():
        return False
    cache_time = cache.stat().st_mtime_ns
    for dependency in (source, stats_module, dll):
        if dependency.is_file() and dependency.stat().st_mtime_ns > cache_time:
            return False
    return True


def worker_process(args):
    """Runs in its OWN Python process: native DLL global state is never shared."""
    output = args.output_dir or (args.generated_root or args.root / 'generated') / 'network_stats_batch'
    scenario, graph, source = args._scenario, args._graph, args._input
    grids = time_grids(args)
    statuses = []
    backend = None
    gen = None
    try:
        for res in resolution_list(args):
            ts, ends = grids[res]
            cache = output / 'series' / res / scenario / f'{graph}.csv'
            started = time.monotonic()
            status, error, available = 'computed', '', 0
            try:
                data = None
                if not args.overwrite and fresh_cache(cache, source, args.stats_module, dll_path(args.stats_module)):
                    try:
                        data = load_cache(cache, ts, ends, scenario, graph, res)
                        status = 'cached'
                    except Exception as exc:
                        print(f'[WARNING] Invalid cache {cache}: {exc}; recalculating', flush=True)
                if data is None:
                    if not source.is_file() or source.stat().st_size == 0:
                        status = 'missing_input'
                    else:
                        if backend is None:
                            backend = import_backend(args.stats_module)
                        if gen is None:
                            gen = backend.AdjacencyMatrixGenerator(str(source), exit_token=args.exit_token)
                        data = compute(backend, gen, ts, ends, scenario, graph, res)
                        save_csv(data, cache)
                if data is not None:
                    available = int(data['present_snapshot'].astype(str).str.lower().eq('true').sum())
                    if available < len(ts):
                        print(f'[WARNING] {scenario}/{graph} {res}: only {available}/{len(ts)} windows have data', flush=True)
            except Exception as exc:
                status, error = 'failed', f'{type(exc).__name__}: {exc}'
                traceback.print_exc()
            statuses.append({
                'scenario': scenario, 'graph': str(graph), 'resolution': res,
                'status': status, 'snapshots_expected': len(ts),
                'snapshots_available': available, 'input_graph': str(source),
                'series_csv': str(cache) if available else '',
                'seconds': round(time.monotonic() - started, 3), 'error': error,
            })
    finally:
        if gen is not None:
            try:
                gen.shutdown()
            except Exception:
                traceback.print_exc()
        path = result_path(output, scenario, graph)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix('.json.partial')
        temp.write_text(json.dumps(statuses, indent=2), encoding='utf-8')
        os.replace(temp, path)
    return 1 if any(x['status'] in ('failed', 'missing_input') for x in statuses) else 0


def compact_time(seconds):
    if seconds is None or not np.isfinite(seconds):
        return '--'
    seconds = max(0, int(seconds))
    if seconds >= 3600:
        return f'{seconds//3600}h{(seconds%3600)//60:02d}m'
    if seconds >= 60:
        return f'{seconds//60}m{seconds%60:02d}s'
    return f'{seconds}s'


def launch_one(args, output, scenario, graph, source):
    """Subprocess isolates NCLS's global DB and native crashes from other graphs."""
    outcome = result_path(output, scenario, graph)
    outcome.unlink(missing_ok=True)
    logfile = log_path(output, scenario, graph)
    logfile.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(Path(__file__).resolve()), '--_worker',
           '--root', str(args.root), '--generated-root', str(args.generated_root or args.root / 'generated'),
           '--output-dir', str(output), '--stats-module', str(args.stats_module),
           '--_scenario', scenario, '--_graph', str(graph), '--_input', str(source),
           '--resolution', args.resolution, '--exit-token', args.exit_token,
           '--monthly-start', args.monthly_start, '--monthly-end', args.monthly_end,
           '--epi-start-time', str(args.epi_start_time), '--epi-step', str(args.epi_step),
           '--epi-window', str(args.epi_window), '--epi-steps', str(args.epi_steps)]
    if args.overwrite:
        cmd.append('--overwrite')
    started = time.monotonic()
    try:
        with logfile.open('w', encoding='utf-8', errors='replace') as f:
            proc = subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, check=False)
        elapsed = time.monotonic() - started
        if not outcome.is_file():
            error = f'Worker exited {proc.returncode} without a result file; see {logfile}'
            statuses = [{
                'scenario': scenario, 'graph': str(graph), 'resolution': res,
                'status': 'failed', 'snapshots_expected': 0, 'snapshots_available': 0,
                'input_graph': str(source), 'series_csv': '', 'seconds': round(elapsed, 3), 'error': error,
            } for res in resolution_list(args)]
        else:
            statuses = json.loads(outcome.read_text(encoding='utf-8'))
            if proc.returncode and not any(s['status']=='failed' for s in statuses):
                for item in statuses:
                    item['status'] = 'failed'
                    item['error'] = f'Worker exited {proc.returncode}; see {logfile}'
        if not all(s['status'] in ('computed', 'cached') for s in statuses):
            try:
                with logfile.open('rb') as rawlog:
                    rawlog.seek(max(0, logfile.stat().st_size - 32768))
                    tail = rawlog.read().decode('utf-8', errors='replace').lower()
                if any(term in tail for term in ('memoryerror', 'out of memory',
                         'cannot allocate memory', 'bad allocation', 'bad_alloc',
                         'allocation failed', 'unable to allocate')):
                    for item in statuses:
                        if item['status'] == 'failed':
                            item['error'] = ('Possible memory exhaustion; '
                                             + (item['error'] or 'check worker log'))
            except OSError:
                pass
        else:
            logfile.unlink(missing_ok=True)
        return statuses, elapsed, str(logfile)
    except Exception as exc:
        elapsed = time.monotonic() - started
        return [{
            'scenario': scenario, 'graph': str(graph), 'resolution': res,
            'status': 'failed', 'snapshots_expected': 0, 'snapshots_available': 0,
            'input_graph': str(source), 'series_csv': '', 'seconds': round(elapsed, 3),
            'error': repr(exc),
        } for res in resolution_list(args)], elapsed, str(logfile)


def rebuild_combined(args, output, work, grids):
    """Stream valid per-graph caches into combined CSVs; avoid huge in-memory concat."""
    print('[MERGE] Rebuilding combined CSVs from validated per-graph caches.', flush=True)
    for res in resolution_list(args):
        ts, ends = grids[res]
        destination = output / f'network_stats_{res}.csv'
        temp = destination.with_suffix(destination.suffix + '.partial')
        rows, graph_count = 0, 0
        with temp.open('w', newline='', encoding='utf-8') as f:
            writer = csv.writer(f)
            writer.writerow(COLUMNS)
            for scenario, graph, source in work:
                cache = output / 'series' / res / scenario / f'{graph}.csv'
                if not fresh_cache(cache, source, args.stats_module, dll_path(args.stats_module)):
                    continue
                try:
                    data = load_cache(cache, ts, ends, scenario, graph, res)
                except Exception as exc:
                    print(f'[WARNING] Skipping invalid cache {cache}: {exc}', flush=True)
                    continue
                for row in data.itertuples(index=False, name=None):
                    writer.writerow(row)
                rows += len(data)
                graph_count += 1
        os.replace(temp, destination)
        print(f'[MERGE] {destination}: {rows:,} rows from {graph_count} graphs', flush=True)


def main(argv=None):
    args = arguments(argv)
    if args._worker:
        if not (args._scenario and args._graph and args._input):
            raise SystemExit('Worker arguments missing')
        return worker_process(args)
    if args.workers < 1 or args.graphs < 1:
        raise SystemExit('--workers and --graphs must be positive')
    grids = time_grids(args)
    generated = args.generated_root or args.root / 'generated'
    output = args.output_dir or generated / 'network_stats_batch'
    output.mkdir(parents=True, exist_ok=True)
    baseline = args.baseline_graph or args.root / '2000_NHSN_sequences.txt'
    work = []
    if not args.no_baseline:
        work.append(('Empirical baseline', 'empirical', baseline))
    work += [(s, str(i), generated / s / f'{i}.txt')
             for i in range(args.graphs) for s in SCENARIOS]
    total = len(work)
    print(f'Statistics: {total} graphs, {args.workers} independent processes, '
          f'resolution={args.resolution}', flush=True)
    print('Order: baseline first; then index round-robin across all ten configurations.', flush=True)
    print('Cache: reuses only matching, sufficiently recent per-graph CSVs.', flush=True)
    for res in resolution_list(args):
        ts, ends = grids[res]
        print(f'  {res}: {len(ts)} windows ({pd.Timestamp(ts[0], unit="s", tz="UTC"):%Y-%m-%d} '
              f'to {pd.Timestamp(ends[-1], unit="s", tz="UTC"):%Y-%m-%d})', flush=True)
    if args.dry_run:
        for s, g, p in work:
            print(f'[DRY RUN] {s}/{g}: {p}')
        return 0
    summary_path = output / 'network_stats_batch_status.csv'
    durations = []
    failures = 0
    done = 0
    skipped = 0
    start = time.monotonic()
    try:
        import psutil
    except ImportError:
        psutil = None
    with summary_path.open('w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=STATUS_FIELDS)
        writer.writeheader()
        pending = {}
        iterator = iter(work)
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            def enqueue():
                try:
                    job = next(iterator)
                except StopIteration:
                    return False
                fut = pool.submit(launch_one, args, output, *job)
                pending[fut] = job
                print(f'[START] {job[0]}/{job[1]}', flush=True)
                return True
            for _ in range(min(args.workers, total)):
                enqueue()
            while pending:
                completed, _ = wait(list(pending), timeout=30, return_when=FIRST_COMPLETED)
                if not completed:
                    if psutil:
                        vm = psutil.virtual_memory()
                        if vm.available < 3 * 1024**3:
                            print(f'[WARNING] Low available RAM: {vm.available / 1024**3:.1f} GiB. '
                                  'Reduce --workers if memory pressure persists.', flush=True)
                    elapsed = time.monotonic() - start
                    print(f'[RUNNING] {done}/{total} ({100*done/total:.1f}%) | '
                          f'active={len(pending)} | elapsed={compact_time(elapsed)} | '
                          f'avg successful compute={compact_time(np.mean(durations)) if durations else "--"}', flush=True)
                    continue
                for fut in completed:
                    scenario, graph, source = pending.pop(fut)
                    try:
                        statuses, elapsed, logfile = fut.result()
                    except Exception as exc:
                        elapsed, logfile = 0, str(log_path(output, scenario, graph))
                        statuses = [{
                            'scenario': scenario, 'graph': graph, 'resolution': res,
                            'status': 'failed', 'snapshots_expected': 0, 'snapshots_available': 0,
                            'input_graph': str(source), 'series_csv': '', 'seconds': 0, 'error': repr(exc),
                        } for res in resolution_list(args)]
                    for item in statuses:
                        writer.writerow(item)
                        if item['status'] in ('failed', 'missing_input'):
                            print(f'[WARNING] {item["status"].upper()} {scenario}/{graph} {item["resolution"]}: '
                                  f'{item["error"] or "input graph not yet available"} | log={logfile}', flush=True)
                    handle.flush()
                    done += 1
                    success = all(x['status'] in ('computed', 'cached') for x in statuses)
                    if success and any(x['status'] == 'computed' for x in statuses):
                        durations.append(elapsed)
                    if success and all(x['status'] == 'cached' for x in statuses):
                        skipped += 1
                    if not success:
                        failures += 1
                    avg = float(np.mean(durations)) if durations else None
                    remaining = total - done
                    eta = remaining * avg / args.workers if avg is not None else None
                    print(f'[{"OK" if success else "ERROR"}] {scenario}/{graph} '
                          f'{compact_time(elapsed)} | {done}/{total} ({100*done/total:.1f}%) '
                          f'| avg/job={compact_time(avg)} | ETA≈{compact_time(eta)} '
                          f'| errors={failures}', flush=True)
                    enqueue()
    rebuild_combined(args, output, work, grids)
    print(f'Complete: {done}/{total}; failed/missing={failures}; fully cached={skipped}; '
          f'mean computed graph runtime={compact_time(np.mean(durations)) if durations else "--"}; '
          f'total elapsed={compact_time(time.monotonic()-start)}', flush=True)
    print(f'Status: {summary_path}', flush=True)
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
