"""One self-contained, append-only check per line of a v3 journal."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from runpy import run_path


WORKSPACE = run_path(str(Path(__file__).resolve().with_name("workspace.py")))
HEADER = re.compile(r"- Доказательство (C[1-9][0-9]*) · (R[1-9][0-9]*) · (F[1-9][0-9]*) · "
                    r"v([1-9][0-9]{0,8}) · auto — (.+)")
FIELDS = set("""
    run_id criterion requirement phase criterion_revision scope_head journal_hash
    command started_at duration_ms environment timeout test_mode commit changed
    inputs files workspace_digest inputs_changed input_error exit_code error
    stdout stderr tests result hash
""".split())


def encode(value):
    # Keep one physical line. Neither argv nor a filename may open Markdown.
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
            .replace("<", "\\u003c").replace("`", "\\u0060"))


def digest(value):
    return hashlib.sha256(encode(value).encode("ascii")).hexdigest()


def outcome(data):
    if data["exit_code"] not in (0, None):
        return "fail"
    if data["error"] or data["input_error"] or data["inputs_changed"]:
        return "blocked"
    return "pass"


def line(data):
    return ("- Доказательство {criterion} · {requirement} · {phase} · v{criterion_revision} · auto — "
            .format(**data) + encode(data))


def seal(data, records):
    data.update(journal_hash=digest(records), workspace_digest=digest(data["files"]), result=outcome(data))
    data["hash"] = digest(data)
    return line(data)


def strings(values):
    return isinstance(values, list) and all(isinstance(v, str) and "\0" not in v for v in values)


def natural(value):
    return type(value) is int and value >= 0


def valid_output(info):
    return (isinstance(info, dict) and set(info) == {"bytes", "sha256"} and natural(info["bytes"])
            and re.fullmatch("[a-f0-9]{64}", info["sha256"]))


def cucumber_counts(statuses, run_passed):
    """Count scenario IDs, including an outline only once after checking all its rows."""
    passed = sum(s == "passed" for s in statuses.values())
    skipped = sum(s in ("missing", "skipped") for s in statuses.values())
    counts = {"passed": passed, "skipped": skipped, "failed": len(statuses) - passed - skipped,
              "scenarios": statuses}
    if run_passed is not None:
        counts["run_passed"] = run_passed
    return counts


def valid_result(data):
    code, error, counts = data["exit_code"], data["error"], data["tests"]
    if data["test_mode"] not in (None, "unittest", "cucumber"):
        return False
    if code is None:
        return error in ("timeout", "spawn", "interrupted") and counts is None
    if type(code) is not int:
        return False
    if data["test_mode"] is None:
        return counts is None and error is None
    if data["test_mode"] == "cucumber":
        statuses = counts.get("scenarios") if isinstance(counts, dict) else None
        allowed = {"passed", "missing", "skipped", "undefined", "pending", "ambiguous", "failed", "invalid"}
        if (not isinstance(statuses, dict) or not statuses or not all(s in allowed for s in statuses.values())
                or not all(natural(counts.get(k)) for k in ("passed", "failed", "skipped"))
                or ("run_passed" in counts and type(counts["run_passed"]) is not bool)
                or counts != cucumber_counts(statuses, counts.get("run_passed"))):
            return False
        # Early reports did not record the overall outcome. Keep them readable,
        # but check_evidence requires a new run before acceptance.
        bad = code == 0 and (counts.get("run_passed") is False or counts["passed"] != len(statuses))
        return error == ("test_report" if bad else None)
    if counts is None:
        return error == "test_report"
    if (not isinstance(counts, dict) or set(counts) != {"passed", "failed", "skipped"}
            or not all(natural(n) for n in counts.values())):
        return False
    bad = code == 0 and (not counts["passed"] or counts["failed"])
    return error == ("test_report" if bad else None)


def parse(text, history, number, seen):
    """Check the envelope, payload and both history anchors, even for obsolete runs."""
    match = HEADER.fullmatch(text)
    if not match or not history:
        raise ValueError("Нет заголовка или истории постановки.")
    cid, rid, fid, revision, raw = match.groups()
    version = int(revision)
    data = json.loads(raw)
    if (not isinstance(data, dict) or set(data) != FIELDS or line(data) != text
            or data["hash"] != digest({k: v for k, v in data.items() if k != "hash"})
            or not re.fullmatch("[a-f0-9]{32}", data["run_id"]) or data["run_id"] in seen
            or data["journal_hash"] != digest(history.records[:number - 1])):
        raise ValueError("Повреждённая или повторная запись.")
    if (type(data["criterion_revision"]) is not int or version > len(history.entries)
            or history.entries[version - 1]["hash"] != data["scope_head"]
            or cid not in history.entries[version - 1]["items"] or history.pairs.get(cid) != (rid, fid)):
        raise ValueError("Чужая версия или критерий.")
    env, files = data["environment"], data["files"]
    if (datetime.fromisoformat(data["started_at"]).tzinfo is None or not natural(data["duration_ms"])
            or type(data["timeout"]) not in (int, float) or data["timeout"] <= 0
            or not isinstance(env, dict) or set(env) != {"system", "python", "cwd"}
            or env["cwd"] != "." or not all(isinstance(v, str) and v for v in env.values())
            or (data["commit"] is not None and not re.fullmatch("[0-9a-f]{40}(?:[0-9a-f]{24})?", data["commit"]))
            or not all(strings(data[k]) for k in ("changed", "inputs_changed", "inputs", "command"))
            or not data["command"] or not data["command"][0] or not data["inputs"]
            or not isinstance(files, dict) or not files or data["workspace_digest"] != digest(files)
            or not all(re.fullmatch("[a-f0-9]{64}", value) for value in files.values())
            or type(data["input_error"]) is not bool or not valid_result(data)
            or not all(valid_output(data[key]) for key in ("stdout", "stderr"))
            or data["result"] != outcome(data)):
        raise ValueError("Некорректные данные запуска.")
    item = history.entries[version - 1]["items"][cid]
    if bool(item.get("cucumber")) != (data["test_mode"] == "cucumber"):
        raise ValueError("Формат проверки не совпадает с постановкой.")
    if item.get("cucumber"):
        if (not set(item["cucumber"]).issubset(data["inputs"]) or "docs/behavior/cucumber.json" not in files
                or (data["tests"] is not None and data["tests"]["scenarios"].keys() != item["scenarios"].keys())):
            raise ValueError("Подключение или состав сценариев изменены.")
    seen.add(data["run_id"])
    return data


def differences(plan, inputs, files):
    try:
        current = WORKSPACE["snapshot"](plan, inputs)
    except (OSError, ValueError, OverflowError) as exc:
        # A failed read stops the scan. Identify that file, without claiming
        # that every other input in the selection was also unavailable.
        if isinstance(exc, OSError) and exc.filename:
            root = WORKSPACE["root_for"](plan)
            path = Path(exc.filename)
            if path.is_relative_to(root):
                return [path.relative_to(root).as_posix()], True
        return sorted(inputs), True
    return sorted(name for name in files.keys() | current.keys() if files.get(name) != current.get(name)), False


def summary(data):
    counts = data["tests"]
    details = [data["result"], f'код {data["exit_code"]}' if data["exit_code"] is not None else "нет кода"]
    if counts:
        details.append("прошло {passed}, не прошло {failed}, пропущено {skipped}".format(**counts))
        if "scenarios" in counts:
            if not counts.get("run_passed"):
                details.append("общий запуск Cucumber не подтверждён")
            details.extend(f"{sid}={status}" for sid, status in counts["scenarios"].items())
    if data["error"]:
        details.append(data["error"])
    if data["inputs_changed"]:
        details.append(("не удалось сверить " if data["input_error"] else "изменены ") + encode(data["inputs_changed"]))
    return ", ".join(details)
