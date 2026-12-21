#!/usr/bin/env python3
"""Print a markdown report of a finished run from its ``run_summary.yaml`` and HTCondor logs.

Usage: run_report.py RUN_DIR_OR_SUMMARY [--json] [--out FILE]

Reads one run directory (or its ``run_summary.yaml``) and reports what the run recorded:
backend and outcome, partitions, progress, execution settings, warnings, delivery, per-partition
resource usage and, for an HTCondor run, the shutdown record and the queue and run time of
every worker job (from the HTCondor user logs under ``execution/dask/htcondor/logs``).
Anything the files do not hold is printed as ``not recorded``; a missing or renamed key never
raises. Read-only: nothing in the run directory is written, nothing is submitted.

Exit codes: 0 report printed (also for a failed run), 2 the summary cannot be read.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

NOT_RECORDED = "not recorded"
SUMMARY_NAME = "run_summary.yaml"
CONDOR_LOGS = Path("execution/dask/htcondor/logs")
RESOURCE_HOOK = "hep.resource_usage"
LARGEST = 5

Section = tuple[str, list[tuple[str, Any]]]

# HTCondor user log event header: "000 (13041069.000.000) 10/21 11:12:45 Job submitted ..."
_EVENT = re.compile(r"^(\d{3}) \((\d+)\.(\d+)\.\d+\) (\d\d)/(\d\d) (\d\d:\d\d:\d\d)")


class ReportError(Exception):
    """The summary cannot be read; the message says why."""


def find_summary(path: Path) -> Path:
    summary = path / SUMMARY_NAME if path.is_dir() else path
    if not summary.is_file():
        raise ReportError(f"no {SUMMARY_NAME} at {path}")
    return summary


def load_summary(summary: Path) -> dict[str, Any]:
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


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _fmt(value: float) -> str:
    return f"{value:.1f}" if abs(value) < 1000 else f"{value:,.0f}"


def _stats(values: list[float], unit: str = "") -> str:
    if not values:
        return NOT_RECORDED
    suffix = f" {unit}" if unit else ""
    return (
        f"min {_fmt(min(values))} · median {_fmt(statistics.median(values))} · "
        f"mean {_fmt(statistics.fmean(values))} · max {_fmt(max(values))}{suffix}"
    )


def _outcome(success: Any) -> str:
    if success is True:
        return "success"
    if success is False:
        return "failed"
    return NOT_RECORDED


def _backend(summary: dict[str, Any]) -> tuple[Any, Any]:
    """Backend name and strategy; ``backend`` is a plain string or a mapping depending on the writer."""
    backend = summary.get("backend")
    if isinstance(backend, dict):
        name = backend.get("name", _get(summary, "execution", "backend"))
        strategy = summary.get("strategy", backend.get("strategy", NOT_RECORDED))
        return name, strategy
    return _get(summary, "backend"), _get(summary, "strategy")


def _is_htcondor(summary: dict[str, Any], run_dir: Path | None) -> bool:
    backend = _mapping(summary.get("backend"))
    return (
        summary.get("strategy") == "htcondor"
        or "htcondor" in backend
        or (run_dir is not None and (run_dir / CONDOR_LOGS).is_dir())
    )


def _run_rows(summary: dict[str, Any]) -> list[tuple[str, Any]]:
    name, strategy = _backend(summary)
    workers = summary.get("n_workers", _get(_mapping(summary.get("backend")), "n_workers"))
    rows: list[tuple[str, Any]] = [
        ("outcome", _outcome(summary.get("success"))),
        ("backend", name),
        ("strategy", strategy),
    ]
    if workers != NOT_RECORDED and workers is not None:
        rows.append(("workers", workers))
    rows += [("run id", _get(summary, "progress", "run_id")), ("bundle id", _get(summary, "bundle_id"))]
    return rows


def _partition_rows(summary: dict[str, Any]) -> list[tuple[str, Any]]:
    entries = summary.get("partitions")
    if not isinstance(entries, list):
        selection = _mapping(summary.get("partition_selection"))
        total = summary.get("npartitions", NOT_RECORDED)
        rows: list[tuple[str, Any]] = [("partitions", total)]
        if "selected_partitions" in selection:
            rows.append(("selected of total", f"{selection['selected_partitions']} of {selection.get('total_partitions', total)}"))
        return rows
    datasets: Counter[str] = Counter()
    events = 0
    for entry in entries:
        partition = _mapping(_mapping(entry).get("partition"))
        datasets[str(partition.get("dataset", NOT_RECORDED))] += 1
        start, stop = partition.get("start"), partition.get("stop")
        if isinstance(start, int) and isinstance(stop, int):
            events += stop - start
    rows = [("partitions", len(entries))]
    if datasets:
        rows.append(("datasets", len(datasets)))
        rows.append(("events in ranges", events))
        rows.extend((f"dataset {name}", count) for name, count in sorted(datasets.items()))
    return rows


def _progress_rows(summary: dict[str, Any]) -> list[tuple[str, Any]]:
    counts = _mapping(_mapping(summary.get("progress")).get("counts"))
    if not counts:
        return [("counts", NOT_RECORDED)]
    return [(str(key), value) for key, value in counts.items()]


def _execution_rows(summary: dict[str, Any]) -> list[tuple[str, Any]]:
    if "execution" not in summary:
        return [("execution", NOT_RECORDED)]
    execution = _mapping(summary["execution"])
    resources = _mapping(execution.get("resources"))
    return [
        ("staging mode", _get(execution, "staging", "mode")),
        ("profiles", ", ".join(map(str, _list(execution.get("profiles")))) or "none"),
        ("pools", ", ".join(map(str, _mapping(execution.get("pools")))) or "none"),
        ("resources", ", ".join(map(str, resources)) or "none"),
    ]


def _warning_rows(summary: dict[str, Any]) -> list[tuple[str, Any]]:
    if "warnings" not in summary:
        return [("warnings", NOT_RECORDED)]
    warnings = _list(summary["warnings"])
    if not warnings:
        return [("warnings", "none")]
    return [(f"{i}", str(item)) for i, item in enumerate(warnings, 1)]


def _delivery_rows(summary: dict[str, Any]) -> list[tuple[str, Any]]:
    delivery = summary.get("delivery", _get(_mapping(summary.get("backend")), "delivery"))
    if not isinstance(delivery, dict):
        return [("delivery", NOT_RECORDED)]
    problems = _list(delivery.get("problems"))
    rows: list[tuple[str, Any]] = [
        ("destination", _get(delivery, "destination")),
        ("expected", _get(delivery, "expected")),
        ("delivered", _get(delivery, "delivered")),
        ("complete", _get(delivery, "complete")),
        ("problems", "none" if "problems" in delivery and not problems else (len(problems) or NOT_RECORDED)),
    ]
    rows.extend((f"problem {i}", str(item)) for i, item in enumerate(problems, 1))
    return rows


def _shutdown_rows(summary: dict[str, Any]) -> list[tuple[str, Any]]:
    shutdown = _mapping(_mapping(_mapping(summary.get("backend")).get("htcondor")).get("shutdown"))
    if not shutdown:
        return [("shutdown", NOT_RECORDED)]
    jobs = _mapping(shutdown.get("jobs"))
    states = Counter(
        f"{_mapping(job).get('state', NOT_RECORDED)} (return {_mapping(job).get('return_value', NOT_RECORDED)})"
        for job in jobs.values()
    )
    untransferred = sorted(str(name) for name, job in jobs.items() if _mapping(job).get("output_transferred") is False)
    rows: list[tuple[str, Any]] = [
        ("method", _get(shutdown, "method")),
        ("workers retired", _get(shutdown, "retired")),
        ("jobs exited", _get(shutdown, "jobs_exited")),
        ("results released", _get(shutdown, "results_released")),
        ("grace (s)", _get(shutdown, "grace_s")),
        ("waited (s)", _get(shutdown, "waited_s")),
        ("jobs", len(jobs) if jobs else NOT_RECORDED),
    ]
    rows.extend((f"jobs {state}", count) for state, count in sorted(states.items()))
    if untransferred:
        rows.append(("output not transferred", ", ".join(untransferred)))
    return rows


def _resource_hook_rows(summary: dict[str, Any]) -> list[dict[str, Any]]:
    for hook in _list(_mapping(summary.get("hooks")).get("enabled")):
        if _mapping(hook).get("kind") == RESOURCE_HOOK:
            records = _mapping(_mapping(hook).get("results")).get("resource_usage")
            return [r for r in _list(records) if isinstance(r, dict)]
    return []


def _resource_rows(summary: dict[str, Any]) -> list[tuple[str, Any]]:
    records = _resource_hook_rows(summary)
    if not records:
        return [("resource usage", NOT_RECORDED)]
    rows: list[tuple[str, Any]] = [("partitions measured", len(records))]
    for label, key, unit in (
        ("wall time", "wall_time_s", "s"),
        ("cpu user", "cpu_user_s", "s"),
        ("cpu sys", "cpu_sys_s", "s"),
        ("peak memory", "max_rss_mb", "MB"),
    ):
        values = [v for r in records if (v := _number(r.get(key))) is not None]
        rows.append((label, _stats(values, unit)))
    ranked = sorted(
        (r for r in records if _number(r.get("max_rss_mb")) is not None),
        key=lambda r: float(r["max_rss_mb"]),
        reverse=True,
    )
    for rank, record in enumerate(ranked[:LARGEST], 1):
        wall = _number(record.get("wall_time_s"))
        wall_text = f", {_fmt(wall)} s" if wall is not None else ""
        rows.append((f"largest {rank}", f"{record.get('partition_id', NOT_RECORDED)}: {_fmt(float(record['max_rss_mb']))} MB{wall_text}"))
    return rows


def _parse_condor_log(text: str, year: int) -> dict[str, list[datetime]]:
    """Event times of one HTCondor user log by event code (000 submit, 001 execute, 005 terminate)."""
    events: dict[str, list[datetime]] = {}
    previous: datetime | None = None
    offset = 0
    for line in text.splitlines():
        match = _EVENT.match(line)
        if not match:
            continue
        code, _cluster, _proc, month, day, clock = match.groups()
        try:
            stamp = datetime.strptime(f"{year + offset}-{month}-{day} {clock}", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if previous is not None and stamp < previous - timedelta(days=1):
            offset += 1  # the log crossed New Year; its lines carry no year
            stamp = stamp.replace(year=year + offset)
        previous = stamp
        events.setdefault(code, []).append(stamp)
    return events


def _condor_rows(run_dir: Path | None, year: int) -> list[tuple[str, Any]]:
    logs = sorted((run_dir / CONDOR_LOGS).glob("*.log")) if run_dir is not None and (run_dir / CONDOR_LOGS).is_dir() else []
    if not logs:
        return [("worker jobs", NOT_RECORDED)]
    queue: list[float] = []
    run: list[float] = []
    unfinished = 0
    for log in logs:
        try:
            events = _parse_condor_log(log.read_text(encoding="utf-8", errors="replace"), year)
        except OSError:
            unfinished += 1
            continue
        submitted, started, ended = events.get("000"), events.get("001"), events.get("005")
        if submitted and started:
            queue.append((started[0] - submitted[0]).total_seconds())
        if started and ended:
            run.append((ended[-1] - started[-1]).total_seconds())
        else:
            unfinished += 1
    return [
        ("worker jobs (logs)", len(logs)),
        ("queue time (submit to executing)", _stats(queue, "s")),
        ("run time (executing to terminated)", _stats(run, "s")),
        ("without a terminated event", unfinished),
    ]


def build_report(summary: dict[str, Any], run_dir: Path | None = None, *, year: int | None = None) -> list[Section]:
    year = year if year is not None else datetime.now().year
    sections: list[Section] = [
        ("Run", _run_rows(summary)),
        ("Partitions", _partition_rows(summary)),
        ("Progress", _progress_rows(summary)),
        ("Execution", _execution_rows(summary)),
        ("Delivery", _delivery_rows(summary)),
        ("Resource usage per partition", _resource_rows(summary)),
    ]
    if _is_htcondor(summary, run_dir):
        sections += [("Shutdown", _shutdown_rows(summary)), ("HTCondor worker jobs", _condor_rows(run_dir, year))]
    sections.append(("Warnings", _warning_rows(summary)))
    return sections


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|")


def render_markdown(sections: list[Section]) -> str:
    lines: list[str] = []
    for title, rows in sections:
        lines += [f"## {title}", "", "| | |", "|---|---|"]
        lines += [f"| {label} | {_cell(value)} |" for label, value in rows]
        lines.append("")
    return "\n".join(lines)


def render_json(sections: list[Section]) -> str:
    payload = {title.lower(): {label: value for label, value in rows} for title, rows in sections}
    return json.dumps(payload, indent=2, default=str) + "\n"


def _summary_year(summary: Path) -> int:
    """HTCondor logs carry no year: take it from the summary's modification time."""
    try:
        return datetime.fromtimestamp(summary.stat().st_mtime).year
    except OSError:
        return datetime.now().year


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Report what a finished run recorded.")
    parser.add_argument("path", type=Path, help="run directory or run_summary.yaml")
    parser.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    parser.add_argument("--out", type=Path, help="write the report to this file instead of stdout")
    args = parser.parse_args(argv)
    try:
        summary_path = find_summary(args.path)
        sections = build_report(load_summary(summary_path), summary_path.parent, year=_summary_year(summary_path))
    except ReportError as exc:
        print(f"run-report: {exc}", file=sys.stderr)
        return 2
    text = render_json(sections) if args.json else render_markdown(sections)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
