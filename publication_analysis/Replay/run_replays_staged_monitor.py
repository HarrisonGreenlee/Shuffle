#!/usr/bin/env python3
"""Run 500 shuffled REPLAY epidemic networks with progress and RAM monitoring.

Two sequential phases process all ten scenarios at indices 0..29 and 30..49.
Outputs each CSV beside its generated graph (for example generated/DRG/0.csv).
Preserves existing nonempty CSVs unless --overwrite. Phases validate inputs.

Examples:
  C:\\Python314\\python.exe run_replays_staged_monitor.py --workers 2
  C:\\Python314\\python.exe run_replays_staged_monitor.py --phase ready30 --workers 2
  C:\\Python314\\python.exe run_replays_staged_monitor.py --dry-run

Install psutil for live host/process memory monitoring: pip install psutil
Without psutil, REPLAY errors and common OOM messages are still detected in logs.
"""
from __future__ import annotations

import argparse
import csv
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

try:
    import psutil
except ImportError:
    psutil = None

DEFAULT_ROOT = Path(r"C:\Users\green\Desktop\Research\shuffle_git\NHSN_unit_dataset")
DEFAULT_REPLAY = r"C:\Users\green\Desktop\Research\Replay\replay.exe"
EXPERIMENT_NAME = "replay_epi_p00075_active5_61days"
READY = (
    "DRG", "DRG + Weekday + Time of Day", 
    "Month",
    "Unconstrained Shuffle", "Same Year",
    "Year + Month", "Weekday + Time of Day",
    "Year + Month + Weekday + Time of Day", "Year + Month + DRG",
    "Year + Month + Weekday + Time of Day + DRG",
)
REPLAY_ARGS = (
    "--M", "1000",
    "--step-size", "14400.0",
    "--iterations", "366",
    "--initial-infected-count", "5",
    "--seed-from-active-contacts",
    "--seed-rng", "12345",
    "--infect-prob", "0.00075",
    "--exposed-duration", "86400",
    "--infectious-duration", "259200",
    "--resistant-duration", "7776000",
    "--start-time", "1583020800",
    "--static-network-duration", "86400",
)
PHASES = (
    ("ready30", READY, 0, 30),
    ("ready50", READY, 30, 50),
)
FIELDS = (
    "timestamp_utc", "phase", "configuration", "index", "status",
    "input_path", "output_path", "seconds", "error", "memory_warning",
    "peak_process_rss_gib", "min_system_available_gib",
)
OOM_RE = re.compile(
    r"out.of.memory|cannot allocate memory|bad.alloc|cuda.error.out.of.memory|"
    r"cudaerrormemoryallocation|hiperroroutofmemory|allocation failed|"
    r"memory allocation (?:failed|error)|not enough memory|"
    r"insufficient (?:memory|resources)|std::bad_alloc|gpu memory exhausted",
    re.IGNORECASE,
)
WINDOWS_OOM_CODES = {0xC0000017, 0xC000009A, 0xC000012D}


@dataclass(frozen=True)
class Job:
    phase: str
    configuration: str
    index: int
    source: Path
    destination: Path


@dataclass
class Result:
    job: Job
    status: str
    seconds: float = 0.0
    error: str = ""
    memory_warning: str = ""
    peak_process_rss_gib: float | None = None
    min_system_available_gib: float | None = None


def args_parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--generated-dir", type=Path)
    parser.add_argument("--replay", default=DEFAULT_REPLAY)
    parser.add_argument("--output-dir", type=Path, help="CSV output directory (default: generated/, alongside the .txt graphs)")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--phase", choices=("all", *(p[0] for p in PHASES)), default="all")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--memory-warning-gib", type=float, default=3.0,
                        help="Warn if available system RAM drops below this many GiB (default 3)")
    parser.add_argument("--poll-seconds", type=float, default=2.0,
                        help="Memory sampling interval per running process (default 2)")
    parser.add_argument("--heartbeat-seconds", type=float, default=60.0,
                        help="Print progress even if no jobs finish (default 60)")
    return parser.parse_args(argv)


def jobs_for(generated, output_dir, phase):
    name, configs, first, after = phase
    for idx in range(first, after):
        for config in configs:
            directory = generated / config
            yield Job(name, config, idx, directory / f"{idx}.txt", output_dir / config / f"{idx}.csv")


def complete(job):
    return job.destination.is_file() and job.destination.stat().st_size > 0


def input_ready(job):
    return job.source.is_file() and job.source.stat().st_size > 0


def fmt_duration(seconds):
    if seconds is None:
        return "unknown"
    seconds = max(0, int(round(seconds)))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}h {m:02}m {s:02}s" if h else f"{m}m {s:02}s"


def sample_process(pid):
    if psutil is None:
        return None
    try:
        process = psutil.Process(pid)
        total = process.memory_info().rss
        for child in process.children(recursive=True):
            try:
                total += child.memory_info().rss
            except (psutil.Error, OSError):
                pass
        return total / 1024**3
    except (psutil.Error, OSError):
        return None


def inspect_log_for_memory(log_path):
    """Inspect log after completion; stream one line at a time (no huge reads)."""
    hits = []
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if OOM_RE.search(line):
                    hits.append(line.strip()[:220])
                    if len(hits) == 3:
                        break
    except OSError:
        return ""
    return " | ".join(hits)


def run_job(job, replay, memory_threshold, poll_seconds):
    job.destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = job.destination.with_name(f".{job.index}.replay_tmp.csv")
    log_path = job.destination.with_name(f".{job.index}.replay_stdout.log")
    start = time.monotonic()
    peak_rss = None
    lowest_available = None
    warnings = []
    try:
        if not input_ready(job):
            return Result(job, "MISSING_INPUT", error="Graph missing or empty")
        tmp.unlink(missing_ok=True)
        command = [replay, str(job.source), *REPLAY_ARGS,
                   "--summary-out", str(tmp), "--disable-debug-prints"]
        with log_path.open("w", encoding="utf-8", errors="replace") as out:
            with subprocess.Popen(command, stdout=out, stderr=subprocess.STDOUT) as proc:
                while proc.poll() is None:
                    if psutil is not None:
                        try:
                            available = psutil.virtual_memory().available / 1024**3
                            lowest_available = available if lowest_available is None else min(available, lowest_available)
                        except (psutil.Error, OSError):
                            pass
                        rss = sample_process(proc.pid)
                        if rss is not None:
                            peak_rss = rss if peak_rss is None else max(rss, peak_rss)
                    time.sleep(poll_seconds)
                code = proc.returncode
        if lowest_available is not None and lowest_available < memory_threshold:
            warnings.append(f"Low available system RAM: {lowest_available:.2f} GiB")
        if code != 0:
            if code in (137, -9) or (code & 0xFFFFFFFF) in WINDOWS_OOM_CODES:
                warnings.append(f"Possible OOM/OS resource termination (exit {code})")
            detail = inspect_log_for_memory(log_path)
            if detail:
                warnings.append(f"Memory error in REPLAY log: {detail}")
            return Result(job, "FAILED", time.monotonic() - start,
                          f"REPLAY exit {code}; see {log_path}", " | ".join(warnings),
                          peak_rss, lowest_available)
        if not tmp.is_file() or tmp.stat().st_size == 0:
            detail = inspect_log_for_memory(log_path)
            if detail:
                warnings.append(f"Memory error in REPLAY log: {detail}")
            return Result(job, "FAILED", time.monotonic() - start,
                          f"No nonempty CSV output; see {log_path}", " | ".join(warnings),
                          peak_rss, lowest_available)
        os.replace(tmp, job.destination)
        detail = inspect_log_for_memory(log_path)
        if detail:
            warnings.append(f"Memory message in REPLAY log: {detail}")
        if not warnings:
            log_path.unlink(missing_ok=True)
        return Result(job, "SUCCESS", time.monotonic() - start,
                      memory_warning=" | ".join(warnings),
                      peak_process_rss_gib=peak_rss,
                      min_system_available_gib=lowest_available)
    except (OSError, Exception) as exc:
        return Result(job, "FAILED", time.monotonic() - start,
                      f"{type(exc).__name__}: {exc} (log: {log_path})", " | ".join(warnings),
                      peak_rss, lowest_available)
    finally:
        tmp.unlink(missing_ok=True)


def summary_row(result):
    job = result.job
    return dict(timestamp_utc=datetime.now(timezone.utc).isoformat(),
                phase=job.phase, configuration=job.configuration,
                index=job.index, status=result.status,
                input_path=str(job.source), output_path=str(job.destination),
                seconds=round(result.seconds, 3), error=result.error,
                memory_warning=result.memory_warning,
                peak_process_rss_gib="" if result.peak_process_rss_gib is None else round(result.peak_process_rss_gib, 3),
                min_system_available_gib="" if result.min_system_available_gib is None else round(result.min_system_available_gib, 3))


def main(argv=None):
    args = args_parse(argv)
    if args.workers < 1 or args.poll_seconds <= 0 or args.heartbeat_seconds <= 0 or args.memory_warning_gib < 0:
        raise SystemExit("ERROR: workers, polling, heartbeat must be positive; memory threshold nonnegative")
    generated = (args.generated_dir or args.root / "generated").expanduser().resolve()
    output_dir = (args.output_dir or generated).expanduser().resolve()
    log_dir = (args.root / f"{EXPERIMENT_NAME}_batch_logs").expanduser().resolve()
    if not generated.is_dir():
        raise SystemExit(f"ERROR: generated directory missing: {generated}")
    if not args.dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("replay_staged_monitor")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    if not args.dry_run:
        logger.addHandler(logging.FileHandler(log_dir / "replay_staged_monitor.log", encoding="utf-8"))
    selected_phases = [p for p in PHASES if args.phase in ("all", p[0])]
    all_jobs = [job for phase in PHASES for job in jobs_for(generated, output_dir, phase)]
    selected_jobs = [job for phase in selected_phases for job in jobs_for(generated, output_dir, phase)]
    total = len(all_jobs)
    initial_done = sum(complete(job) for job in all_jobs) if not args.overwrite else 0
    print(f"REPLAY executable: {args.replay}", flush=True)
    print(f"CSV output directory: {output_dir}", flush=True)
    print(f"REPLAY settings: {' '.join(REPLAY_ARGS)}", flush=True)
    print(f"Schedule: {len(selected_jobs)} selected / {total} total jobs; workers={args.workers}; "
          f"already complete={initial_done}/{total} ({initial_done/total:.1%})", flush=True)
    if psutil is None:
        print("[INFO] psutil not installed; live memory measurements unavailable. "
              "Install with: C:\\Python314\\python.exe -m pip install psutil", flush=True)
    else:
        ram = psutil.virtual_memory()
        print(f"[RAM] Available {ram.available/1024**3:.1f} GiB / total {ram.total/1024**3:.1f} GiB", flush=True)
    if args.overwrite:
        print("[WARNING] --overwrite enabled: completed CSVs will be replaced for selected phases.", flush=True)
    summary = log_dir / "replay_staged_monitor_summary.csv"
    if args.dry_run:
        for phase in selected_phases:
            jobs = list(jobs_for(generated, output_dir, phase))
            missing = [job for job in jobs if not input_ready(job) and (args.overwrite or not complete(job))]
            done = sum(complete(job) for job in jobs)
            print(f"  {phase[0]}: {done}/{len(jobs)} existing CSVs, {len(missing)} pending graphs missing")
            if missing:
                print(f"    First missing: {missing[0].source}")
        print("Dry run complete; no REPLAY processes launched.")
        return 0

    is_new = not summary.is_file() or summary.stat().st_size == 0
    completed_this_run = 0
    failed_this_run = 0
    durations = []
    overall_start = time.monotonic()

    def progress(phase_name, phase_jobs, running=0, heartbeat=False):
        phase_done = sum(complete(job) for job in phase_jobs)
        global_done = sum(complete(job) for job in all_jobs)
        phase_total = len(phase_jobs)
        prefix = "[HEARTBEAT]" if heartbeat else "[PROGRESS]"
        text = (f"{prefix} {phase_name}: {phase_done}/{phase_total} ({phase_done/phase_total:.1%}) "
                f"| overall {global_done}/{total} ({global_done/total:.1%}) "
                f"| running={running} | new successes={completed_this_run} | failures={failed_this_run}")
        if durations:
            mean_seconds = sum(durations) / len(durations)
            phase_remaining = max(0, phase_total - phase_done)
            estimate = phase_remaining * mean_seconds / max(1, args.workers)
            text += f" | avg/job {fmt_duration(mean_seconds)} | phase ETA ~{fmt_duration(estimate)}"
        if psutil is not None:
            try:
                available = psutil.virtual_memory().available / 1024**3
                text += f" | free RAM {available:.1f} GiB"
                if available < args.memory_warning_gib:
                    text += " [LOW MEMORY WARNING]"
            except (psutil.Error, OSError):
                pass
        print(text, flush=True)

    with summary.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        if is_new:
            writer.writeheader()
        for phase in selected_phases:
            name = phase[0]
            jobs = list(jobs_for(generated, output_dir, phase))
            pending = [job for job in jobs if args.overwrite or not complete(job)]
            missing = [job for job in pending if not input_ready(job)]
            print(f"\n[PHASE] {name}: {len(jobs)-len(pending)}/{len(jobs)} complete, "
                  f"{len(pending)} pending, {len(missing)} pending inputs unavailable", flush=True)
            progress(name, jobs)
            if missing:
                warning = f"[STOP] {name}: {len(missing)} pending graph(s) missing; first {missing[0].source}"
                print(warning, flush=True)
                logger.warning(warning)
                return 2
            if not pending:
                continue
            phase_failures = 0
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                it = iter(pending)
                futures = {}

                def submit_one():
                    try:
                        job = next(it)
                    except StopIteration:
                        return False
                    futures[pool.submit(run_job, job, args.replay, args.memory_warning_gib,
                                        args.poll_seconds)] = job
                    print(f"[START] {job.configuration}/{job.index}", flush=True)
                    return True

                for _ in range(min(args.workers, len(pending))):
                    submit_one()
                while futures:
                    finished, _ = wait(tuple(futures), timeout=args.heartbeat_seconds,
                                       return_when=FIRST_COMPLETED)
                    if not finished:
                        progress(name, jobs, running=len(futures), heartbeat=True)
                        continue
                    for future in finished:
                        job = futures.pop(future)
                        try:
                            result = future.result()
                        except Exception as exc:
                            result = Result(job, "FAILED", error=f"Unexpected worker error: {exc}")
                        writer.writerow(summary_row(result))
                        fh.flush()
                        if result.status == "SUCCESS":
                            completed_this_run += 1
                            durations.append(result.seconds)
                        else:
                            failed_this_run += 1
                            phase_failures += 1
                        print(f"[{result.status}] {job.configuration}/{job.index} "
                              f"duration={fmt_duration(result.seconds)} "
                              f"peak RAM={result.peak_process_rss_gib if result.peak_process_rss_gib is not None else 'n/a'} GiB"
                              + (f" | {result.error}" if result.error else ""), flush=True)
                        if result.memory_warning:
                            print(f"[MEMORY WARNING] {job.configuration}/{job.index}: {result.memory_warning}", flush=True)
                            logger.warning("MEMORY WARNING: %s/%s %s", job.configuration, job.index,
                                           result.memory_warning)
                        if result.status != "SUCCESS":
                            logger.error("FAILED %s/%s: %s", job.configuration, job.index, result.error)
                        else:
                            logger.info("SUCCESS %s/%s %.1fs", job.configuration, job.index, result.seconds)
                        progress(name, jobs, running=len(futures))
                        # Stop scheduling further work after first error; running jobs are allowed to finish.
                        if phase_failures == 0:
                            submit_one()
            if phase_failures:
                print(f"[STOP] {phase_failures} job(s) failed in {name}. "
                      f"Inspect {summary} and per-job *.replay_stdout.log; rerun to resume.", flush=True)
                return 1
    print(f"\n[DONE] {completed_this_run} newly completed jobs, {failed_this_run} failures, "
          f"elapsed {fmt_duration(time.monotonic()-overall_start)}")
    if durations:
        print(f"[DONE] Average successful REPLAY job: {fmt_duration(sum(durations)/len(durations))}")
    print(f"[DONE] Summary: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
