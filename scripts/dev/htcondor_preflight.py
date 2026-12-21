#!/usr/bin/env python3
"""Read-only checks to run before an HTCondor submit: one line each, exit 1 on any FAIL.

Usage: htcondor_preflight.py [--min-proxy-hours N] [--max-quota-percent N] [--port N] [--afs-path PATH]

Checks (OK, WARN, FAIL or N/A per line):

- ``kerberos``: ``klist -s`` finds a valid ticket;
- ``proxy``: ``voms-proxy-info -timeleft`` is above ``--min-proxy-hours`` (default 12);
- ``afs quota``: ``fs listquota`` usage is below ``--max-quota-percent`` (default 90; WARN above, FAIL at 100);
- ``scheduler port``: ``--port`` (default 8786, the Dask scheduler) is free on this node;
- ``queue``: ``condor_q`` is empty (WARN lists the jobs).

A missing tool is FAIL for Kerberos, proxy and queue (a submit cannot work without them) and
N/A for the AFS quota (the node is not on AFS). The script never submits, renews or removes anything.
"""

from __future__ import annotations

import argparse
import os
import re
import socket
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass

OK, WARN, FAIL, NA = "OK", "WARN", "FAIL", "N/A"


@dataclass(frozen=True)
class CommandResult:
    """Outcome of one command; ``returncode`` is None when the tool is not installed."""

    returncode: int | None
    stdout: str = ""


Runner = Callable[[Sequence[str]], CommandResult]


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    detail: str

    def line(self) -> str:
        return f"{self.status:<5} {self.name:<15} {self.detail}"


def run_command(command: Sequence[str]) -> CommandResult:
    """Run a command with a timeout; a missing tool gives ``returncode=None``."""
    try:
        done = subprocess.run(
            list(command), capture_output=True, text=True, timeout=30, check=False
        )
    except FileNotFoundError:
        return CommandResult(None)
    except subprocess.TimeoutExpired:
        return CommandResult(124, "")
    return CommandResult(done.returncode, done.stdout)


def check_kerberos(run: Runner) -> Check:
    result = run(["klist", "-s"])
    if result.returncode is None:
        return Check("kerberos", FAIL, "klist is not available")
    if result.returncode != 0:
        return Check("kerberos", FAIL, "no valid Kerberos ticket (run kinit)")
    return Check("kerberos", OK, "valid ticket")


def check_proxy(run: Runner, min_hours: float) -> Check:
    result = run(["voms-proxy-info", "-timeleft"])
    if result.returncode is None:
        return Check("proxy", FAIL, "voms-proxy-info is not available")
    text = result.stdout.strip()
    if result.returncode != 0 or not re.fullmatch(r"\d+", text):
        return Check("proxy", FAIL, "no valid X509 proxy (run voms-proxy-init)")
    hours = int(text) / 3600
    if hours <= 0:
        return Check("proxy", FAIL, "the X509 proxy has expired")
    if hours < min_hours:
        return Check("proxy", FAIL, f"{hours:.1f} h left, need more than {min_hours:g} h")
    return Check("proxy", OK, f"{hours:.1f} h left")


def check_afs_quota(run: Runner, path: str, max_percent: float) -> Check:
    result = run(["fs", "listquota", path])
    if result.returncode is None:
        return Check("afs quota", NA, "fs is not available (not an AFS node)")
    match = re.search(r"(\d+)%", result.stdout.partition("\n")[2]) if result.returncode == 0 else None
    if match is None:
        return Check("afs quota", FAIL, f"cannot read the quota of {path}")
    used = int(match.group(1))
    if used >= 100:
        return Check("afs quota", FAIL, f"{used}% used on {path}")
    if used >= max_percent:
        return Check("afs quota", WARN, f"{used}% used on {path}, threshold {max_percent:g}%")
    return Check("afs quota", OK, f"{used}% used on {path}")


def check_port(port: int) -> Check:
    node = socket.gethostname()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("", port))
        except OSError as error:
            return Check("scheduler port", FAIL, f"{port} is not free on {node}: {error.strerror}")
    return Check("scheduler port", OK, f"{port} is free on {node}")


def check_queue(run: Runner) -> Check:
    result = run(["condor_q", "-af", "ClusterId", "ProcId", "JobStatus"])
    if result.returncode is None:
        return Check("queue", FAIL, "condor_q is not available")
    if result.returncode != 0:
        return Check("queue", FAIL, "condor_q failed (no schedd reachable?)")
    jobs = [line.split() for line in result.stdout.splitlines() if line.strip()]
    if not jobs:
        return Check("queue", OK, "no jobs of yours in the queue")
    shown = ", ".join(f"{job[0]}.{job[1]}" for job in jobs[:5] if len(job) >= 2)
    more = f" and {len(jobs) - 5} more" if len(jobs) > 5 else ""
    return Check("queue", WARN, f"{len(jobs)} job(s) in your queue: {shown}{more}")


def run_checks(
    run: Runner,
    *,
    min_proxy_hours: float = 12,
    max_quota_percent: float = 90,
    port: int = 8786,
    afs_path: str | None = None,
) -> list[Check]:
    return [
        check_kerberos(run),
        check_proxy(run, min_proxy_hours),
        check_afs_quota(run, afs_path or os.path.expanduser("~"), max_quota_percent),
        check_port(port),
        check_queue(run),
    ]


def main(argv: Sequence[str] | None = None, *, run: Runner = run_command) -> int:
    parser = argparse.ArgumentParser(description="Read-only checks before an HTCondor submit.")
    parser.add_argument("--min-proxy-hours", type=float, default=12)
    parser.add_argument("--max-quota-percent", type=float, default=90)
    parser.add_argument("--port", type=int, default=8786)
    parser.add_argument("--afs-path", default=None, help="path whose AFS quota is checked (default: home)")
    args = parser.parse_args(argv)
    checks = run_checks(
        run,
        min_proxy_hours=args.min_proxy_hours,
        max_quota_percent=args.max_quota_percent,
        port=args.port,
        afs_path=args.afs_path,
    )
    for check in checks:
        print(check.line())
    return 1 if any(check.status == FAIL for check in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
