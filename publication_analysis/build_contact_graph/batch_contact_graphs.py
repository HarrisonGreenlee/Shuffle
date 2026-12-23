#!/usr/bin/env python3
"""Recursively convert .jsonl files to adjacent .txt contact graphs.

Usage (Windows):
    py batch_contact_graphs.py "C:\\path\\to\\sequences"
    py batch_contact_graphs.py "D:\\sequences" --converter "C:\\tools\\to_contact_graph_gui.py"

All operational details are written to a log file, not the console.
"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Recursively convert .jsonl files to neighboring .txt files."
    )
    parser.add_argument("directory", type=Path, help="Root directory to scan recursively")
    parser.add_argument(
        "--converter", type=Path,
        default=Path(__file__).resolve().parent / "to_contact_graph_gui.py",
        help="Path to the CLI converter (default: next to this script)",
    )
    parser.add_argument(
        "--log", type=Path, default=None,
        help="Log path (default: contact_graph_batch.log in the root directory)",
    )
    parser.add_argument("--exit-token", default=None, help="Forward an EXIT token to the converter")
    parser.add_argument(
        "--exit-gap-seconds", type=float, default=None,
        help="Forward an EXIT gap in seconds to the converter",
    )
    return parser.parse_args()


def setup_logger(log_path: Path) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("contact_graph_batch")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.FileHandler(log_path, encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    ))
    logger.addHandler(handler)
    return logger


def jsonl_files(root: Path, logger: logging.Logger):
    def walk_error(error: OSError) -> None:
        logger.warning("Cannot access directory: %s", error)

    for folder, _dirs, files in os.walk(root, onerror=walk_error):
        for filename in sorted(files):
            if filename.lower().endswith(".jsonl"):
                yield Path(folder) / filename


def main() -> int:
    args = parse_args()
    root = args.directory.expanduser().resolve()
    converter = args.converter.expanduser().resolve()
    log_path = (args.log.expanduser().resolve() if args.log is not None
                else root / "contact_graph_batch.log")

    try:
        logger = setup_logger(log_path)
    except OSError as exc:
        # Logging itself is unavailable; this is the only console error.
        print(f"Cannot create log file {log_path}: {exc}", file=sys.stderr)
        return 2

    logger.info("Starting scan: root=%s converter=%s", root, converter)
    if not root.is_dir():
        logger.error("Directory does not exist or is not accessible: %s", root)
        return 2
    if not converter.is_file():
        logger.error("Converter does not exist: %s", converter)
        return 2
    if args.exit_gap_seconds is not None and (
        not 0 <= args.exit_gap_seconds < float("inf")
    ):
        logger.error("--exit-gap-seconds must be a finite, nonnegative number")
        return 2
    if args.exit_token == "":
        logger.error("--exit-token cannot be empty")
        return 2

    found = succeeded = failed = skipped = 0
    for source in jsonl_files(root, logger):
        found += 1
        destination = source.with_suffix(".txt")
        if destination.exists():
            skipped += 1
            logger.warning("SKIPPED (output already exists): %s", destination)
            continue

        # Write to a temporary neighbor first: failure cannot leave a partial
        # final .txt that would cause subsequent runs to skip this JSONL file.
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix=f".{source.stem}_", suffix=".txt",
                dir=source.parent, delete=False,
            ) as temporary:
                temp_path = Path(temporary.name)

            command = [sys.executable, str(converter), str(source), str(temp_path)]
            if args.exit_token is not None:
                command += ["--exit-token", args.exit_token]
            if args.exit_gap_seconds is not None:
                command += ["--exit-gap-seconds", str(args.exit_gap_seconds)]

            result = subprocess.run(
                command, cwd=converter.parent, capture_output=True,
                text=True, errors="replace", check=False,
            )
            if result.returncode != 0:
                failed += 1
                logger.error(
                    "FAILED: %s (exit=%d) stderr=%s stdout=%s",
                    source, result.returncode,
                    result.stderr.strip() or "(empty)",
                    result.stdout.strip() or "(empty)",
                )
                continue
            if not temp_path.is_file() or temp_path.stat().st_size == 0:
                failed += 1
                logger.error("FAILED: %s (converter returned success but output is empty or absent)", source)
                continue
            if destination.exists():
                skipped += 1
                logger.warning("SKIPPED (output appeared during conversion): %s", destination)
                continue

            # Exclusive creation avoids overwriting an output created by another
            # process between the existence check and the final write.
            try:
                os.link(temp_path, destination)
            except FileExistsError:
                skipped += 1
                logger.warning("SKIPPED (output appeared during conversion): %s", destination)
                continue
            succeeded += 1
            logger.info("SUCCESS: %s -> %s", source, destination)
            if result.stderr.strip():
                logger.warning("Converter warning for %s: %s", source, result.stderr.strip())
        except Exception:
            failed += 1
            logger.exception("FAILED: %s", source)
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning("Could not remove temporary file %s: %s", temp_path, exc)

    if found == 0:
        logger.warning("No .jsonl files found under %s", root)
    logger.info(
        "FINISHED: found=%d succeeded=%d skipped=%d failed=%d",
        found, succeeded, skipped, failed,
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
