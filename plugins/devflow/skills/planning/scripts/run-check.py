#!/usr/bin/env python3
"""Run explicit argv once. Atomically append one observation per selected criterion."""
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
    parser = Parser(allow_abbrev=False, description="Записать запуск для критериев плана v3.",
                    epilog="После всех параметров укажите -- и команду с аргументами без секретов.")
    parser.add_argument("plan", type=Path, help="путь к plan.md")
    parser.add_argument("--criterion", action="append", required=True, metavar="C1",
                        help="можно повторять для общей команды Cucumber")
    parser.add_argument("--input", action="append", default=[], dest="inputs", metavar="PATH",
                        help="файл или каталог от корня проекта, можно повторять")
    parser.add_argument("--scope-head", metavar="SHA256", help="сверить внешнюю контрольную сумму постановки")
    parser.add_argument("--timeout", type=float, default=300, help="лимит в секундах, по умолчанию 300")
    parser.add_argument("--tests", choices=("unittest", "cucumber"),
                        help="отчёт TextTestRunner в stderr или Cucumber Messages в stdout")
    parser.add_argument("--json", action="store_true", help="один JSON-объект")
    args = parser.parse_args(options)
    if not command or not command[0]:
        parser.error("Нужна команда после --.")
    if len(set(args.criterion)) != len(args.criterion):
        parser.error("Критерии не должны повторяться.")
    if args.tests != "cucumber" and (len(args.criterion) != 1 or not args.inputs):
        parser.error("Укажите один --criterion и хотя бы один --input.")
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


def append(path, original, lines):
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
            for line in lines:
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
    for cid in args.criterion:
        if cid not in plan.criteria:
            raise ValueError(f"В плане нет критерия {cid}.")
        if bool(plan.criteria[cid].get("cucumber")) != (args.tests == "cucumber"):
            raise ValueError(f"{cid} — режим --tests cucumber обязателен только для подключённых критериев.")
    return plan


def cucumber_inputs(plan, criteria, inputs):
    expected = {}
    for cid in criteria:
        for sid in plan.criteria[cid]["scenarios"]:
            item = plan.scenarios[sid]
            expected[sid] = dict(uri="docs/behavior/" + item["file"], source=plan.sources[item["file"]],
                                 lines=item["lines"], steps=item["steps"])
    paths = ["docs/behavior/cucumber.json", *plan.cucumber_inputs,
             *(item["uri"] for item in expected.values()), *inputs]
    return expected, list(dict.fromkeys(paths))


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
        plan = preflight(args)
        scope = plan.scope
        root = workspace["root_for"](path)
        expected = None
        if args.tests == "cucumber":
            expected, args.inputs = cucumber_inputs(plan, args.criterion, args.inputs)
        files = workspace["snapshot"](path, args.inputs)
        git = workspace["git_info"](path, args.inputs)
        if expected and any((root / item["uri"]).read_text(encoding="utf-8-sig") != item["source"]
                            for item in expected.values()):
            raise OSError("Сценарии изменились до запуска.")
        if documents(path) != original:
            raise OSError("Документы изменились до запуска.")
        common = dict(criterion_revision=scope["revision"], scope_head=scope["head"],
                      command=command, inputs=args.inputs, files=files, timeout=args.timeout, test_mode=args.tests,
                      environment=dict(system=platform.system(), python=platform.python_version(), cwd="."),
                      started_at=datetime.now(timezone.utc).isoformat(), **git)
        start = time.monotonic_ns()
        common.update(execute(command, root, args.timeout, args.tests, expected=expected))
        common["duration_ms"] = (time.monotonic_ns() - start) // 1_000_000
        common["inputs_changed"], common["input_error"] = runs["differences"](path, args.inputs, files)
        statuses = common.pop("scenarios", None)
        run_passed = common.pop("run_passed", None)
        records = original[path.with_name("what_done.md")].decode("utf-8-sig").splitlines()
        observations = []
        for cid in args.criterion:
            link = plan.criteria[cid]
            data = dict(common, run_id=uuid.uuid4().hex, criterion=cid, requirement=link["requirement"],
                        phase=link["phase"])
            if statuses is not None:
                selected = {sid: statuses[sid] for sid in link["scenarios"]}
                data["tests"] = runs["cucumber_counts"](selected, run_passed)
                if data["exit_code"] == 0 and (not run_passed or data["tests"]["passed"] != len(selected)):
                    data["error"] = "test_report"
            records.append(runs["seal"](data, records))
            observations.append(data)
        append(path, original, records[-len(observations):])
        return observations


def main(argv):
    split = argv.index("--") if "--" in argv else len(argv)
    options, command = argv[:split], argv[split + 1:]
    try:
        args = arguments(options, command)
        observations = register(args, command)
    except (OSError, ImportError, ValueError, OverflowError) as exc:
        message = f"Запуск не зарегистрирован. {exc}"
        if "--json" in options:
            print(json.dumps({"result": "error", "message": message}, ensure_ascii=False))
        else:
            print(message, file=sys.stderr)
        return 2
    success = all(d["result"] == "pass" for d in observations)
    if args.json:
        print(json.dumps(observations[0] if len(observations) == 1 else
                         {"result": "pass" if success else "fail", "runs": observations}))
    else:
        summary = run_path(str(HERE / "runs.py"))["summary"]
        for data in observations:
            print(f'{data["criterion"]} · v{data["criterion_revision"]} · {data["run_id"]} — {summary(data)}')
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
