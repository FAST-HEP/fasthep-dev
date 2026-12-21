from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.dev import run_report

LOCAL: dict[str, Any] = {
    "backend": "local",
    "strategy": "default",
    "success": True,
    "execution": {"staging": {"mode": "shared"}, "profiles": [], "pools": {}, "resources": {}},
    "partitions": [
        {"partition": {"id": "a0", "dataset": "dy", "start": 0, "stop": 100}},
        {"partition": {"id": "a1", "dataset": "dy", "start": 100, "stop": 150}},
        {"partition": {"id": "b0", "dataset": "data", "start": 0, "stop": 10}},
    ],
    "warnings": [],
    "progress": {
        "run_id": "run-1",
        "counts": {"total": 3, "pending": 0, "running": 0, "completed": 3, "failed": 0, "finished": 3},
    },
    "bundle_id": "abc123",
}

# The layout of a real Dask-on-HTCondor summary: ``backend`` is a mapping, the shutdown record sits under
# ``backend.htcondor`` and the per-partition resource results under the ``hep.resource_usage`` hook.
HTCONDOR: dict[str, Any] = {
    "backend": {
        "name": "dask",
        "strategy": "htcondor",
        "n_workers": 2,
        "htcondor": {
            "shutdown": {
                "retired": True,
                "jobs_exited": True,
                "method": "retire_workers",
                "grace_s": 120.0,
                "results_released": True,
                "waited_s": 10.3,
                "jobs": {
                    "100.0": {"state": "terminated", "return_value": 0, "output_transferred": True},
                    "101.0": {"state": "terminated", "return_value": 1, "output_transferred": False},
                },
            }
        },
    },
    "strategy": "htcondor",
    "success": True,
    "n_workers": 2,
    "npartitions": 8,
    "partition_selection": {"total_partitions": 8, "selected_partitions": 2},
    "delivery": {"destination": "root://eos.example//out/", "expected": 2, "delivered": 2, "complete": True, "problems": []},
    "hooks": {
        "enabled": [
            {"kind": "hep.dataset_context"},
            {
                "kind": "hep.resource_usage",
                "results": {
                    "resource_usage": [
                        {"partition_id": "p0", "wall_time_s": 10.0, "cpu_user_s": 6.0, "cpu_sys_s": 1.0, "max_rss_mb": 300.0},
                        {"partition_id": "p1", "wall_time_s": 30.0, "cpu_user_s": 20.0, "cpu_sys_s": 3.0, "max_rss_mb": 900.0},
                    ]
                },
            },
        ]
    },
    "warnings": [],
}


def _condor_log(cluster: int, submit: str, execute: str | None, terminate: str | None) -> str:
    lines = [f"000 ({cluster}.000.000) {submit} Job submitted from host: <host>", "..."]
    if execute:
        lines += [f"001 ({cluster}.000.000) {execute} Job executing on host: <host>", "..."]
    if terminate:
        lines += [f"005 ({cluster}.000.000) {terminate} Job terminated.", "\t(1) Normal termination (return value 0)", "..."]
    return "\n".join(lines) + "\n"


def _write(directory: Path, data: object) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "run_summary.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return directory


def _logs(run: Path, **logs: str) -> None:
    folder = run / run_report.CONDOR_LOGS
    folder.mkdir(parents=True)
    for name, text in logs.items():
        (folder / f"{name}.log").write_text(text, encoding="utf-8")


def _report(path: Path, capsys: pytest.CaptureFixture[str], *flags: str) -> str:
    assert run_report.main([str(path), *flags]) == 0
    return capsys.readouterr().out


def _row(out: str, label: str) -> str:
    return next(line.split(" | ", 1)[1].rstrip(" |") for line in out.splitlines() if line.startswith(f"| {label} |"))


def test_local_summary_is_reported_without_htcondor_sections(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = _report(_write(tmp_path / "run", LOCAL), capsys)

    assert _row(out, "outcome") == "success"
    assert _row(out, "partitions") == "3"
    assert _row(out, "events in ranges") == "160"
    assert _row(out, "dataset dy") == "2"
    assert _row(out, "finished") == "3"
    assert _row(out, "staging mode") == "shared"
    assert "## Shutdown" not in out and "## HTCondor" not in out
    assert _row(out, "resource usage") == "not recorded"


def test_accepts_the_summary_file_itself(tmp_path: Path) -> None:
    run = _write(tmp_path / "run", LOCAL)

    assert run_report.main([str(run / "run_summary.yaml")]) == 0


def test_htcondor_summary_reports_delivery_shutdown_and_resources(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = _report(_write(tmp_path / "run", HTCONDOR), capsys)

    assert _row(out, "backend") == "dask" and _row(out, "strategy") == "htcondor" and _row(out, "workers") == "2"
    assert _row(out, "selected of total") == "2 of 8"
    assert (_row(out, "expected"), _row(out, "delivered"), _row(out, "problems")) == ("2", "2", "none")
    assert _row(out, "results released") == "True"
    assert _row(out, "jobs terminated (return 0)") == "1"
    assert _row(out, "jobs terminated (return 1)") == "1"
    assert _row(out, "output not transferred") == "101.0"
    assert _row(out, "wall time") == "min 10.0 · median 20.0 · mean 20.0 · max 30.0 s"
    assert _row(out, "peak memory").endswith("max 900.0 MB")
    assert _row(out, "largest 1") == "p1: 900.0 MB, 30.0 s"
    assert _row(out, "worker jobs") == "not recorded"


def test_queue_and_run_time_come_from_the_condor_logs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = _write(tmp_path / "run", HTCONDOR)
    _logs(
        run,
        **{
            "worker-100": _condor_log(100, "10/21 11:12:45", "10/21 11:15:53", "10/21 11:17:14"),
            "worker-101": _condor_log(101, "10/21 11:12:45", "10/21 11:13:45", "10/21 11:14:45"),
            "worker-102": _condor_log(102, "10/21 11:12:45", "10/21 11:13:00", None),
        },
    )

    out = _report(run, capsys)

    assert _row(out, "worker jobs (logs)") == "3"
    assert _row(out, "queue time (submit to executing)").startswith("min 15.0 · median 60.0")
    assert _row(out, "queue time (submit to executing)").endswith("max 188.0 s")
    assert _row(out, "run time (executing to terminated)") == "min 60.0 · median 70.5 · mean 70.5 · max 81.0 s"
    assert _row(out, "without a terminated event") == "1"


def test_a_log_crossing_new_year_keeps_the_durations_positive() -> None:
    text = _condor_log(1, "12/31 23:58:00", "01/01 00:01:00", "01/01 00:03:00")

    events = run_report._parse_condor_log(text, 2026)

    assert (events["001"][0] - events["000"][0]).total_seconds() == 180
    assert (events["005"][0] - events["001"][0]).total_seconds() == 120


def test_missing_keys_print_not_recorded_instead_of_failing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = _report(_write(tmp_path / "run", {"strategy": "htcondor"}), capsys)

    assert _row(out, "outcome") == "not recorded"
    assert _row(out, "delivery") == "not recorded"
    assert _row(out, "shutdown") == "not recorded"
    assert _row(out, "worker jobs") == "not recorded"
    assert _row(out, "resource usage") == "not recorded"
    assert _row(out, "warnings") == "not recorded"


def test_a_failed_run_with_problems_still_gives_a_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = {
        **HTCONDOR,
        "success": False,
        "warnings": ["worker 3 lost"],
        "delivery": {"expected": 2, "delivered": 1, "complete": False, "problems": ["missing out_1.root"]},
    }

    out = _report(_write(tmp_path / "run", data), capsys)

    assert _row(out, "outcome") == "failed"
    assert _row(out, "problems") == "1"
    assert _row(out, "problem 1") == "missing out_1.root"
    assert _row(out, "1") == "worker 3 lost"


def test_malformed_entries_are_tolerated(tmp_path: Path) -> None:
    data = {
        **HTCONDOR,
        "partitions": [None, "x", {"partition": {"start": "a", "stop": None}}],
        "hooks": {"enabled": [None, {"kind": "hep.resource_usage", "results": {"resource_usage": [1, {"max_rss_mb": "n/a"}]}}]},
        "backend": {"htcondor": {"shutdown": {"jobs": ["not", "a", "mapping"]}}},
    }

    sections = dict(run_report.build_report(data, tmp_path))

    assert ("partitions", 3) in sections["Partitions"]
    assert ("events in ranges", 0) in sections["Partitions"]
    assert ("peak memory", "not recorded") in sections["Resource usage per partition"]


def test_json_output_has_one_object_per_section(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    payload = json.loads(_report(_write(tmp_path / "run", HTCONDOR), capsys, "--json"))

    assert payload["run"]["outcome"] == "success"
    assert payload["delivery"]["delivered"] == 2
    assert payload["shutdown"]["method"] == "retire_workers"


def test_out_writes_the_report_to_a_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "report.md"

    assert run_report.main([str(_write(tmp_path / "run", LOCAL)), "--out", str(target)]) == 0

    assert capsys.readouterr().out == ""
    assert target.read_text(encoding="utf-8").startswith("## Run")


def test_the_run_directory_is_not_modified(tmp_path: Path) -> None:
    run = _write(tmp_path / "run", HTCONDOR)
    _logs(run, w=_condor_log(1, "10/21 11:00:00", "10/21 11:01:00", "10/21 11:02:00"))
    before = sorted((p, p.read_bytes()) for p in run.rglob("*") if p.is_file())

    run_report.main([str(run)])

    assert before == sorted((p, p.read_bytes()) for p in run.rglob("*") if p.is_file())


@pytest.mark.parametrize("content", ["- a\n- b\n", ": : :\n[", ""])
def test_unreadable_summary_exits_2_with_a_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    (tmp_path / "run_summary.yaml").write_text(content, encoding="utf-8")

    assert run_report.main([str(tmp_path)]) == 2
    assert capsys.readouterr().err.startswith("run-report: ")


def test_missing_summary_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_report.main([str(tmp_path)]) == 2
    assert "no run_summary.yaml" in capsys.readouterr().err
