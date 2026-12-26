#!/usr/bin/env python3
"""Локальный бэклог DevFlow. Запись только через --add, --edit и --link-plan."""
import argparse
import json
import os
from pathlib import Path
import re
from runpy import run_path
import stat
import subprocess
import sys
import tempfile

registry = run_path(str(Path(__file__).resolve().with_name("registry.py")))
FIELDS = ("title", "source", "result", *registry["OPTIONS"], *registry["RELATIONS"])
ID = re.compile(r"[#№]?([1-9][0-9]*)")
ACTIVE = ("backlog", "ready", "in_progress")


class Usage(Exception):
    pass


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Usage(message)


def arguments(argv):
    parser = Parser(description=__doc__, allow_abbrev=False)
    seen = set()
    for token in argv:
        if token == "--":
            break
        if token.startswith("--"):
            option = token.partition("=")[0]
            if option in seen:
                raise Usage(f"Укажите {option} только один раз.")
            seen.add(option)
    parser.add_argument("path", type=Path, help="docs/backlog.md")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="проверить реестр и зависимости")
    mode.add_argument("--all", action="store_true", help="включить завершённые и отменённые")
    mode.add_argument("--available", action="store_true", help="доступны для выбора по отдельности")
    mode.add_argument("--next-id", action="store_true", help="свободный номер без резервирования")
    mode.add_argument("--show", metavar="REF", help="карточка по номеру или полному названию")
    mode.add_argument("--select", nargs="+", metavar="REF", help="проверить явный выбор без запуска")
    mode.add_argument("--add", metavar="TITLE", help="добавить задачу с --source и --result")
    mode.add_argument("--edit", metavar="ID", help="изменить поля выбранной задачи")
    mode.add_argument("--link-plan", nargs="+", metavar="ID", help="привязать созданные планы к карточкам")
    for field in FIELDS:
        parser.add_argument("--" + field, choices=registry["OPTIONS"].get(field))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    args.path = args.path.absolute()
    if args.path.name != "backlog.md" or args.path.parent.name != "docs":
        raise Usage("Укажите файл docs/backlog.md проекта.")
    changes = {name: getattr(args, name) for name in FIELDS if getattr(args, name) is not None}
    if args.add is not None:
        if args.title is not None or not args.source or not args.result:
            raise Usage("Для --add укажите название, --source и --result.")
        changes["title"] = args.add
    elif args.edit is not None:
        if not changes or not ID.fullmatch(args.edit):
            raise Usage("Для --edit нужны номер и хотя бы одно поле.")
    elif changes:
        raise Usage("Правки допустимы только при --add или --edit.")
    for key, value in changes.items():
        if not value.strip() or len(value.splitlines()) != 1 or value != value.strip():
            raise ValueError(f"{key} — нужна одна непустая строка без крайних пробелов.")
        if key in registry["RELATIONS"]:
            refs = [] if value == "-" else [ID.fullmatch(ref.strip()) for ref in value.split(",")]
            if not all(refs):
                raise ValueError(f"{key} — нужны номера через запятую или - для очистки.")
            changes[key] = [int(ref[1]) for ref in refs]
    return args, changes


def next_id(path, items):
    """Include task directories and local refs. No network or reservation."""
    root = path.parents[1]
    names = []
    folder = path.parent / "tasks"
    if folder.is_dir():
        names.extend(child.name for child in folder.iterdir() if child.is_dir())
    if (root / ".git").exists():
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_ALLOW_PROTOCOL="", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        proc = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false",
                               "-c", f"core.hooksPath={os.devnull}", "for-each-ref", "--format=%(refname)",
                               "refs/heads", "refs/remotes"], cwd=root, env=env, capture_output=True, timeout=10)
        if proc.returncode:
            raise OSError("Не удалось сверить номера веток Git.")
        names.extend(os.fsdecode(line).rsplit("/", 1)[-1] for line in proc.stdout.splitlines())
    used = [int(m[1]) for name in names if (m := re.match(r"([0-9]+)-", name))]
    return max([0, *used, *items]) + 1


def resolve(items, ref):
    number = ID.fullmatch(ref)
    if number:
        if int(number[1]) in items:
            return int(number[1])
    else:
        matches = [key for key, item in items.items() if item["title"].casefold() == ref.casefold()]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise ValueError(f"Уточните номер для «{ref}» — {numbers(matches)}.")
    raise ValueError(f"Нет задачи «{ref}».")


def numbers(ids):
    return ", ".join(f"#{n}" for n in ids)


def annotate(items):
    for item in items.values():
        item["incoming"] = []
    for n, item in items.items():
        for other in item["conflicts"]:
            items[other]["incoming"].append(n)
    for item in items.values():
        item["blocked_by"] = [n for n in item["depends"] if items[n]["status"] != "done"]
        conflicts = set(item["conflicts"]).union(item["incoming"])
        item["busy"] = sorted(n for n in conflicts if items[n]["status"] == "in_progress")
        item["action"] = None
        if not item["blocked_by"] and not item["busy"] and item["status"] in ACTIVE:
            item["action"] = "planning" if item["status"] == "backlog" else "dev"


def select(items, refs):
    ids = [resolve(items, ref) for ref in refs]
    selected = set(ids)
    if len(selected) != len(ids):
        raise ValueError("Повтор задачи в выборе.")
    for n in ids:
        item = items[n]
        if item["status"] not in ACTIVE:
            raise ValueError(f"#{n} — выбор недоступен ({item['status']}).")
        if item["blocked_by"]:
            raise ValueError(f"#{n} — сначала завершите {numbers(item['blocked_by'])}.")
        conflicts = selected.intersection(item["conflicts"] + item["incoming"]).union(item["busy"])
        if conflicts:
            raise ValueError(f"#{n} — конфликт с {numbers(sorted(conflicts))}.")
    return [items[n] for n in ids]


def save(path, before, content):
    """Never truncate the live file. Reject edits based on an outdated copy."""
    path.parent.mkdir(exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".backlog-", delete=False) as temp:
        staged = Path(temp.name)
        try:
            temp.write(content)
            temp.flush()
            os.fsync(temp.fileno())
            temp.close()
            if before is None:
                os.link(staged, path)
                return
            with registry["open_regular"](path) as current:
                if os.name == "posix":
                    import fcntl
                    fcntl.flock(current, fcntl.LOCK_EX)
                info = os.fstat(current.fileno())
                if not os.path.samestat(info, path.lstat()) or current.read() != before:
                    raise OSError("Бэклог изменился. Повторите выбор по свежей версии.")
                staged.chmod(stat.S_IMODE(info.st_mode))
                os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def change(args, fields):
    path = args.path
    before = registry["original"](path)
    text = before.decode("utf-8-sig") if before is not None else registry["HEADER"]
    sections = registry["parse"](text)
    newline = "\r\n" if "\r\n" in text else "\n"
    if args.add is not None:
        n = next_id(path, registry["load"](path, text))
        changes = {n: dict(id=n, type="feature", priority="P2", state="backlog")}
    elif args.link_plan:
        changes = {}
        for ref in args.link_plan:
            if not ID.fullmatch(ref):
                raise Usage("Для --link-plan укажите номера задач.")
            n = resolve(sections, ref)
            if n in changes or sections[n]["state"] != "backlog":
                raise ValueError(f"#{n} — укажите ожидающую планирования задачу один раз.")
            changes[n] = dict(sections[n], state="plan")
    else:
        n = int(ID.fullmatch(args.edit)[1])
        item = sections.get(n)
        if item is None:
            # Attach metadata to an existing numbered plan without rewriting it.
            index = registry["load"](path, text)
            item = dict(index[resolve(index, args.edit)], state="plan")
        changes = {n: item}
    lines = text.splitlines(keepends=True)
    updated = []
    replaced = False
    for line in lines:
        heading = registry["TITLE"].fullmatch(line.rstrip())
        if heading:
            number = int(heading[1])
            replaced = number in changes
            if replaced:
                updated.append(registry["render"]({**changes[number], **fields}).replace("\n", newline)
                               + newline * (1 if number == next(reversed(sections)) else 2))
        if not replaced:
            updated.append(line)
    updated = "".join(updated)
    for number, item in changes.items():
        if number not in sections:
            section = registry["render"]({**item, **fields}).replace("\n", newline)
            updated = updated.rstrip("\r\n") + newline * 2 + section + newline
    checked = registry["load"](path, updated)
    if any(checked.get(key) is None for key in sections):
        raise ValueError("Правка затрагивает другие задачи.")
    encoding = "utf-8-sig" if before and before.startswith(b"\xef\xbb\xbf") else "utf-8"
    save(path, before, updated.encode(encoding))
    annotate(checked)
    return [checked[key] for key in changes]


def run(args, changes):
    if changes or args.link_plan:
        return {"items": change(args, changes)}
    items = registry["load"](args.path)
    if args.next_id:
        return {"items": [], "next_id": next_id(args.path, items)}
    if args.check:
        return {"items": [], "message": f"Бэклог проверен. Задач {len(items)}."}
    annotate(items)
    if args.show is not None:
        return {"items": [items[resolve(items, args.show)]]}
    if args.select:
        return {"items": select(items, args.select)}
    rows = [items[n] for n in sorted(items)]
    if args.available:
        rows = [row for row in rows if row["action"]]
    elif not args.all:
        rows = [row for row in rows if row["status"] not in ("done", "cancelled")]
    return {"items": rows}


def display(data, args):
    if "next_id" in data:
        print(data["next_id"])
    elif not data["items"]:
        print(data.get("message", "Нет подходящих задач."))
    for item in data["items"]:
        fields = [f"#{item['id']}", item["priority"], item["status"], item["title"]]
        for field, label in (("blocked_by", "ждёт"), ("busy", "занято"), ("conflicts", "конфликт"),
                             ("incoming", "конфликт записан в")):
            if item[field]:
                fields.append(f"{label} {numbers(item[field])}")
        if args.select:
            fields.append(item["action"])
            if item["plan"]:
                fields.append(item["plan"])
        print(" · ".join(fields))
        if args.show is not None:
            print(item["source"], item["result"], sep="\n")
            if item["plan"]:
                print(item["plan"])
            for field in ("depends", "related"):
                if item[field]:
                    print(f"{field} — {numbers(item[field])}")


def main(argv):
    try:
        args, changes = arguments(argv)
        data = {"result": "valid", **run(args, changes)}
        code = 0
    except (Usage, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        code = 1 if isinstance(exc, ValueError) else 2
        data = {"result": "invalid" if code == 1 else "error", "items": [], "message": str(exc)}
    if "--json" in argv:
        print(json.dumps(data, ensure_ascii=False))
    elif code:
        print(data["message"], file=sys.stderr)
    else:
        display(data, args)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
