"""Run an explicit command and keep only output fingerprints and optional test counts."""

from collections import Counter
from contextlib import suppress
import hashlib
import os
from pathlib import Path
import re
from runpy import run_path
import signal
import subprocess
from tempfile import TemporaryFile
from typing import Optional

EVENTS = {b"failures": "F", b"errors": "E", b"skipped": "s", b"unexpected successes": "u"}
VERBOSE = {b"ok": ".", b"FAIL": "F", b"ERROR": "E", b"skipped": "s", b"unexpected success": "u"}


def _fingerprint(stream):
    digest = hashlib.sha256()
    stream.seek(0)
    size = 0
    for block in iter(lambda: stream.read(65536), b""):
        size += len(block)
        digest.update(block)
    return {"bytes": size, "sha256": digest.hexdigest()}


def _progress(stream):
    """Count the runner's event markers before tracebacks and the summary."""
    stream.seek(0)
    events = Counter()
    for line in iter(lambda: stream.readline(4096), b""):
        row = line.rstrip(b"\r\n")
        if row in (b"=" * 70, b"-" * 70):
            break
        if re.fullmatch(rb"[.FEus]+", row):
            events.update(row.decode("ascii"))
        elif row:
            # With a docstring, TextTestRunner prints the method ID on its
            # own line and puts the status after the short description.
            if re.fullmatch(rb"\S+ \([^()\r\n]+\)", row):
                row = stream.readline(4096).rstrip(b"\r\n")
            match = re.fullmatch(rb".+ \.\.\. (ok|FAIL|ERROR|unexpected success|skipped .+)", row)
            if not match:
                return None
            status = match[1]
            events[VERBOSE[b"skipped" if status.startswith(b"skipped ") else status]] += 1
    return events


def _unittest_report(stream):
    """Require one final TextTestRunner summary, even for verbose or quiet runs."""
    stream.seek(0)
    separator = False
    for line in iter(lambda: stream.readline(512), b""):
        if separator and line.startswith(b"Ran "):
            # A second report, trailing diagnostics or an oversized line is ambiguous.
            summary = line + stream.read(512)
            break
        separator = line in (b"-" * 70 + b"\n", b"-" * 70 + b"\r\n")
    else:
        return None
    if len(summary) > 512:
        return None
    match = re.fullmatch(
        rb"Ran (0|[1-9]\d*) (tests?) in \d+\.\d{3}s\n\n"
        rb"(OK|FAILED|NO TESTS RAN)(?: \(([^()\n]+)\))?\n",
        summary.replace(b"\r\n", b"\n"),
    )
    if not match:
        return None
    total, noun, status, details = match.groups()
    total = int(total)
    counts = {}
    for part in details.split(b", ") if details else ():
        key, _, value = part.partition(b"=")
        # This schema has no category for expected failures. Never count them as passes.
        if key not in EVENTS or key in counts or not re.fullmatch(rb"[1-9]\d*", value):
            return None
        counts[key] = int(value)
    if counts:
        # setUpClass and subTest can report outcomes that aren't separate test methods.
        events = _progress(stream)
        if (not events or sum(events.values()) != total
                or any(events[marker] != counts.get(key, 0) for key, marker in EVENTS.items())):
            return None
    skipped = counts.pop(b"skipped", 0)
    failed = sum(counts.values())
    passed = total - skipped - failed
    if ((total == 1) != (noun == b"test") or passed < 0
            or (status == b"FAILED") != bool(failed) or (status == b"NO TESTS RAN" and total)):
        return None
    return {"passed": passed, "failed": failed, "skipped": skipped}


def _run(argv, cwd, timeout, stdout, stderr):
    if not argv:
        return None, "spawn"
    try:
        process = subprocess.Popen(
            argv, shell=False, cwd=cwd, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
            start_new_session=os.name == "posix",
        )
    except (OSError, ValueError):
        return None, "spawn"
    with process:
        try:
            return process.wait(timeout=timeout), None
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            with suppress(ProcessLookupError):
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            return None, "interrupted" if isinstance(exc, KeyboardInterrupt) else "timeout"


def execute(argv: list[str], cwd: Path, timeout: float, tests: Optional[str], *, expected=None) -> dict:
    if tests not in (None, "unittest", "cucumber"):
        raise ValueError("Неизвестный формат отчёта.")
    if tests == "cucumber":
        if not expected:
            raise ValueError("Для Cucumber нужны связанные сценарии.")
        report = run_path(str(Path(__file__).resolve().with_name("cucumber.py")))["report"]
    counts = None
    with TemporaryFile() as stdout, TemporaryFile() as stderr:
        code, error = _run(argv, cwd, timeout, stdout, stderr)
        if error is None and tests == "unittest":
            counts = _unittest_report(stderr)
            if counts is None or (code == 0 and (not counts["passed"] or counts["failed"])):
                error = "test_report"
        result = {"exit_code": code, "error": error, "stdout": _fingerprint(stdout),
                  "stderr": _fingerprint(stderr), "tests": counts}
        if error is None and tests == "cucumber":
            try:
                result["scenarios"], result["run_passed"] = report(stdout, expected)
            except (ValueError, RecursionError, OverflowError):
                result["scenarios"] = dict.fromkeys(expected, "invalid")
                result["run_passed"] = False
        return result
