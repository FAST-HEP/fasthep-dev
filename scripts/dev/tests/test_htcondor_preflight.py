from __future__ import annotations

import socket
from collections.abc import Sequence

import pytest

from scripts.dev import htcondor_preflight as pre
from scripts.dev.htcondor_preflight import FAIL, NA, OK, WARN, CommandResult


def fake(**results: CommandResult | None):
    """A runner answering by tool name; a missing entry means the tool is not installed."""

    def run(command: Sequence[str]) -> CommandResult:
        result = results.get(command[0])
        return CommandResult(None) if result is None else result

    return run


QUOTA = "Volume Name    Quota    Used %Used   Partition\nuser.x   10000000  {used} {pct}%   30%\n"


def test_kerberos_ok_fail_and_missing() -> None:
    assert pre.check_kerberos(fake(klist=CommandResult(0))).status == OK
    assert pre.check_kerberos(fake(klist=CommandResult(1))).status == FAIL
    missing = pre.check_kerberos(fake())
    assert (missing.status, "not available" in missing.detail) == (FAIL, True)


@pytest.mark.parametrize(
    ("seconds", "status"),
    [("86400", OK), ("43200", OK), ("3600", FAIL), ("0", FAIL), ("-5", FAIL), ("junk", FAIL)],
)
def test_proxy_time_left(seconds: str, status: str) -> None:
    check = pre.check_proxy(fake(**{"voms-proxy-info": CommandResult(0, seconds + "\n")}), 12)
    assert check.status == status


def test_proxy_missing_tool_and_no_proxy() -> None:
    assert pre.check_proxy(fake(), 12).status == FAIL
    assert pre.check_proxy(fake(**{"voms-proxy-info": CommandResult(1, "")}), 12).status == FAIL


@pytest.mark.parametrize(("pct", "status"), [(50, OK), (89, OK), (90, WARN), (99, WARN), (100, FAIL)])
def test_afs_quota_thresholds(pct: int, status: str) -> None:
    run = fake(fs=CommandResult(0, QUOTA.format(used=pct * 100, pct=pct)))
    check = pre.check_afs_quota(run, "/afs/x", 90)
    assert check.status == status
    assert f"{pct}%" in check.detail


def test_afs_quota_not_available_is_not_a_failure_and_garbage_is() -> None:
    assert pre.check_afs_quota(fake(), "/h", 90).status == NA
    assert pre.check_afs_quota(fake(fs=CommandResult(0, "odd\n")), "/h", 90).status == FAIL
    assert pre.check_afs_quota(fake(fs=CommandResult(1, "")), "/h", 90).status == FAIL


def test_port_free_and_taken_name_the_node() -> None:
    with socket.socket() as taken:
        taken.bind(("", 0))
        taken.listen()
        port = taken.getsockname()[1]
        busy = pre.check_port(port)
    assert busy.status == FAIL
    assert socket.gethostname() in busy.detail
    free = pre.check_port(port)
    assert free.status == OK
    assert socket.gethostname() in free.detail


def test_queue_empty_listing_and_failures() -> None:
    assert pre.check_queue(fake(condor_q=CommandResult(0, ""))).status == OK
    listing = "12 0 2\n12 1 2\n"
    warn = pre.check_queue(fake(condor_q=CommandResult(0, listing)))
    assert (warn.status, "12.0" in warn.detail, "2 job(s)" in warn.detail) == (WARN, True, True)
    many = pre.check_queue(fake(condor_q=CommandResult(0, "".join(f"{i} 0 1\n" for i in range(8)))))
    assert "and 3 more" in many.detail
    assert pre.check_queue(fake(condor_q=CommandResult(1, ""))).status == FAIL
    assert pre.check_queue(fake()).status == FAIL


def _healthy() -> pre.Runner:
    return fake(
        klist=CommandResult(0),
        **{"voms-proxy-info": CommandResult(0, "86400")},
        fs=CommandResult(0, QUOTA.format(used=100, pct=10)),
        condor_q=CommandResult(0, ""),
    )


def test_exit_code_is_zero_unless_a_check_fails(capsys: pytest.CaptureFixture[str]) -> None:
    with socket.socket() as probe:
        probe.bind(("", 0))
        port = probe.getsockname()[1]
    assert pre.main(["--port", str(port)], run=_healthy()) == 0
    out = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in out] == [OK, OK, OK, OK, OK]

    warning = fake(klist=CommandResult(0), **{"voms-proxy-info": CommandResult(0, "86400")}, condor_q=CommandResult(0, "1 0 2\n"))
    assert pre.main(["--port", str(port)], run=warning) == 0

    failing = fake(**{"voms-proxy-info": CommandResult(0, "86400")}, condor_q=CommandResult(0, ""))
    assert pre.main(["--port", str(port)], run=failing) == 1


def test_thresholds_are_options(capsys: pytest.CaptureFixture[str]) -> None:
    run = fake(
        klist=CommandResult(0),
        **{"voms-proxy-info": CommandResult(0, str(5 * 3600))},
        condor_q=CommandResult(0, ""),
    )
    assert pre.main(["--min-proxy-hours", "4"], run=run) == 0
    assert pre.main(["--min-proxy-hours", "6"], run=run) == 1
    assert "5.0 h left" in capsys.readouterr().out


def test_default_runner_reports_a_missing_tool_without_a_traceback() -> None:
    assert pre.run_command(["definitely-not-a-tool-xyz"]).returncode is None
