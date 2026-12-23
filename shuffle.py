"""
shuffle.py

Generate synthetic patient sequence files from JSON Lines input by shuffling arrival timestamps
while preserving within-sequence timing and row metadata, with optional hash-based constraints
(built-in or plugin-defined).

Also provides utilities for:
- listing/validating shuffle rules
- deterministic parallel shuffle generation
- optional EXIT-gap sequence splitting
- computing and summarizing a windowed mixing-capacity index series
"""

import os
import pathlib
import random
import argparse
import json
from datetime import datetime, timedelta
from concurrent.futures import ProcessPoolExecutor
from functools import reduce
from collections import Counter, defaultdict
from math import lgamma

from rules_registry import RuleContext, register_rule, all_rules
from plugin_loader import load_plugin_file

_LOADED_PLUGIN_PATHS = set()

def ensure_plugins_loaded(plugin_paths):
    for p in plugin_paths or []:
        p = str(pathlib.Path(p).expanduser().resolve())
        if p in _LOADED_PLUGIN_PATHS:
            continue
        try:
            load_plugin_file(p)
        except Exception as e:
            raise SystemExit(f"Failed to load plugin '{p}': {e}")
        _LOADED_PLUGIN_PATHS.add(p)

# ---------------------------
# I/O helpers
# ---------------------------

def load_data(file_path):
    with open(file_path, 'r') as file:
        data = file.readlines()
    return [line.strip() for line in data]

def save_shuffled_sequence(sequence, file_path):
    with open(file_path, 'w') as file:
        for row in sequence:
            file.write(row + '\n')

# ---------------------------
# Hash functions
# ---------------------------

def full_shuffle(ctx):
    # put all in same pool
    return 1

def same_year(ctx):
    return ctx.datetime.year

def same_month(ctx):
    return (ctx.datetime.month)

def same_day_of_week(ctx):
    return ctx.datetime.weekday()

def same_time_of_day(ctx):
    hour = ctx.datetime.hour
    if 5 <= hour < 12:
        return "morning"
    elif 12 <= hour < 17:
        return "afternoon"
    elif 17 <= hour < 21:
        return "evening"
    else:
        return "night"

# Register built-in rules (plugins will add more at runtime)
register_rule("Full Shuffle", full_shuffle, "All arrivals in one pool (no constraints).")
register_rule("Shuffle by Year", same_year, "Only shuffle among arrivals in the same year.")
register_rule("Shuffle by Month", same_month, "Only shuffle among arrivals in the same month.")
register_rule("Shuffle by Day of the Week", same_day_of_week, "Only shuffle among same weekday arrivals.")
register_rule("Shuffle by Time of Day", same_time_of_day, "Only shuffle among morning/afternoon/evening/night.")

def list_hash_names() -> list[str]:
    # returns current rule names including plugins already loaded in this process
    return list(all_rules().keys())

def _rule_fn(name: str):
    return all_rules()[name].fn

# ---------------------------
# Core logic (shuffle)
# ---------------------------

_DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"

def _row_error(message: str, line_number: int | None = None) -> ValueError:
    prefix = f"Input line {line_number}: " if line_number is not None else ""
    return ValueError(prefix + message)

def _reject_nonstandard_json_constant(value: str):
    raise ValueError(f"non-standard JSON value {value!r}")

def _parse_input_row(row: str, line_number: int | None = None) -> tuple[dict, list[tuple[str, datetime]]]:
    """Parse and validate one JSON Lines input row."""
    try:
        payload = json.loads(row, parse_constant=_reject_nonstandard_json_constant)
    except (json.JSONDecodeError, ValueError) as e:
        raise _row_error(f"invalid JSON ({e})", line_number) from e

    if not isinstance(payload, dict):
        raise _row_error("row must be a JSON object", line_number)
    if "metadata" not in payload:
        raise _row_error("missing required 'metadata' field", line_number)
    if "events" not in payload:
        raise _row_error("missing required 'events' field", line_number)

    metadata = payload["metadata"]
    if not isinstance(metadata, dict):
        raise _row_error("'metadata' must be a JSON object", line_number)

    raw_events = payload["events"]
    if not isinstance(raw_events, list) or not raw_events:
        raise _row_error("'events' must be a non-empty JSON array", line_number)

    events = []
    for event_index, event in enumerate(raw_events):
        if not isinstance(event, list) or len(event) != 2:
            raise _row_error(
                f"event {event_index} must be a two-element array [room, timestamp]",
                line_number,
            )

        room, timestamp = event
        if not isinstance(room, str):
            raise _row_error(f"event {event_index} room must be a string", line_number)
        if not isinstance(timestamp, str):
            raise _row_error(f"event {event_index} timestamp must be a string", line_number)

        try:
            dt = datetime.strptime(timestamp, _DATETIME_FORMAT)
        except ValueError as e:
            raise _row_error(
                f"event {event_index} has invalid timestamp {timestamp!r}; "
                f"expected {_DATETIME_FORMAT!r}",
                line_number,
            ) from e
        events.append((room, dt))

    return metadata, events

def _parse_row_events(row: str) -> list[tuple[str, datetime]]:
    """Compatibility helper returning only the events from one JSON Lines row."""
    _, events = _parse_input_row(row)
    return events

def _evaluate_rule(fn, ctx: RuleContext):
    """Evaluate one rule and ensure its grouping value can be used as a dict key."""
    rule_name = getattr(fn, "__name__", repr(fn))
    try:
        value = fn(ctx)
    except KeyError as e:
        missing_key = e.args[0] if e.args else "<unknown>"
        raise ValueError(
            f"Shuffle rule {rule_name!r} requires missing metadata field {missing_key!r}"
        ) from e

    try:
        hash(value)
    except TypeError as e:
        raise ValueError(
            f"Shuffle rule {rule_name!r} returned an unhashable value of type "
            f"{type(value).__name__}; return a string, number, tuple, or other hashable value"
        ) from e
    return value

def _split_events_on_exit_gap(
    events: list[tuple[str, datetime]],
    threshold: timedelta | None,
    exit_token: str = "EXIT",
) -> list[list[tuple[str, datetime]]]:
    """
    Returns list of segments (each a list of (room, dt)).
    Split happens when current room == EXIT and gap to next event > threshold.
    EXIT stays with the preceding segment; next event starts the new segment.
    """
    if not events:
        return []
    if threshold is None:
        return [events]

    segments = []
    current = [events[0]]

    for idx in range(1, len(events)):
        prev_room, prev_dt = events[idx - 1]
        room, dt = events[idx]

        # if the previous event was EXIT, check the gap to the next event
        if prev_room == exit_token and (dt - prev_dt) > threshold:
            # close current segment at the EXIT (already included)
            segments.append(current)
            # start a new segment with the current event
            current = [(room, dt)]
        else:
            current.append((room, dt))

    segments.append(current)
    return segments


def calculate_time_deltas(input_data, exit_gap_seconds: float | None = None, exit_token: str = "EXIT"):
    """
    Optionally split a row into multiple sequences when the time between an EXIT
    and the next token exceeds exit_gap_seconds.
    """
    threshold = None if exit_gap_seconds is None else timedelta(seconds=float(exit_gap_seconds))

    sequences = []
    initial_datetimes = []
    metadata_rows = []

    for line_number, row in enumerate(input_data, start=1):
        metadata, events = _parse_input_row(row, line_number=line_number)
        for segment in _split_events_on_exit_gap(events, threshold, exit_token=exit_token):
            first_datetime = segment[0][1]
            sequence = []

            for j, (room, dt) in enumerate(segment):
                if j == 0:
                    sequence.append((room, dt))
                else:
                    sequence.append((room, dt - first_datetime))

            sequences.append(sequence)
            initial_datetimes.append(first_datetime)
            metadata_rows.append(metadata)

    return sequences, initial_datetimes, metadata_rows

def shuffle_sequences(sequences, initial_datetimes, selected_hash_functions, metadata_rows=None):
    """
    Uses global 'random' module state. Determinism is achieved by seeding before calling this function.
    """

    if metadata_rows is None:
        metadata_rows = [{} for _ in sequences]
    if not (len(sequences) == len(initial_datetimes) == len(metadata_rows)):
        raise ValueError("sequences, initial_datetimes, and metadata_rows must have equal lengths")

    # 1) Build grouping keys
    pool_fns = [fn for fn in selected_hash_functions]

    hash_groups = defaultdict(list)
    for i, dt in enumerate(initial_datetimes):
        ctx = RuleContext(datetime=dt, metadata=metadata_rows[i])
        key = tuple(_evaluate_rule(fn, ctx) for fn in pool_fns) if pool_fns else None  # one bucket if no pool_fns
        hash_groups[key].append(i)

    # 2) Shuffle within each hash group (map dest -> src)
    reshuffled_initial_datetimes = initial_datetimes[:]
    for group_indices in hash_groups.values():
        if len(group_indices) > 1:
            perm = group_indices[:]           # copy as source
            random.shuffle(perm)              # permute source indices
            for dest_idx, src_idx in zip(group_indices, perm):
                reshuffled_initial_datetimes[dest_idx] = initial_datetimes[src_idx]


    reshuffled_sequences = []

    for i, sequence in enumerate(sequences):
        new_initial_datetime = reshuffled_initial_datetimes[i]
        reshuffled_sequence = []

        for j, (room, time_info) in enumerate(sequence):
            if j == 0:
                reshuffled_sequence.append((room, new_initial_datetime))
            else:
                new_datetime = new_initial_datetime + time_info
                reshuffled_sequence.append((room, new_datetime))

        output_events = [
            [room, dt.strftime(_DATETIME_FORMAT)]
            for room, dt in reshuffled_sequence
        ]
        output_row = {
            "metadata": metadata_rows[i],
            "events": output_events,
        }
        reshuffled_sequences.append(
            json.dumps(output_row, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        )

    return reshuffled_sequences

def generate_one_shuffle(
    job_index, sequences, initial_datetimes, selected_hash_names, base_seed,
    plugin_paths=None, metadata_rows=None
):
    """
    Each job gets a deterministic seed derived from base_seed and job_index.
    This controls random.shuffle calls.
    """
    if base_seed is not None:
        # Use a simple, reproducible derivation to avoid collisions
        job_seed = (int(base_seed) + int(job_index)) & 0xFFFFFFFF
        random.seed(job_seed)

    # Ensure plugins loaded in worker as well (needed for spawn)
    ensure_plugins_loaded(plugin_paths)
    
    # Reconstruct function objects from names (safer for multiprocessing)
    selected_fns = [_rule_fn(name) for name in selected_hash_names]
    return shuffle_sequences(sequences, initial_datetimes, selected_fns, metadata_rows=metadata_rows)

# ---------------------------
# Mixing capacity metric (pure functions; orchestrator handles CSV)
# ---------------------------

def _logfact(n: int) -> float:
    """Stable log(n!) via lgamma."""
    return lgamma(n + 1)

def _load_arrivals_only_from_lines(lines, exit_gap_seconds: float | None = None, exit_token: str = "EXIT"):
    """
    Extract (pseudo_arrival_id, first_datetime) from input rows.

    If exit_gap_seconds is set, a single input line may produce multiple arrivals:
    one per segment created by splitting on (EXIT -> next) gap > threshold.
    """
    threshold = None if exit_gap_seconds is None else timedelta(seconds=float(exit_gap_seconds))

    arrivals = []
    arrival_id = 0

    for line_no, line in enumerate(lines):
        line = line.strip()
        if not line:
            continue

        metadata, events = _parse_input_row(line, line_number=line_no + 1)
        segments = _split_events_on_exit_gap(events, threshold, exit_token=exit_token)

        for seg_idx, segment in enumerate(segments):
            if not segment:
                continue
            first_dt = segment[0][1]
            # unique id per segment; keep line_no in there if you ever want traceability
            arrivals.append(((line_no, seg_idx, arrival_id), first_dt, metadata))
            arrival_id += 1

    return arrivals

def _compute_mixing_index_series_from_arrivals(
    arrivals,
    selected_hash_names,
    t_start: int, step: int, num_steps: int, window_size: int
):
    """
    Compute per-window mixing capacity time series.

    Returns list of dict rows:
      {t_start, t_end, window_size, N, logM, logMmax, I, rules}
    With:
      I in [0,1], rules is "name + name + ...", may be empty for Unshuffled.

    Notes:
    - Reuses existing hash functions from registry to build pool keys (never calls full_shuffle).
    - Handles identical timestamps via multiplicities.
    - Windows with N<=1: define I=1.0 (constraints don't matter).
    """
    # pre-sort arrivals by timestamp
    arrivals = sorted(arrivals, key=lambda x: x[1])
    stamps = [int(dt.timestamp()) for _, dt, _ in arrivals]

    # Unconstrained only when no pool functions were selected
    rules = all_rules()
    pool_fns = [rules[n].fn for n in selected_hash_names if n in rules]
    unconstrained = not pool_fns


    rows = []
    left = 0
    right = 0
    for i in range(num_steps):
        w_start = t_start + i * step
        w_end   = w_start + window_size

        # advance pointers so that arrivals[left:right] ∈ [w_start, w_end)
        while left < len(stamps) and stamps[left] < w_start:
            left += 1
        while right < len(stamps) and stamps[right] < w_end:
            right += 1

        window = arrivals[left:right]
        N = len(window)

        if N <= 1:
            rows.append({
                "t_start": w_start, "t_end": w_end, "window_size": window_size,
                "N": N, "logM": 0.0, "logMmax": 0.0, "I": 1.0,
                "rules": " + ".join(selected_hash_names)
            })
            continue

        # multiplicities of exact timestamps across the whole window
        ts_all = [dt.strftime(_DATETIME_FORMAT) for _, dt, _ in window]
        mult_all = Counter(ts_all)
        logMmax = _logfact(N) - sum(_logfact(c) for c in mult_all.values())

        if logMmax <= 0:
            rows.append({
                "t_start": w_start, "t_end": w_end, "window_size": window_size,
                "N": N, "logM": 0.0, "logMmax": 0.0, "I": 1.0,
                "rules": " + ".join(selected_hash_names)
            })
            continue

        # If unconstrained or no pool functions were selected, logM equals the unconstrained baseline.
        if unconstrained:
            logM = logMmax
        else:
            # group by combined pool key
            pools = defaultdict(list)
            for _, dt, metadata in window:
                ctx = RuleContext(datetime=dt, metadata=metadata)
                key = tuple(_evaluate_rule(fn, ctx) for fn in pool_fns)
                pools[key].append(dt)

            logM = 0.0
            for dts in pools.values():
                n_p = len(dts)
                ts_p = [dt.strftime(_DATETIME_FORMAT) for dt in dts]
                mult_p = Counter(ts_p)
                logM += _logfact(n_p) - sum(_logfact(c) for c in mult_p.values())

        I = max(0.0, min(1.0, logM / logMmax))
        rows.append({
            "t_start": w_start, "t_end": w_end, "window_size": window_size,
            "N": N, "logM": logM, "logMmax": logMmax, "I": I,
            "rules": " + ".join(selected_hash_names)
        })
    return rows

def compute_mixing_index_series(
    input_path: str,
    selected_hash_names,
    t_start: int, step: int, num_steps: int, window_size: int, exit_gap_seconds: float | None = None,
    exit_token: str = "EXIT"
):
    """
    Public API for orchestrators:
      - Reads arrivals from input_path
      - Computes per-window mixing series using selected_hash_names and time sweep args
      - Returns list of rows with fields:
          t_start, t_end, window_size, N, logM, logMmax, I, rules
    """
    lines = load_data(input_path)
    arrivals = _load_arrivals_only_from_lines(lines, exit_gap_seconds=exit_gap_seconds, exit_token=exit_token)
    if not arrivals:
        return []
    return _compute_mixing_index_series_from_arrivals(
        arrivals, selected_hash_names, t_start, step, num_steps, window_size
    )

def summarize_mixing_rows(per_window_rows):
    """
    Aggregate an overall network statistic from per-window rows.

    Returns a dict:
      {
        "metric": "mixing_summary",
        "I_global": sum(logM)/sum(logMmax)  (0..1),
        "logM_sum": ...,
        "logMmax_sum": ...,
        "N_total": sum of N,
        "rules": " + ".join(names)
      }
    """
    if not per_window_rows:
        return {
            "metric": "mixing_summary",
            "I_global": "",
            "logM_sum": 0.0,
            "logMmax_sum": 0.0,
            "N_total": 0,
            "rules": ""
        }
    logM_sum = sum(r.get("logM", 0.0) for r in per_window_rows)
    logMmax_sum = sum(r.get("logMmax", 0.0) for r in per_window_rows)
    I_global = (logM_sum / logMmax_sum) if logMmax_sum > 0 else 1.0
    rules = per_window_rows[0].get("rules", "")
    N_total = sum(r.get("N", 0) for r in per_window_rows)
    return {
        "metric": "mixing_summary",
        "I_global": I_global,
        "logM_sum": logM_sum,
        "logMmax_sum": logMmax_sum,
        "N_total": N_total,
        "rules": rules
    }

# ---------------------------
# CLI
# ---------------------------

def parse_args():
    parser = argparse.ArgumentParser(
        description="Shuffle sequences with optional hash constraints. Supports deterministic seeding and CLI use."
    )
    parser.add_argument("-i", "--input", help="Path to input text file.")
    parser.add_argument("-o", "--output", help="Directory to write shuffled sequences.")
    parser.add_argument("-n", "--num-shuffles", type=int, help="Number of shuffled sequence files to create.", dest="num_shuffles")
    parser.add_argument(
        "-H", "--hashes",
        nargs="+",
        help=(
            "Hash function selections by name or index (1-based). "
            "Examples: --hashes 1 3  OR  --hashes 'Shuffle by Year' 'Shuffle by Month'"
        ),
    )
    parser.add_argument(
    "--exit-token",type=str,default="EXIT",help="Room token that marks an exit event for splitting (default: EXIT).")
    parser.add_argument("--exit-gap-seconds",type=float,default=None,help="If set, split sequences when time between EXIT and next token exceeds this many seconds.")

    parser.add_argument("--seed", type=int, default=None, help="Random seed for reproducible shuffles (optional).")
    parser.add_argument("--workers", type=int, default=None, help="Number of worker processes (default: CPU count).")
    parser.add_argument("--list-hashes", action="store_true", help="List available hash functions and exit.")
    parser.add_argument( "--plugin", action="append", default=[], help="Path to a Python plugin file that registers additional shuffle rules. Can be used multiple times.",)
    return parser.parse_args()

def list_hashes():
    print("Available hash functions:")
    for i, name in enumerate(list_hash_names(), start=1):
        print(f"{i}. {name}")

def resolve_hash_selections(hashes_arg):
    """
    Accepts a list of tokens that can be 1-based indices or exact names.
    Returns a list of canonical names.
    """
    if not hashes_arg:
        return []  # No constraints -> behaves like 'Full Shuffle' only if you include it explicitly
    selected_names = []
    names = list_hash_names()
    rules = all_rules()
    for token in hashes_arg:
        # Try index
        try:
            idx = int(token)
            if 1 <= idx <= len(names):
                selected_names.append(names[idx - 1])
                continue
            else:
                raise ValueError
        except ValueError:
            # Try exact name
            if token in rules:
                selected_names.append(token)
            else:
                # Try forgiving match (case-insensitive full name)
                matches = [name for name in names if name.lower() == token.lower()]
                if matches:
                    selected_names.append(matches[0])
                else:
                    raise SystemExit(f"Unknown hash selection: {token}")
    return selected_names

def generate_shuffles(input_path: str, output_dir: str, num_shuffles: int,
                      selected_hash_names: list[str], seed: int | None = None,
                      workers: int | None = None, plugin_paths: list[str] | None = None,
                      exit_gap_seconds: float | None = None,
                      exit_token: str = "EXIT"):
    input_data = load_data(input_path)
    sequences, initial_datetimes, metadata_rows = calculate_time_deltas(input_data, exit_gap_seconds=exit_gap_seconds, exit_token=exit_token)

    os.makedirs(output_dir, exist_ok=True)

    with ProcessPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(
                generate_one_shuffle,
                idx,
                sequences,
                initial_datetimes,
                selected_hash_names,
                seed,
                plugin_paths,
                metadata_rows
            )
            for idx in range(num_shuffles)
        ]

        for idx, future in enumerate(futures):
            shuffled_sequences = future.result()
            file_path = os.path.join(output_dir, f"{idx}.jsonl")
            save_shuffled_sequence(shuffled_sequences, file_path)

# ---------------------------
# Main
# ---------------------------

if __name__ == "__main__":
    args = parse_args()

    # Load plugin files BEFORE list-hashes or resolving selections
    ensure_plugins_loaded(args.plugin)


    if args.list_hashes:
        list_hashes()
        raise SystemExit(0)

    # If any required args are missing, fall back to interactive prompts (backward-compatible)
    if not (args.input and args.output and args.num_shuffles is not None and args.hashes):
        if not args.input:
            args.input = input("Enter the path to the input text file: ").strip()
        if not args.output:
            args.output = input("Enter the directory where shuffled sequences should be saved: ").strip()
        if args.num_shuffles is None:
            args.num_shuffles = int(input("Enter the number of shuffled sequences to create: ").strip())
        if not args.hashes:
            list_hashes()
            raw = input("Select hash functions to use (by number or name, space-separated): ").split()
            args.hashes = raw

    selected_hash_names = resolve_hash_selections(args.hashes)

    # Load data
    input_data = load_data(args.input)

    # Precompute deltas
    sequences, initial_datetimes, metadata_rows = calculate_time_deltas(input_data, exit_gap_seconds=args.exit_gap_seconds, exit_token=args.exit_token)

    # Ensure output dir exists
    os.makedirs(args.output, exist_ok=True)

    # Parallel generation
    with ProcessPoolExecutor(max_workers=args.workers) as executor:
        futures = [
            executor.submit(
                generate_one_shuffle,
                idx,
                sequences,
                initial_datetimes,
                selected_hash_names,
                args.seed,
                args.plugin,
                metadata_rows
            )
            for idx in range(args.num_shuffles)
        ]

        for idx, future in enumerate(futures):
            shuffled_sequences = future.result()
            file_path = os.path.join(args.output, f"{idx}.jsonl")
            save_shuffled_sequence(shuffled_sequences, file_path)

    print(
        f"{args.num_shuffles} shuffled sequence files have been created in {args.output} "
        f"using: {', '.join(selected_hash_names)}"
        + (f" (seed={args.seed})" if args.seed is not None else "")
        + "."
    )

