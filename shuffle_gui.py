"""One GUI for SHUFFLE generation and optional post-generation capacity.

Configure source data, shuffle rules, and trajectory-splitting in the Shuffle tab.
The Permutation Capacity tab has only a post-generation checkbox and a sampling
interval in seconds. The GUI invokes the standalone calculator by subprocess;
no scientific capacity logic is implemented here.

Capacity belongs to the original input and the chosen rule combination, not to
individual stochastic shuffled files; all generated realizations share the same
permutation-space capacity for the same source and rules.
"""

from __future__ import annotations

import os
import re
import sys
import json
import time
import hashlib
import platform
import threading
import subprocess
from argparse import SUPPRESS
from datetime import datetime, timezone
from pathlib import Path

from gooey import Gooey, GooeyParser

# ---------------------------
# Fix blurry text on high-DPI displays (Windows only)
# ---------------------------
if sys.platform == "win32":
    try:
        from ctypes import windll

        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

# ---------------------------
# Import shuffle.py
# ---------------------------
try:
    import shuffle as shuff
except Exception as e:
    print("[ERROR] Could not import shuffle.py as module 'shuffle'.")
    print("        Put shuffle.py in the same folder as this GUI or add it to PYTHONPATH.")
    print(f"        Import error: {e}")
    raise

# Auto-load user plugins if present next to this GUI script/exe
base_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))  # supports PyInstaller
plugin_file = base_dir / "user_plugins.py"
if plugin_file.exists():
    shuff.ensure_plugins_loaded([str(plugin_file)])

_slug_re = re.compile(r"[^a-z0-9]+")


def slug(s: str) -> str:
    return _slug_re.sub("_", s.lower()).strip("_")


# ---------------------------
# Manifest helpers
# ---------------------------
SCHEMA_VERSION = 5


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sha256_file(path: str, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_text(path: Path, text: str):
    """
    Atomically write text to 'path' by writing a temp file then replacing.
    Works on Windows + POSIX. Overwrites if file exists.
    """
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(str(tmp), str(path))


# ---------------------------
# Date parsing helpers
# ---------------------------
def _parse_optional_int(field_name: str, raw: str) -> int | None:
    """
    Returns None if blank, else parses int or raises ValueError.
    """
    raw = (raw or "").strip()
    if raw == "":
        return None
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{field_name} must be an integer (got: {raw!r}).")


def _parse_optional_epoch_utc(date_str: str, time_str: str, *, label: str) -> int | None:
    """
    Returns None if BOTH date+time are blank.
    If either is provided, requires both, accepts HH:MM or HH:MM:SS, and returns epoch seconds (UTC).
    """
    date_str = (date_str or "").strip()
    time_str = (time_str or "").strip()

    if date_str == "" and time_str == "":
        return None
    if date_str == "" or time_str == "":
        raise ValueError(f"Both {label} date and {label} time must be provided.")

    # accept HH:MM or HH:MM:SS (TimeChooser often yields HH:MM)
    try:
        datetime.strptime(time_str, "%H:%M:%S")
    except ValueError:
        try:
            datetime.strptime(time_str, "%H:%M")
            time_str = f"{time_str}:00"
        except ValueError:
            raise ValueError(f"{label} time must be HH:MM or HH:MM:SS (got: {time_str!r}).")

    dt = datetime.fromisoformat(f"{date_str}T{time_str}").replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def build_command_string(args, selected_hash_names: list[str]) -> str:
    """
    Reconstruct a readable CLI-like command for provenance.
    This is best-effort; Gooey itself invokes the script with args as usual.
    """
    parts: list[str] = [sys.executable, Path(__file__).name]
    parts += ["--input", str(args.input)]
    parts += ["--output-dir", str(args.output_dir)]
    parts += ["--num", str(args.num)]
    if args.seed is not None:
        parts += ["--seed", str(args.seed)]
    if args.workers is not None:
        parts += ["--workers", str(args.workers)]
    for name in selected_hash_names:
        parts += [f"--{slug(name).replace('_', '-')}"]

    if getattr(args, "exit_token", None):
        parts += ["--exit-token", str(args.exit_token)]
    if getattr(args, "exit_gap_seconds", None) is not None:
        parts += ["--exit-gap-seconds", str(args.exit_gap_seconds)]


    if getattr(args, "calc_capacity", False):
        parts += ["--calc-capacity", "--capacity-interval-seconds",
                  str(args.capacity_interval_seconds)]

    return " ".join(parts)



def collect_generated_files(out_dir: Path, num_expected: int) -> list[dict]:
    """
    Collect metadata for generated JSONL files.

    The generator writes 0.jsonl through (num_expected - 1).jsonl.
    Records missing, empty, or unreadable files.
    """
    files: list[dict] = []

    for i in range(int(num_expected)):
        p = (out_dir / f"{i}.jsonl").resolve()

        entry = {
            "index": i,
            "path": str(p),
            "name": p.name,
            "size_bytes": None,
            "sha256": None,
            "status": None,
            "error": None,
        }

        try:
            if not p.is_file():
                entry["status"] = "missing"
            else:
                entry["size_bytes"] = p.stat().st_size

                if entry["size_bytes"] == 0:
                    entry["status"] = "empty"
                else:
                    entry["sha256"] = sha256_file(str(p))
                    entry["status"] = "complete"

        except Exception as e:
            entry["status"] = "failed"
            entry["error"] = str(e)

        files.append(entry)

    return files


def _open_file_nonblocking(path: Path):
    """
    Best-effort open of a file using platform default app, without blocking.
    """
    try:
        p = str(path)
        if sys.platform.startswith("win"):
            os.startfile(p)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(["xdg-open", p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        print(f"[PLOT][WARN] Could not open plot automatically: {e}")


def open_file_async(path: Path):
    """
    Fire-and-forget opener to avoid blocking generation.
    """
    threading.Thread(target=_open_file_nonblocking, args=(path,), daemon=True).start()


def build_capacity_command(*, source_path: Path, output_dir: Path,
                           selected_rules: list[str], interval_seconds: int,
                           exit_token: str, exit_gap_seconds: float | None,
                           calculator_path: Path | None = None) -> list[str]:
    """Capacity CLI for exactly the Shuffle-tab rules and original source dataset.

    --auto-range derives the inclusive original-data coverage and chooses an
    exclusive end boundary. The full original input defines every donor pool.
    """
    calculator = calculator_path or Path(__file__).resolve().with_name(
        "calculate_shuffle_permutation_capacity.py")
    if not calculator.is_file():
        raise FileNotFoundError(f"Capacity calculator missing: {calculator}")
    if source_path.suffix.lower() != ".jsonl":
        raise ValueError("Permutation capacity needs the original .jsonl trajectory file")
    if type(interval_seconds) is not int or interval_seconds <= 0:
        raise ValueError("Capacity sampling interval must be a positive whole number of seconds")
    argv = [
        sys.executable, str(calculator),
        "--input", str(source_path), "--output-dir", str(output_dir),
        "--mode", "selected", "--auto-range", "--resolution", "custom",
        "--interval-seconds", str(interval_seconds), "--exit-token", exit_token,
        "--event-order", "chronological", "--open-stays", "error", "--plot",
    ]
    if exit_gap_seconds is not None:
        argv.extend(["--exit-gap-seconds", str(exit_gap_seconds)])
    for name in selected_rules:
        argv.extend(["--rule", name])
    return argv


def run_capacity_command(argv: list[str]) -> None:
    """Run the calculator in its own Python process and preserve failures."""
    import shlex
    print("[CAPACITY][COMMAND]", subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv), flush=True)
    completed = subprocess.run(argv, check=False)
    if completed.returncode:
        raise RuntimeError(f"Capacity calculator failed (exit code {completed.returncode})")


@Gooey(
    program_name="Shuffle",
    default_size=(1100, 1500),
    advanced=True,
    tabbed_groups=True,  # makes each argparse argument group a tab
    show_success_modal=False,
    show_stop_warning=True,
    clear_before_run=True,
    terminal_font_color="black",
    terminal_background_color="white",
    requires_shell=False,
)
def main():
    parser = GooeyParser(description="Generate synthetic patient sequence files using shuffle constraints.")

    # ===========================
    # TAB 1: Shuffle
    # ===========================
    shuffle_tab = parser.add_argument_group(
        "Shuffle",
        "Generate synthetic patient sequence files.\n\n"
        "Plugins placed in 'user_plugins.py' will be loaded at startup.\n"
        "Close and reopen the app after editing 'user_plugins.py' to refresh available shuffle methods.",
        gooey_options={"columns": 2, "show_border": True},
    )

    shuffle_tab.add_argument(
        "--input",
        widget="FileChooser",
        help="Original patient trajectory file (.jsonl; required for capacity).",
        gooey_options={"full_width": True},
        required=True,
    )
    shuffle_tab.add_argument(
        "--output-dir",
        widget="DirChooser",
        help="Directory to write generated synthetic patient sequence files.",
        gooey_options={"full_width": True},
        required=True,
    )

    shuffle_tab.add_argument("--num", type=int, default=10, help="Number of synthetic files to generate.", gooey_options={"full_width": True})

    shuffle_tab.add_argument(
        "--exit-token",
        type=str,
        default="EXIT",
        help="Room token that marks an exit event.",
        gooey_options={},
    )

    shuffle_tab.add_argument(
        "--exit-gap-seconds",
        default="",
        help="Split sequences when time between exit token and next token exceeds duration.",
        gooey_options={},
    )


    # dynamic constraint checkboxes from shuffle.py
    hash_dest_by_name: dict[str, str] = {}
    for name in shuff.list_hash_names():
        dest = f"hash_{slug(name)}"
        hash_dest_by_name[name] = dest
        shuffle_tab.add_argument(
            f"--{slug(name).replace('_', '-')}",
            action="store_true",
            dest=dest,
            help=name,
        )

    # Optional: force the tab to render cleanly even if descriptions are long
    shuffle_tab.add_argument(
        "--_shuffle_anchor",
        default="",
        help=SUPPRESS,
        gooey_options={"visible": False},
    )

    # ===========================
    # TAB 2: Permutation Capacity
    # ===========================
    capacity_tab = parser.add_argument_group(
        "Permutation Capacity",
        "Optional: after the files are generated, calculate capacity for the same "
        "original input, selected shuffle rules, and trajectory-splitting settings.\n"
        "Capacity is a property of the rule-defined assignment space, not a separate "
        "measurement of each shuffled realization. The analysis covers the full "
        "original-data timeline automatically.",
        gooey_options={"columns": 2, "show_border": True},
    )
    capacity_tab.add_argument(
        "--calc-capacity", widget="BlockCheckbox", action="store_true",
        gooey_options={"full_width": True,
                       "checkbox_label": "Calculate permutation capacity after generation"},
        help="Uses the source file and rules from the Shuffle tab; runs after generation succeeds.",
    )
    capacity_tab.add_argument(
        "--capacity-interval-seconds", type=int, default=86400,
        help="Sampling interval in seconds for the capacity time series (default 86400 = 1 day). "
             "Global capacity is independent of this interval.",
    )

    # ===========================
    # TAB 3: Advanced Config
    # ===========================
    advanced_tab = parser.add_argument_group("Advanced Config", gooey_options={"columns": 2, "show_border": True})
    advanced_tab.add_argument("--seed", type=int, default=None, help="Random seed (optional).")
    advanced_tab.add_argument("--workers", type=int, default=None, help="Worker processes (default: CPU count).")

    args = parser.parse_args()

    selected_hash_names = [n for n, d in hash_dest_by_name.items() if getattr(args, d)]

    # ---------------------------
    # Parse split setting shared by shuffle generator and capacity calculation.
    raw_gap = (getattr(args, "exit_gap_seconds", "") or "").strip()
    try:
        args.exit_gap_seconds = float(raw_gap) if raw_gap else None
    except ValueError:
        print(f"[ERROR] exit-gap-seconds must be a number (got {raw_gap!r}).")
        return
    if args.exit_gap_seconds is not None and args.exit_gap_seconds <= 0:
        print("[ERROR] exit-gap-seconds must be > 0, or blank to disable splitting.")
        return

    if args.calc_capacity:
        if type(args.capacity_interval_seconds) is not int or args.capacity_interval_seconds <= 0:
            print("[CAPACITY][ERROR] Sampling interval must be a positive integer (seconds).")
            return
        if Path(args.input).suffix.lower() != ".jsonl":
            print("[CAPACITY][ERROR] Capacity requires an original .jsonl input file.")
            return

    print("\n[SHUFFLE] Preparing run...")
    print(f"[SHUFFLE] baseline={args.input}")
    print(f"[SHUFFLE] out_dir={args.output_dir}")
    print(f"[SHUFFLE] num={args.num} seed={args.seed} workers={args.workers}")
    print(f"[SHUFFLE] hashes={selected_hash_names if selected_hash_names else '(none -> Full Shuffle)'}")

    if args.calc_capacity:
        print("[CAPACITY] Will run after generation with the Shuffle-tab configuration.")
        print(f"[CAPACITY] rules={selected_hash_names or '(unconstrained)'}; "
              f"stride={args.capacity_interval_seconds} seconds; full input time range")

    # ---------------------------
    # Manifest (single batch file, overwritten each run)
    # ---------------------------
    out_dir = Path(args.output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "shuffle_manifest.json"

    started_utc = utc_now_iso()
    t0 = time.time()

    source_path = Path(args.input).resolve()
    source_hash = None
    try:
        source_hash = sha256_file(str(source_path))
    except Exception as e:
        print(f"[MANIFEST][WARN] Could not hash source file: {e}")

    shuffle_mod_path = Path(getattr(shuff, "__file__", "")).resolve() if getattr(shuff, "__file__", None) else None
    shuffle_mod_hash = None
    if shuffle_mod_path:
        try:
            shuffle_mod_hash = sha256_file(str(shuffle_mod_path))
        except Exception as e:
            print(f"[MANIFEST][WARN] Could not hash shuffle module: {e}")

    cmd_str = build_command_string(args, selected_hash_names)
    print(cmd_str)

    capacity_summary: dict | None = None
    capacity_series_path: Path | None = None
    capacity_summary_path: Path | None = None
    capacity_plot_path: Path | None = None

    manifest: dict = {
        "schema_version": SCHEMA_VERSION,
        "created_utc": started_utc,
        "completed_utc": None,
        "duration_seconds": None,
        "status": "started",
        "error": None,
        "source": {
            "path": str(source_path),
            "name": source_path.name,
            "sha256": source_hash,
        },
        "output_dir": str(out_dir),
        "shuffle": {
            "selected_hash_names": list(selected_hash_names),
            "is_full_shuffle": (len(selected_hash_names) == 0),
            "seed": args.seed,
            "workers": args.workers,
            "num_shuffles": int(args.num),
            "exit_token": getattr(args, "exit_token", "EXIT"),
            "exit_gap_seconds": getattr(args, "exit_gap_seconds", None),
            "command": cmd_str,
            "shuffle_module_file": str(shuffle_mod_path) if shuffle_mod_path else None,
            "shuffle_module_sha256": shuffle_mod_hash,
            "python_version": sys.version.replace("\n", " "),
            "platform": platform.platform(),
            "gui_script": str(Path(__file__).resolve()),
            "user_plugins_file": str(plugin_file.resolve()) if plugin_file.exists() else None,
        },
        "permutation_capacity": {
            "enabled": bool(args.calc_capacity),
            "status": "pending" if args.calc_capacity else "disabled",
            "metric": "normalized_log_falling_factorial_capacity",
            "donor_pool_scope": "entire_original_input",
            "active_cohort": "original_hospital_presence",
            "time_range": "auto_full_original_input",
            "resolution": "custom",
            "interval_seconds": int(args.capacity_interval_seconds),
            "selected_hash_names": list(selected_hash_names),
            "scenario": " + ".join(selected_hash_names) if selected_hash_names else "Unconstrained Shuffle",
            "scenarios": None,
            "summary": None,
            "artifacts": {"series_csv": None, "summary_csv": None, "plot_png": None},
        },
        "files": [],
    }

    # Write "started" manifest immediately (overwrite any prior manifest in this directory)
    try:
        atomic_write_text(manifest_path, json.dumps(manifest, indent=2, sort_keys=True))
        print(f"[MANIFEST] Wrote: {manifest_path}")
    except Exception as e:
        print(f"[MANIFEST][WARN] Could not write started manifest: {e}")

    # ---------------------------
    # Generate files FIRST; capacity is a follow-up assessment of this run's
    # original input and selected shuffle constraints.
    # ---------------------------
    try:
        shuff.generate_shuffles(
            input_path=args.input,
            output_dir=args.output_dir,
            num_shuffles=args.num,
            selected_hash_names=selected_hash_names,
            seed=args.seed,
            workers=args.workers,
            exit_gap_seconds=args.exit_gap_seconds,
            exit_token=args.exit_token,
        )
        manifest["files"] = collect_generated_files(out_dir, int(args.num))
        bad_files = [item for item in manifest["files"] if item["status"] != "complete"]
        if bad_files:
            raise RuntimeError(f"Generation did not produce all expected files: {bad_files}")
        manifest["status"] = "generated"
    except Exception as e:
        manifest["status"] = "failed"
        manifest["error"] = f"Shuffle generation failed: {e}"
        manifest["files"] = collect_generated_files(out_dir, int(args.num))
        raise
    finally:
        manifest["completed_utc"] = utc_now_iso()
        manifest["duration_seconds"] = round(time.time() - t0, 3)
        atomic_write_text(manifest_path, json.dumps(manifest, indent=2, sort_keys=True))

    # ---------------------------
    # Optional capacity subprocess, after successful generation.
    # The output subdirectory keeps capacity artifacts distinct from JSONLs.
    # ---------------------------
    if args.calc_capacity:
        try:
            cap_dir = out_dir / "permutation_capacity"
            cap_dir.mkdir(parents=True, exist_ok=True)
            argv = build_capacity_command(
                source_path=source_path, output_dir=cap_dir,
                selected_rules=selected_hash_names,
                interval_seconds=args.capacity_interval_seconds,
                exit_token=args.exit_token,
                exit_gap_seconds=args.exit_gap_seconds,
            )
            manifest["permutation_capacity"]["calculator_command"] = argv
            manifest["permutation_capacity"]["calculator_sha256"] = sha256_file(argv[1])
            manifest["permutation_capacity"]["status"] = "running"
            atomic_write_text(manifest_path, json.dumps(manifest, indent=2, sort_keys=True))
            run_capacity_command(argv)
            capacity_series_path = cap_dir / "shuffle_permutation_capacity_series.csv"
            capacity_summary_path = cap_dir / "shuffle_permutation_capacity_summary.csv"
            capacity_plot_path = cap_dir / "shuffle_permutation_capacity.png"
            import csv
            with capacity_summary_path.open(newline="", encoding="utf-8") as f:
                capacity_summary = list(csv.DictReader(f))
            if len(capacity_summary) != 1:
                raise RuntimeError("Expected exactly one capacity scenario matching Shuffle rules")
            for key, path in (("series_csv", capacity_series_path),
                              ("summary_csv", capacity_summary_path),
                              ("plot_png", capacity_plot_path)):
                manifest["permutation_capacity"]["artifacts"][key] = {
                    "path": str(path.resolve()), "name": path.name,
                    "sha256": sha256_file(str(path)),
                }
            manifest["permutation_capacity"]["summary"] = capacity_summary
            manifest["permutation_capacity"]["scenarios"] = [row["scenario"] for row in capacity_summary]
            manifest["permutation_capacity"]["status"] = "complete"
            print(f"[CAPACITY] Global permutation capacity: {float(capacity_summary[0]['global_capacity']):.6f}")
            print(f"[CAPACITY] Series: {capacity_series_path}")
            print(f"[CAPACITY] Summary: {capacity_summary_path}")
            print(f"[CAPACITY] Plot: {capacity_plot_path}")
            open_file_async(capacity_plot_path)
        except Exception as e:
            manifest["permutation_capacity"]["status"] = "failed"
            manifest["permutation_capacity"]["error"] = str(e)
            manifest["status"] = "generated_capacity_failed"
            manifest["error"] = f"Networks were generated, but capacity calculation failed: {e}"
            print(f"[CAPACITY][ERROR] {manifest['error']}")
            raise
        finally:
            manifest["completed_utc"] = utc_now_iso()
            manifest["duration_seconds"] = round(time.time() - t0, 3)
            if manifest["status"] == "generated":
                manifest["status"] = "complete"
            atomic_write_text(manifest_path, json.dumps(manifest, indent=2, sort_keys=True))
    else:
        manifest["status"] = "complete"
        atomic_write_text(manifest_path, json.dumps(manifest, indent=2, sort_keys=True))

    if args.calc_capacity and capacity_summary is not None:
        print("\n[CAPACITY][SUMMARY]")
        print(json.dumps(capacity_summary, indent=2, sort_keys=True))

    print("[SHUFFLE] Done.")


if __name__ == "__main__":
    main()
