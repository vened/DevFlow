"""Read the Markdown backlog and plan headers without executing tasks or reading journals."""
import os
from pathlib import Path
import re
from runpy import run_path
import stat


HEADER = "# Бэклог"
TITLE = re.compile(r"## #([1-9][0-9]*)\. (\S.*)")
LABELS = {
    "Тип": "type", "Приоритет": "priority", "Статус": "state",
    "Источник": "source", "Результат": "result", "Зависит от": "depends",
    "Связано с": "related", "Конфликтует с": "conflicts",
}
OPTIONS = {
    "type": ("feature", "bug", "tech", "idea", "refactor"),
    "priority": ("P0", "P1", "P2", "P3"),
    "state": ("backlog", "paused", "cancelled", "plan"),
}
RELATIONS = ("depends", "related", "conflicts")


def _refs(value, line):
    fields = [token.strip() for token in value.split(",")]
    if not all(re.fullmatch(r"#[1-9][0-9]*", token) for token in fields):
        raise ValueError(f"Строка {line} — укажите связи в виде #1, #2.")
    if len(set(fields)) != len(fields):
        raise ValueError(f"Строка {line} — повтор ID в списке связей.")
    return [int(token[1:]) for token in fields]


def parse(text: str) -> dict[int, dict]:
    """Parse only the user-maintained sections. Forward references are allowed."""
    lines = text.removeprefix("\ufeff").splitlines()
    if not lines or lines[0] != HEADER:
        raise ValueError(f"На первой строке нужен заголовок «{HEADER}».")
    items = {}
    item = None
    for line, raw in enumerate(lines[1:], 2):
        row = raw.rstrip()
        if not row:
            continue
        if "<!--" in row:
            raise ValueError(f"Строка {line} — комментарии в бэклоге не поддерживаются.")
        heading = TITLE.fullmatch(row)
        if heading:
            number = int(heading[1])
            if number in items:
                raise ValueError(f"Строка {line} — повтор номера #{number}.")
            item = {"id": number, "title": heading[2], "plan": None}
            items[number] = item
            continue
        label, _, value = row.removeprefix("- ").partition(" — ")
        key = LABELS.get(label)
        value = value.strip()
        if item is None or not row.startswith("- ") or not key or not value:
            raise ValueError(f"Строка {line} — нужен заголовок «## #1. Название» или заполненное поле задачи.")
        if key in item:
            raise ValueError(f"Строка {line} — повтор поля «{label}».")
        if key in OPTIONS and value not in OPTIONS[key]:
            raise ValueError(f"Строка {line} — поле «{label}» допускает {', '.join(OPTIONS[key])}.")
        item[key] = _refs(value, line) if key in RELATIONS else value
    for number, item in items.items():
        for label, key in LABELS.items():
            if key in RELATIONS:
                item.setdefault(key, [])
            elif key not in item:
                raise ValueError(f"#{number} — отсутствует поле «{label}».")
        item["status"] = item["state"]
    return items


def render(item: dict) -> str:
    """Render one explicit section. Do not copy the effective status from a plan."""
    rows = [f"## #{item['id']}. {item['title']}"]
    for label, key in LABELS.items():
        if key in RELATIONS:
            refs = item.get(key)
            if not refs:
                continue
            value = ", ".join(f"#{number}" for number in refs)
        else:
            value = item[key]
        rows.append(f"- {label} — {value}")
    if any(len(row.splitlines()) != 1 or row != row.rstrip() for row in rows):
        raise ValueError("Для каждого поля бэклога нужна одна строка без пробелов в конце.")
    return "\n".join(rows)


def _exists(path, directory=False):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    if not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
        kind = "каталог" if directory else "обычный файл"
        raise ValueError(f"{path} — нужен {kind} без симлинка.")
    return True


def open_regular(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    stream = os.fdopen(os.open(path, flags), "rb")
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise ValueError(f"{path} — нужен обычный файл.")
    return stream


def original(path):
    _exists(path.parent, directory=True)
    if _exists(path):
        with open_regular(path) as stream:
            return stream.read()
    return None


def _summary(path, validator):
    with open_regular(path) as stream:
        lines = stream.read().decode("utf-8-sig").splitlines()
    title = None
    status = None
    in_status = False

    def unclosed(line, code, message):
        raise ValueError(f"{path}:{line} — {message}")

    first = next((row.strip() for row in lines if row.strip()), "")
    v3 = first == validator["MARKER_V3"]
    for line, text in validator["visible_lines"](lines, keep_literals=True, strict_indent=v3, on_unclosed=unclosed):
        if re.match(r"^#\s", text):
            if title is None:
                title = text[1:].strip().removeprefix("План — ").strip()
            in_status = False
        elif re.match(r"^##\s", text):
            in_status = text[2:].strip() == "Статус"
            if in_status:
                if status is not None:
                    raise ValueError(f"{path}:{line} — повтор раздела «Статус».")
                status = ""
        elif in_status:
            if status or text not in validator["STATUSES"]:
                raise ValueError(f"{path}:{line} — нужен один статус плана.")
            status = text
    if status == "" or (status is None and first.startswith("<!-- devflow:plan-")):
        raise ValueError(f"{path} — заполните раздел «## Статус».")
    return title or path.parent.name, status or "legacy"


def _plans(docs):
    folder = docs / "tasks"
    if not _exists(folder, directory=True):
        return
    validator = run_path(str(Path(__file__).resolve().parents[2] / "planning/scripts/validate-plan.py"))
    ids = set()
    for task in sorted(folder.iterdir()):
        match = re.fullmatch(r"([0-9]+)-.+", task.name)
        if not match or (not task.is_symlink() and task.is_file()):
            continue
        _exists(task, directory=True)
        number = int(match[1])
        if not number or number in ids:
            raise ValueError(f"{task} — некорректный или повторный номер #{number} в docs/tasks.")
        ids.add(number)
        path = task / "plan.md"
        if _exists(path):
            title, status = _summary(path, validator)
            yield number, path.relative_to(docs.parent).as_posix(), title, status


def _graph(items):
    for number, item in items.items():
        for key in RELATIONS:
            for other in item[key]:
                if other == number or other not in items:
                    raise ValueError(f"#{number} — неверная ссылка {key} на #{other}.")
    # Only dependencies impose an ordering. Use an explicit stack for long chains.
    done = set()
    for number in items:
        if number in done:
            continue
        visiting = {number}
        stack = [(number, iter(items[number]["depends"]))]
        while stack:
            current, refs = stack[-1]
            other = next(refs, None)
            if other is None:
                stack.pop()
                visiting.remove(current)
                done.add(current)
            elif other in visiting:
                chain = [key for key, _ in stack]
                cycle = chain[chain.index(other):] + [other]
                raise ValueError("Цикл зависимостей — " + " → ".join(f"#{key}" for key in cycle) + ".")
            elif other not in done:
                visiting.add(other)
                stack.append((other, iter(items[other]["depends"])))


def load(path: Path, text=None) -> dict[int, dict]:
    """Validate a saved index or proposed content against the plans in the same project."""
    if text is None:
        before = original(path)
        text = before.decode("utf-8-sig") if before is not None else HEADER
    else:
        _exists(path.parent, directory=True)
        _exists(path)
    items = parse(text)
    for number, plan, title, status in _plans(path.parent):
        if number not in items:
            items[number] = dict(id=number, title=title, type="tech", priority="P2", state="legacy",
                                 status=status, plan=plan, source=plan, result=title,
                                 depends=[], related=[], conflicts=[])
            continue
        item = items[number]
        if item["state"] == "plan":
            item["status"] = status
        elif item["state"] != "paused" or status == "done":
            raise ValueError(f"#{number} — статус {item['state']} несовместим с планом {plan} ({status}).")
        item["plan"] = plan
    for number, item in items.items():
        if item["state"] == "plan" and not item["plan"]:
            raise ValueError(f"#{number} — не найден соответствующий docs/tasks/{number}-*/plan.md.")
    _graph(items)
    return items
