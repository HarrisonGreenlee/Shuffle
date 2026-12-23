#!/usr/bin/env python3
"""Generate nine Shuffle rule sets, 30 JSONL networks each, with safe resume.

This orchestrates shuffle_gui.py, whose shuffle.generate_shuffles backend writes
0.jsonl ... N-1.jsonl. Files are generated in an isolated staging folder,
then copied to the same index in each scenario directory. After all shuffling
is complete, the contact graph batch converter runs recursively. Existing
completed outputs are never overwritten in resume mode.

Run with the same Python environment that runs shuffle_gui.py and its plugins.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

SCENARIOS = [
    ("Unconstrained Shuffle", []),
    ("Same Year", ["--shuffle-by-year"]),
    ("Month", ["--shuffle-by-month"]),
    ("Year + Month", ["--shuffle-by-year", "--shuffle-by-month"]),
    ("Weekday + Time of Day", ["--shuffle-by-day-of-the-week", "--shuffle-by-time-of-day"]),
    ("Year + Month + Weekday + Time of Day", ["--shuffle-by-year", "--shuffle-by-month", "--shuffle-by-day-of-the-week", "--shuffle-by-time-of-day"]),
    ("DRG", ["--shuffle-by-drg"]),
    ("DRG + Weekday + Time of Day", ["--shuffle-by-drg", "--shuffle-by-day-of-the-week", "--shuffle-by-time-of-day"]),
    ("Year + Month + DRG", ["--shuffle-by-year", "--shuffle-by-month", "--shuffle-by-drg"]),
    ("Year + Month + Weekday + Time of Day + DRG", ["--shuffle-by-year", "--shuffle-by-month", "--shuffle-by-day-of-the-week", "--shuffle-by-time-of-day", "--shuffle-by-drg"]),
]

MIX_ARTIFACTS = ("mixing_index_series.csv", "mixing_index_series.png")

# Running this script with no arguments
# uses these settings. Individual settings can still be overridden via CLI.
DEFAULT_PYTHON = r"C:\Python314\python.exe" if os.name == "nt" else sys.executable
DEFAULT_INPUT = r"C:\Users\green\Desktop\Research\shuffle_git\NHSN_unit_dataset\2000_NHSN_sequences.jsonl"
DEFAULT_NUM = 50
DEFAULT_EXIT_TOKEN = "EXIT"
DEFAULT_MIX_START_DATE = "2016-01-01"
DEFAULT_MIX_START_TIME = "00:00:00"
DEFAULT_MIX_END_DATE = "2022-01-01"
DEFAULT_MIX_END_TIME = "00:00:00"
DEFAULT_MIX_STRIDE = 604800
DEFAULT_MIX_DURATION = 604800
DEFAULT_CONTACT_SCRIPT = Path(__file__).resolve().parent / "build_contact_graph" / "batch_contact_graphs.py"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_logger(root: Path) -> logging.Logger:
    log = logging.getLogger("shuffle_batch")
    log.setLevel(logging.INFO)
    log.handlers.clear()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    file_handler = logging.FileHandler(root / "batch_generation.log", encoding="utf-8")
    file_handler.setFormatter(fmt)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(fmt)
    log.addHandler(file_handler)
    log.addHandler(stream_handler)
    return log


def expected_files(folder: Path, n: int) -> list[Path]:
    return [folder / f"{i}.jsonl" for i in range(n)]


def missing_files(folder: Path, n: int) -> list[int]:
    # An empty file is not considered a completed generation.
    return [i for i, p in enumerate(expected_files(folder, n))
            if not p.is_file() or p.stat().st_size == 0]


def copy_atomic(src: Path, dest: Path) -> None:
    # Preserve outputs on failure; stage each copy in its destination folder.
    tmp = dest.with_name(f".{dest.name}.partial")
    try:
        with src.open("rb") as r, tmp.open("wb") as w:
            shutil.copyfileobj(r, w, length=1024 * 1024)
            w.flush()
            os.fsync(w.fileno())
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def validate_jsonl(path: Path) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"Missing or empty generated file: {path}")
    # Verify the generator output is valid JSONL.
    count = 0
    with path.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError as ex:
                raise RuntimeError(f"Invalid JSON in {path.name}:{line_no}: {ex}") from ex
            if not isinstance(value, dict) or "events" not in value:
                raise RuntimeError(f"Unexpected JSONL structure in {path.name}:{line_no}")
            count += 1
    if not count:
        raise RuntimeError(f"No JSON objects in {path}")


def make_command(args: argparse.Namespace, stage: Path, flags: list[str]) -> list[str]:
    cmd = [str(args.python), str(args.gui), "--ignore-gooey",
           "--input", str(args.input), "--output-dir", str(stage),
           "--num", str(args.num), "--exit-token", args.exit_token,
           "--seed", str(args.seed)]
    if args.workers is not None:
        cmd += ["--workers", str(args.workers)]
    if args.exit_gap_seconds is not None:
        cmd += ["--exit-gap-seconds", str(args.exit_gap_seconds)]
    if not args.no_mixing:
        cmd += ["--calc-mixing",
                "--mix-start-date", args.mix_start_date,
                "--mix-start-time", args.mix_start_time,
                "--mix-end-date", args.mix_end_date,
                "--mix-end-time", args.mix_end_time,
                "--mix-stride", str(args.mix_stride),
                "--mix-duration", str(args.mix_duration)]
    cmd += flags
    return cmd


def execute(cmd: list[str], log: logging.Logger, scenario: str) -> int:
    log.info("RUN %s: %s", scenario, subprocess.list2cmdline(cmd))
    # Streaming stderr/stdout to the same log helps diagnose a failing scenario.
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding="utf-8", errors="replace", bufsize=1) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            log.info("[%s] %s", scenario, line.rstrip("\r\n"))
        return proc.wait()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", type=Path, default=Path(DEFAULT_INPUT), help="Original hospital .jsonl input")
    parser.add_argument("--output-root", type=Path, help="Default: INPUT_PARENT/generated")
    parser.add_argument("--gui", type=Path, default=Path(__file__).resolve().parent / "shuffle_gui.py")
    parser.add_argument("--python", type=Path, default=Path(DEFAULT_PYTHON), help="Python executable running Shuffle/Gooey")
    parser.add_argument("--num", type=int, default=DEFAULT_NUM)
    parser.add_argument("--seed", type=int, default=20261110, help="Reproducible generation seed shared across rules")
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--exit-token", default=DEFAULT_EXIT_TOKEN)
    parser.add_argument("--exit-gap-seconds", type=float, default=None)
    parser.add_argument("--no-mixing", action="store_true", help="Skip mixing index calculation")
    parser.add_argument("--mix-start-date", default=DEFAULT_MIX_START_DATE)
    parser.add_argument("--mix-start-time", default=DEFAULT_MIX_START_TIME)
    parser.add_argument("--mix-end-date", default=DEFAULT_MIX_END_DATE)
    parser.add_argument("--mix-end-time", default=DEFAULT_MIX_END_TIME)
    parser.add_argument("--mix-stride", type=int, default=DEFAULT_MIX_STRIDE)
    parser.add_argument("--mix-duration", type=int, default=DEFAULT_MIX_DURATION)
    parser.add_argument("--mode", choices=["ask", "resume", "reset"], default="ask",
                        help="ask: prompt if existing folders; resume: fill missing; reset: delete generated folders")
    parser.add_argument("--yes", action="store_true", help="Required to run noninteractively with --mode reset")
    parser.add_argument("--dry-run", action="store_true", help="Show commands and missing indices without executing")
    parser.add_argument("--skip-contact-graphs", action="store_true", help="Do not convert generated JSONL to contact graph TXT")
    parser.add_argument("--contact-script", type=Path, default=DEFAULT_CONTACT_SCRIPT,
                        help="Path to build_contact_graphs/batch_contact_graphs.py")
    parser.add_argument("--contact-converter", type=Path, default=None,
                        help="Optional path to to_contact_graph_gui.py; default is beside contact script")
    a = parser.parse_args()
    if a.num <= 0:
        parser.error("--num must be positive")
    if a.workers is not None and a.workers < 1:
        parser.error("--workers must be >=1")
    a.input = a.input.expanduser().resolve()
    a.gui = a.gui.expanduser().resolve()
    a.python = a.python.expanduser().resolve()
    a.output_root = (a.output_root or a.input.parent / "generated").expanduser().resolve()
    a.contact_script = a.contact_script.expanduser().resolve()
    if a.contact_converter is not None:
        a.contact_converter = a.contact_converter.expanduser().resolve()
    if not a.input.is_file():
        parser.error(f"Input file not found: {a.input}")
    if not a.gui.is_file():
        parser.error(f"shuffle_gui.py not found: {a.gui}")
    if not a.skip_contact_graphs and not a.dry_run and not a.contact_script.is_file():
        parser.error(f"Contact graph batch script not found: {a.contact_script}")
    return a


def main() -> int:
    args = parse_args()
    root = args.output_root
    root.mkdir(parents=True, exist_ok=True)
    log = get_logger(root)
    log.info("Source: %s | Output root: %s", args.input, root)
    log.info("%d configurations x %d networks = %d output files", len(SCENARIOS), args.num, len(SCENARIOS) * args.num)

    # Warn before creating any missing scenario folders.
    existed = [name for name, _ in SCENARIOS if (root / name).exists()]
    if existed:
        log.warning("Existing configuration directories (%d): %s", len(existed), "; ".join(existed))
    else:
        log.info("No existing configuration directories detected")

    mode = args.mode
    if existed and mode == "ask":
        if not sys.stdin.isatty():
            log.error("Existing directories found but no interactive terminal. Specify --mode resume or --mode reset --yes")
            return 2
        response = input("Existing directories found. [R]esume missing, [D]elete all nine generated folders and rerun, [C]ancel? ").strip().lower()
        mode = {"r": "resume", "d": "reset", "c": "cancel"}.get(response, "cancel")
        if mode == "cancel":
            log.warning("Cancelled; existing data untouched")
            return 0
    elif mode == "ask":
        mode = "resume"

    if mode == "reset":
        if not args.yes:
            if not sys.stdin.isatty():
                log.error("Reset requires --yes when not in an interactive terminal")
                return 2
            response = input("DELETE all contents of the nine scenario folders under " + str(root) + "? Type DELETE: ")
            if response != "DELETE":
                log.warning("Reset cancelled; existing files untouched")
                return 0
        for name, _ in SCENARIOS:
            folder = root / name
            if folder.exists():
                if not folder.is_dir() or folder.is_symlink():
                    log.error("Refusing to reset non-directory or symlink: %s", folder)
                    return 2
                if not args.dry_run:
                    shutil.rmtree(folder)
                log.warning("RESET %s", folder)

    # Create all folders up front, before generation begins.
    for name, _ in SCENARIOS:
        folder = root / name
        if not args.dry_run:
            folder.mkdir(parents=True, exist_ok=True)
        log.info("FOLDER %s", folder)

    result = []
    failures = 0
    for name, flags in SCENARIOS:
        folder = root / name
        need = list(range(args.num)) if args.dry_run and not folder.exists() else missing_files(folder, args.num)
        if not need:
            log.info("SKIP %s: all %d files exist and are nonempty", name, args.num)
            result.append({"scenario": name, "status": "skipped", "generated": 0, "missing": []})
            continue
        log.info("PENDING %s: %d missing/empty outputs: %s", name, len(need), need)
        if args.dry_run:
            cmd = make_command(args, root / ".staging_example", flags)
            log.info("DRY RUN %s: %s", name, subprocess.list2cmdline(cmd))
            result.append({"scenario": name, "status": "dry-run", "generated": 0, "missing": need})
            continue
        started = time.monotonic()
        copied = 0
        try:
            # NOTE: Generating the full indexed set into staging is necessary
            # because shuffle_gui has no per-index generation flag.
            with tempfile.TemporaryDirectory(prefix=".shuffle_stage_", dir=root) as td:
                stage = Path(td)
                cmd = make_command(args, stage, flags)
                code = execute(cmd, log, name)
                if code:
                    raise RuntimeError(f"shuffle_gui.py exited with status {code}")
                for target_idx in need:
                    source = stage / f"{target_idx}.jsonl"
                    validate_jsonl(source)
                    dest = folder / f"{target_idx}.jsonl"
                    # Resume never overwrites nonempty existing outputs.
                    if dest.is_file() and dest.stat().st_size > 0:
                        log.warning("RACE SKIP %s", dest)
                        continue
                    copy_atomic(source, dest)
                    copied += 1
                    log.info("CREATED %s", dest)
                # These scenario-level artifacts are regenerated for the same
                # source and flags; copy only after successful generation.
                for artifact in MIX_ARTIFACTS:
                    src = stage / artifact
                    if src.is_file():
                        copy_atomic(src, folder / artifact)
                manifest = {
                    "scenario": name, "rules": flags, "updated_utc": utc_now(),
                    "input": str(args.input), "seed": args.seed, "requested_networks": args.num,
                    "command": cmd, "generated_in_this_batch": copied,
                    "available_indices": [i for i in range(args.num)
                                          if (folder / f"{i}.jsonl").is_file()],
                    "generator_manifest": json.loads((stage / "shuffle_manifest.json").read_text(encoding="utf-8"))
                                          if (stage / "shuffle_manifest.json").is_file() else None,
                }
                (folder / "batch_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            if missing_files(folder, args.num):
                raise RuntimeError(f"Output set incomplete, remaining: {missing_files(folder, args.num)}")
            log.info("SUCCESS %s: copied %d missing outputs; elapsed %.1f s", name, copied, time.monotonic()-started)
            result.append({"scenario": name, "status": "success", "generated": copied, "missing": []})
        except Exception as exc:
            failures += 1
            log.exception("FAILURE %s: %s", name, exc)
            result.append({"scenario": name, "status": "failed", "generated": copied,
                           "missing": missing_files(folder, args.num), "error": str(exc)})

    # Run the existing JSONL-to-contact-graph batch converter only after ALL
    # shuffle configurations have finished successfully. Its own script scans
    # recursively and skips .txt outputs that already exist, so this also works
    # when the shuffle step was resumed or all networks were already present.
    contact_graphs = {"status": "skipped", "log": str(root / "contact_graph_batch.log")}
    if args.skip_contact_graphs:
        log.info("CONTACT GRAPHS: disabled by --skip-contact-graphs")
    elif args.dry_run:
        log.info("CONTACT GRAPHS: not run during --dry-run")
    elif failures:
        contact_graphs["reason"] = f"{failures} shuffle configuration(s) failed"
        log.warning("CONTACT GRAPHS: skipped because %d shuffle configurations failed", failures)
    else:
        contact_command = [str(args.python), str(args.contact_script), str(root),
                           "--log", str(root / "contact_graph_batch.log"),
                           "--exit-token", args.exit_token]
        if args.contact_converter is not None:
            contact_command += ["--converter", str(args.contact_converter)]
        if args.exit_gap_seconds is not None:
            contact_command += ["--exit-gap-seconds", str(args.exit_gap_seconds)]
        started = time.monotonic()
        try:
            log.info("CONTACT GRAPHS: starting recursive JSONL conversion")
            code = execute(contact_command, log, "contact_graphs")
            contact_graphs.update({"status": "success" if code == 0 else "failed",
                                   "return_code": code, "command": contact_command,
                                   "duration_seconds": round(time.monotonic() - started, 2)})
            if code:
                failures += 1
                log.error("CONTACT GRAPHS: FAILED (exit %s); see %s", code, contact_graphs["log"])
            else:
                log.info("CONTACT GRAPHS: SUCCESS; see %s", contact_graphs["log"])
        except Exception as exc:
            failures += 1
            contact_graphs.update({"status": "failed", "error": str(exc), "command": contact_command})
            log.exception("CONTACT GRAPHS: FAILED to launch: %s", exc)

    (root / "batch_summary.json").write_text(json.dumps({
        "completed_utc": utc_now(), "mode": mode, "num_per_scenario": args.num,
        "results": result, "failures": failures, "contact_graphs": contact_graphs,
    }, indent=2), encoding="utf-8")
    log.info("FINAL: %d shuffled scenarios succeeded, %d failed, %d skipped; contact graphs: %s",
             sum(x['status'] == 'success' for x in result),
             sum(x['status'] == 'failed' for x in result),
             sum(x['status'] == 'skipped' for x in result), contact_graphs['status'])
    log.info("Log: %s", root / "batch_generation.log")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
