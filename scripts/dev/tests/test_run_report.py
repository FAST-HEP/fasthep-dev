from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from scripts.dev import run_report

SUMMARY = {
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


def _write(directory: Path, data: object) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "run_summary.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return directory


def test_reports_a_complete_summary(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = run_report.main([str(_write(tmp_path / "run", SUMMARY))])

    out = capsys.readouterr().out
    assert rc == 0
    assert "outcome    success" in out
    assert "partitions        3" in out
    assert "events in ranges  160" in out
    assert any(line.split() == ["dy", "2"] for line in out.splitlines())
    assert "finished   3" in out
    assert "staging mode  shared" in out
    assert "not recorded" not in out


def test_accepts_the_summary_file_itself(tmp_path: Path) -> None:
    run = _write(tmp_path / "run", SUMMARY)

    assert run_report.main([str(run / "run_summary.yaml")]) == 0


def test_missing_keys_print_not_recorded_instead_of_failing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = run_report.main([str(_write(tmp_path / "run", {"backend": "htcondor"}))])

    out = capsys.readouterr().out
    assert rc == 0
    assert "backend    htcondor" in out
    assert "outcome    not recorded" in out
    assert "partitions  not recorded" in out
    assert "counts  not recorded" in out
    assert "warnings  not recorded" in out


def test_a_failed_run_still_gives_a_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = {**SUMMARY, "success": False, "warnings": ["worker 3 lost"]}

    rc = run_report.main([str(_write(tmp_path / "run", data))])

    out = capsys.readouterr().out
    assert rc == 0
    assert "outcome    failed" in out
    assert "worker 3 lost" in out


def test_malformed_partition_entries_are_tolerated(tmp_path: Path) -> None:
    data = {**SUMMARY, "partitions": [None, "x", {"partition": {"start": "a", "stop": None}}]}

    sections = dict(run_report.build_report(data))

    assert ("partitions", 3) in sections["Partitions"]
    assert ("events in ranges", 0) in sections["Partitions"]


def test_json_output_has_one_object_per_section(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run_report.main([str(_write(tmp_path / "run", SUMMARY)), "--json"])

    payload = json.loads(capsys.readouterr().out)
    assert payload["run"]["outcome"] == "success"
    assert payload["progress"]["finished"] == 3
    assert payload["warnings"]["warnings"] == "none"


@pytest.mark.parametrize("content", ["- a\n- b\n", ": : :\n[", ""])
def test_unreadable_summary_exits_2_with_a_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    (tmp_path / "run_summary.yaml").write_text(content, encoding="utf-8")

    rc = run_report.main([str(tmp_path)])

    assert rc == 2
    assert capsys.readouterr().err.startswith("run-report: ")


def test_missing_summary_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_report.main([str(tmp_path)]) == 2
    assert "no run_summary.yaml" in capsys.readouterr().err
