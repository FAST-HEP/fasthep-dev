#!/usr/bin/env python3
"""Print a short report of a finished run from its ``run_summary.yaml``.

Usage: run_report.py RUN_DIR_OR_SUMMARY [--json]

Reads one run directory (or the ``run_summary.yaml`` itself) and prints what the run
recorded: backend and outcome, partitions, progress counts, execution settings and
warnings. Anything the summary does not hold is printed as ``not recorded``; a missing
key never raises. Read-only: nothing is written, nothing is submitted.

Exit codes: 0 report printed (also for a failed run), 2 the summary cannot be read.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

NOT_RECORDED = "not recorded"
SUMMARY_NAME = "run_summary.yaml"

Section = tuple[str, list[tuple[str, Any]]]


class ReportError(Exception):
    """The summary cannot be read; the message says why."""


def find_summary(path: Path) -> Path:
    summary = path / SUMMARY_NAME if path.is_dir() else path
    if not summary.is_file():
        raise ReportError(f"no {SUMMARY_NAME} at {path}")
    return summary


def load_summary(path: Path) -> dict[str, Any]:
    summary = find_summary(path)
    try:
        data = yaml.safe_load(summary.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ReportError(f"cannot read {summary}: {exc}") from exc
    if not isinstance(data, dict):
        raise ReportError(f"{summary} is not a mapping")
    return data


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _get(mapping: dict[str, Any], *keys: str) -> Any:
    """Return the nested value at ``keys`` or ``NOT_RECORDED`` when any step is absent."""
    value: Any = mapping
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            return NOT_RECORDED
        value = value[key]
    return NOT_RECORDED if value is None else value


def _outcome(success: Any) -> str:
    if success is True:
        return "success"
    if success is False:
        return "failed"
    return NOT_RECORDED


def _partition_rows(summary: dict[str, Any]) -> list[tuple[str, Any]]:
    entries = summary.get("partitions")
    if not isinstance(entries, list):
        return [("partitions", NOT_RECORDED)]
    datasets: Counter[str] = Counter()
    events = 0
    for entry in entries:
        partition = _mapping(_mapping(entry).get("partition"))
        datasets[str(partition.get("dataset", NOT_RECORDED))] += 1
        start, stop = partition.get("start"), partition.get("stop")
        if isinstance(start, int) and isinstance(stop, int):
            events += stop - start
    rows: list[tuple[str, Any]] = [("partitions", len(entries))]
    if datasets:
        rows.append(("datasets", len(datasets)))
        rows.append(("events in ranges", events))
        rows.extend((f"  {name}", count) for name, count in sorted(datasets.items()))
    return rows


def _progress_rows(summary: dict[str, Any]) -> list[tuple[str, Any]]:
    counts = _mapping(_mapping(summary.get("progress")).get("counts"))
    if not counts:
        return [("counts", NOT_RECORDED)]
    return [(str(key), value) for key, value in counts.items()]


def _execution_rows(summary: dict[str, Any]) -> list[tuple[str, Any]]:
    execution = _mapping(summary.get("execution"))
    rows: list[tuple[str, Any]] = [
        ("staging mode", _get(execution, "staging", "mode")),
        ("profiles", ", ".join(map(str, _list(execution.get("profiles")))) or "none"),
        ("pools", ", ".join(map(str, _mapping(execution.get("pools")))) or "none"),
        ("resources", _mapping(execution.get("resources")) or "none"),
    ]
    if "execution" not in summary:
        return [(label, NOT_RECORDED) for label, _ in rows]
    return rows


def _warning_rows(summary: dict[str, Any]) -> list[tuple[str, Any]]:
    if "warnings" not in summary:
        return [("warnings", NOT_RECORDED)]
    warnings = _list(summary["warnings"])
    if not warnings:
        return [("warnings", "none")]
    return [(f"{i}", str(item)) for i, item in enumerate(warnings, 1)]


def build_report(summary: dict[str, Any]) -> list[Section]:
    run: list[tuple[str, Any]] = [
        ("outcome", _outcome(summary.get("success"))),
        ("backend", _get(summary, "backend")),
        ("strategy", _get(summary, "strategy")),
        ("run id", _get(summary, "progress", "run_id")),
        ("bundle id", _get(summary, "bundle_id")),
    ]
    return [
        ("Run", run),
        ("Partitions", _partition_rows(summary)),
        ("Progress", _progress_rows(summary)),
        ("Execution", _execution_rows(summary)),
        ("Warnings", _warning_rows(summary)),
    ]


def render_text(sections: list[Section]) -> str:
    lines: list[str] = []
    for title, rows in sections:
        lines.append(title)
        width = max((len(label) for label, _ in rows), default=0)
        lines.extend(f"  {label:<{width}}  {value}" for label, value in rows)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_json(sections: list[Section]) -> str:
    payload = {title.lower(): {label.strip(): value for label, value in rows} for title, rows in sections}
    return json.dumps(payload, indent=2, default=str) + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Report what a finished run recorded.")
    parser.add_argument("path", type=Path, help="run directory or run_summary.yaml")
    parser.add_argument("--json", action="store_true", help="print JSON instead of text")
    args = parser.parse_args(argv)
    try:
        sections = build_report(load_summary(args.path))
    except ReportError as exc:
        print(f"run-report: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(render_json(sections) if args.json else render_text(sections))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
