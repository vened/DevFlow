#!/usr/bin/env python3
"""Run only explicit argv. Append one observation without changing the plan."""
import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import platform
from runpy import run_path
import stat
import sys
import tempfile
import time
import uuid


HERE = Path(__file__).resolve().parent
RETRY = {"missing_evidence", "stale_evidence", "stale_run", "run_required"}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(f"Проверьте аргументы команды. {message}")


def arguments(options, command):
    parser = Parser(allow_abbrev=False, description="Записать запуск для одного C плана v3.",
                    epilog="После всех параметров укажите -- и команду с аргументами без секретов.")
    parser.add_argument("plan", type=Path, help="путь к plan.md")
    parser.add_argument("--criterion", required=True, metavar="C1")
    parser.add_argument("--input", action="append", required=True, dest="inputs", metavar="PATH",
                        help="файл или каталог от корня проекта, можно повторять")
    parser.add_argument("--scope-head", metavar="SHA256", help="сверить внешнюю контрольную сумму постановки")
    parser.add_argument("--timeout", type=float, default=300, help="лимит в секундах, по умолчанию 300")
    parser.add_argument("--tests", choices=("unittest",), help="требовать отчёт стандартного TextTestRunner")
    parser.add_argument("--json", action="store_true", help="один JSON-объект")
    args = parser.parse_args(options)
    if not command or not command[0]:
        parser.error("Нужна команда после --.")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("Нужен положительный конечный --timeout.")
    return args


def lock(stream, *, wait):
    if os.name == "posix":
        import fcntl
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError as exc:
            raise OSError("По этому плану уже идёт запуск.") from exc


def documents(path):
    result = {}
    for file in (path, path.with_name("what_done.md"), path.with_name("scope.jsonl")):
        if not stat.S_ISREG(file.lstat().st_mode):
            raise OSError(f"Нужен обычный файл {file}.")
        result[file] = file.read_bytes()
    if len(result) != 3:
        raise ValueError("Укажите отдельный файл плана.")
    return result


def append(path, original, line):
    journal = path.with_name("what_done.md")
    raw = original[journal]
    newline = b"\r\n" if raw.rpartition(b"\n")[0].endswith(b"\r") else b"\n"
    temp = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".run-", delete=False)
    staged = Path(temp.name)
    try:
        with temp:
            os.chmod(staged, stat.S_IMODE(journal.stat().st_mode) & 0o777)
            temp.write(raw)
            if raw.decode("utf-8-sig") and not raw.endswith((b"\r", b"\n")):
                temp.write(newline)
            temp.write(line.encode("utf-8") + newline)
            temp.flush()
            os.fsync(temp.fileno())
        # Serialize the compare-and-replace with scope.py, including its journal boundary.
        with path.with_name("scope.jsonl").open("rb") as stream:
            lock(stream, wait=True)
            if documents(path) != original:
                raise OSError("План, журнал или история изменились во время запуска. Повторите сверку.")
            os.replace(staged, journal)
    finally:
        staged.unlink(missing_ok=True)


def preflight(args):
    validator = run_path(str(HERE / "validate-plan.py"))
    flags = validator["arguments"]().parse_args(["--require-scope", "--", str(args.plan)])
    flags.scope_head = args.scope_head
    plan, code = validator["validate"](args.plan, False, False, flags)
    # A failed run can invalidate multiple checked criteria. Allow repairing
    # their evidence one at a time, never an invalid or unregistered scope.
    for issue in plan.issues:
        if issue["code"] not in RETRY:
            raise ValueError(issue["message"])
    if code > 1 or not plan.scope or plan.status not in ("ready", "in_progress", "done"):
        raise ValueError("Нужна действующая постановка v3 со статусом ready, in_progress или done.")
    if args.criterion not in plan.criteria:
        raise ValueError(f"В плане нет критерия {args.criterion}.")
    return plan.scope, plan.criteria[args.criterion]


def register(args, command):
    runs = run_path(str(HERE / "runs.py"))
    workspace = runs["WORKSPACE"]
    execute = run_path(str(HERE / "execute.py"))["execute"]
    path = args.plan
    if path.is_symlink() or not path.is_file():
        raise ValueError("Укажите обычный файл плана.")
    with path.open("rb") as stream:
        lock(stream, wait=False)
        original = documents(path)
        scope, link = preflight(args)
        root = workspace["root_for"](path)
        files = workspace["snapshot"](path, args.inputs)
        git = workspace["git_info"](path, args.inputs)
        if documents(path) != original:
            raise OSError("Документы изменились до запуска.")
        data = dict(run_id=uuid.uuid4().hex, criterion=args.criterion, requirement=link["requirement"],
                    phase=link["phase"], criterion_revision=scope["revision"], scope_head=scope["head"],
                    command=command, inputs=args.inputs, files=files, timeout=args.timeout, test_mode=args.tests,
                    environment=dict(system=platform.system(), python=platform.python_version(), cwd="."),
                    started_at=datetime.now(timezone.utc).isoformat(), **git)
        start = time.monotonic_ns()
        data.update(execute(command, root, args.timeout, args.tests))
        data["duration_ms"] = (time.monotonic_ns() - start) // 1_000_000
        data["inputs_changed"], data["input_error"] = runs["differences"](path, args.inputs, files)
        records = original[path.with_name("what_done.md")].decode("utf-8-sig").splitlines()
        append(path, original, runs["seal"](data, records))
        return data, runs["summary"](data)


def main(argv):
    split = argv.index("--") if "--" in argv else len(argv)
    options, command = argv[:split], argv[split + 1:]
    try:
        args = arguments(options, command)
        data, summary = register(args, command)
    except (OSError, ImportError, ValueError, OverflowError) as exc:
        message = f"Запуск не зарегистрирован. {exc}"
        if "--json" in options:
            print(json.dumps({"result": "error", "message": message}, ensure_ascii=False))
        else:
            print(message, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(data))
    else:
        print(f'{args.criterion} · v{data["criterion_revision"]} · {data["run_id"]} — {summary}')
    return 0 if data["result"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
