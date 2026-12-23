#!/usr/bin/env python3
"""Convert metadata-aware JSONL patient sequences to the legacy raw format.

Input JSONL format (one object per line):
    {"metadata": {...}, "events": [["ER", "2026-01-03 08:00:00"], ...]}

Output raw format:
    ER,2026-01-03 08:00:00,...

This module is also imported by the contact-graph GUI for input-format
detection and JSONL conversion.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"
FORMAT_JSONL = "jsonl"
FORMAT_RAW = "raw"


class SequenceFormatError(ValueError):
    """Raised when a sequence file does not match a supported format."""


def _parse_jsonl_events(
    line: str,
    *,
    source: Path,
    line_number: int,
) -> list[tuple[str, str]]:
    """Parse and validate the events array from one JSONL record."""
    try:
        row: Any = json.loads(line)
    except json.JSONDecodeError as exc:
        raise SequenceFormatError(
            f"{source}:{line_number}: invalid JSON: {exc.msg}"
        ) from exc

    if not isinstance(row, dict):
        raise SequenceFormatError(
            f"{source}:{line_number}: expected a JSON object"
        )

    if "events" not in row:
        raise SequenceFormatError(
            f"{source}:{line_number}: missing required 'events' field"
        )

    events = row["events"]
    if not isinstance(events, list) or not events:
        raise SequenceFormatError(
            f"{source}:{line_number}: 'events' must be a non-empty JSON array"
        )

    parsed: list[tuple[str, str]] = []

    for event_index, event in enumerate(events):
        if not isinstance(event, list) or len(event) != 2:
            raise SequenceFormatError(
                f"{source}:{line_number}: event {event_index} must be a two-item array"
            )

        room, timestamp = event

        if not isinstance(room, str):
            raise SequenceFormatError(
                f"{source}:{line_number}: event {event_index} room must be a string"
            )
        if not isinstance(timestamp, str):
            raise SequenceFormatError(
                f"{source}:{line_number}: event {event_index} timestamp must be a string"
            )
        if "," in room or "\n" in room or "\r" in room:
            raise SequenceFormatError(
                f"{source}:{line_number}: event {event_index} room contains a comma "
                "or newline and cannot be represented in raw format"
            )

        try:
            datetime.strptime(timestamp, DATETIME_FORMAT)
        except ValueError as exc:
            raise SequenceFormatError(
                f"{source}:{line_number}: event {event_index} has invalid timestamp "
                f"{timestamp!r}; expected {DATETIME_FORMAT!r}"
            ) from exc

        parsed.append((room, timestamp))

    return parsed


def _format_raw_sequence(events: Iterable[tuple[str, str]]) -> str:
    tokens: list[str] = []
    for room, timestamp in events:
        tokens.extend((room, timestamp))
    return ",".join(tokens)


def _validate_raw_line(line: str, *, source: Path, line_number: int) -> None:
    """Validate one legacy raw sequence line."""
    items = line.split(",")
    if len(items) < 2 or len(items) % 2 != 0:
        raise SequenceFormatError(
            f"{source}:{line_number}: raw sequence must contain alternating "
            "room,timestamp pairs"
        )

    for i in range(0, len(items), 2):
        room = items[i]
        timestamp = items[i + 1]

        if not room:
            raise SequenceFormatError(
                f"{source}:{line_number}: empty room token at event {i // 2}"
            )

        try:
            datetime.strptime(timestamp, DATETIME_FORMAT)
        except ValueError as exc:
            raise SequenceFormatError(
                f"{source}:{line_number}: invalid timestamp {timestamp!r}; "
                f"expected {DATETIME_FORMAT!r}"
            ) from exc


def detect_sequence_format(input_path: Path) -> str:
    """Detect JSONL versus legacy raw input using the first non-empty row."""
    input_path = Path(input_path)

    if not input_path.is_file():
        raise FileNotFoundError(f"Input file does not exist: {input_path}")

    with input_path.open("r", encoding="utf-8-sig") as source_file:
        for line_number, line in enumerate(source_file, start=1):
            stripped = line.strip()
            if not stripped:
                continue

            if stripped.startswith("{"):
                _parse_jsonl_events(
                    stripped,
                    source=input_path,
                    line_number=line_number,
                )
                return FORMAT_JSONL

            _validate_raw_line(
                stripped,
                source=input_path,
                line_number=line_number,
            )
            return FORMAT_RAW

    raise SequenceFormatError(f"{input_path}: no non-empty sequence rows were found")


def convert_jsonl_to_raw(input_path: Path, output_path: Path) -> int:
    """Convert JSONL sequences to raw format; return rows written."""
    input_path = Path(input_path)
    output_path = Path(output_path)

    if not input_path.is_file():
        raise FileNotFoundError(f"Input file does not exist: {input_path}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    rows_written = 0

    with input_path.open("r", encoding="utf-8-sig") as source_file, output_path.open(
        "w",
        encoding="utf-8",
        newline="\n",
    ) as output_file:
        for line_number, line in enumerate(source_file, start=1):
            stripped = line.strip()
            if not stripped:
                continue

            events = _parse_jsonl_events(
                stripped,
                source=input_path,
                line_number=line_number,
            )
            output_file.write(_format_raw_sequence(events) + "\n")
            rows_written += 1

    if rows_written == 0:
        raise SequenceFormatError(
            f"{input_path}: no non-empty sequence rows were found"
        )

    return rows_written


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Convert metadata-aware JSONL patient sequences to the legacy "
            "ROOM,timestamp,... raw sequence format."
        )
    )
    parser.add_argument("input", type=Path, help="Input JSONL sequence file.")
    parser.add_argument("output", type=Path, help="Output raw text file.")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    input_path = args.input.expanduser().resolve()
    output_path = args.output.expanduser().resolve()

    rows = convert_jsonl_to_raw(input_path, output_path)
    print(f"Converted {rows} sequence(s).")
    print(f"Saved raw sequence file to: {output_path}")


if __name__ == "__main__":
    main()
