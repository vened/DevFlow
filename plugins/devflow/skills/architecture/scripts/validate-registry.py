#!/usr/bin/env python3
"""Проверяет README.md и соседние карточки NNNN-slug.md без изменения файлов."""

import argparse
from pathlib import Path
import re
import sys


CARD = re.compile(r"[0-9]{4}-[^/\s()#?]+\.md")
STATES = {"proposed", "accepted", "rejected", "superseded"}
STATUS = re.compile(r"^- Статус —\s+(.+)$|^\*\*([^*]+)\*\*\s*·")
ROW = re.compile(r"^\s*\|\s*\[([0-9]{4})\.\s+[^\]]+\]\(([^)]+)\)\s*\|\s*([^|]*)")
LINK = re.compile(rf"\]\((?:\./)?({CARD.pattern})(?:[?#][^)]*)?\)")
TOKEN = re.compile(r"<!--|(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")


def read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path} — требуется обычный файл")
    return path.read_text(encoding="utf-8-sig")


def visible_rows(source, body, errors):
    """Keep source lines for diagnostics. Examples cannot supply live ADR data."""
    rows = []
    fence = None
    comment = None
    for number, line in enumerate(body.splitlines(), 1):
        if fence:
            if fence.fullmatch(line):
                fence = None
            continue
        if not comment:
            if line.expandtabs(4).startswith("    "):
                continue
            # A backtick fence cannot contain another backtick in its info string.
            opening = re.match(r"^ {0,3}(~{3,}|`{3,}(?=[^`]*$))", line)
            if opening:
                run = opening[1]
                fence = re.compile(r" {0,3}%s{%d,}\s*" % (run[0], len(run)))
                fence_start = number
                continue
        parts = []
        pos = 0
        while pos < len(line):
            if comment:
                end = line.find("-->", pos)
                if end < 0:
                    break
                comment = None
                pos = end + 3
                continue
            token = TOKEN.search(line, pos)
            if not token:
                parts.append(line[pos:])
                break
            parts.append(line[pos:token.start()])
            pos = token.end()
            if token[0] == "<!--":
                comment = number
            else:
                # The registry template wraps the status value in backticks.
                literal = token[0].strip("`")
                parts.append(literal if literal in STATES else "…")
        text = "".join(parts).strip()
        if text:
            rows.append((number, text))
    if comment:
        errors.append(f"{source}:{comment} — не закрыт комментарий")
    if fence:
        errors.append(f"{source}:{fence_start} — не закрыт блок кода")
    return rows


def validate(folder):
    errors = []
    index = visible_rows("README.md", read(folder / "README.md"), errors)
    cards = {}
    numbers = {}
    states = {}
    for path in sorted(folder.iterdir()):
        name = path.name
        if not CARD.fullmatch(name):
            continue
        number = name[:4]
        if number in numbers:
            errors.append(f"{name} — номер {number} уже занят файлом {numbers[number]}")
        numbers[number] = name
        body = read(path)
        cards[name] = visible_rows(name, body, errors)
        if not re.match(rf"# ADR-{number}\. \S", body):
            errors.append(f"{name} — ожидается заголовок «# ADR-{number}. Заголовок»")
        first = None
        for line_no, line in cards[name]:
            status = STATUS.match(line)
            if not status:
                continue
            if first:
                errors.append(f"{name}:{line_no} — повторный статус решения, первый на строке {first}")
                continue
            first = line_no
            value = status[1] or status[2]
            if value not in STATES:
                errors.append(f"{name}:{line_no} — неизвестный статус «{value}»")
            states[name] = value
        if name not in states:
            errors.append(f"{name} — не найден статус решения")
    if not cards:
        errors.append(f"{folder} — нет карточек NNNN-slug.md")

    indexed = set()
    seen = set()
    for line_no, line in index:
        row = ROW.match(line)
        if not row:
            continue
        number, target, status = row.groups()
        where = f"README.md:{line_no}"
        if number in seen:
            errors.append(f"{where} — повторная строка для номера {number}")
        seen.add(number)
        name = target.removeprefix("./").split("#", 1)[0]
        if not CARD.fullmatch(name) or name[:4] != number:
            errors.append(f"{where} — для {number} ожидается ссылка на {number}-slug.md")
        indexed.add(name)
        value = status.strip()
        if value not in STATES:
            errors.append(f"{where} — неизвестный статус «{value}»")
        elif name in states and states[name] != value:
            errors.append(f"{where} — указан {value}, в {name} стоит {states[name]}")

    for name in sorted(cards.keys() - indexed):
        errors.append(f"{name} — нет строки в таблице README.md")
    for source, rows in {"README.md": index, **cards}.items():
        for line_no, line in rows:
            for name in LINK.findall(line):
                if name not in cards:
                    errors.append(f"{source}:{line_no} — ссылка на отсутствующую запись {name}")
    return errors, len(cards)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, metavar="PATH_TO_ADR_DIR")
    args = parser.parse_args()
    try:
        errors, count = validate(args.folder)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if errors:
        print(*errors, sep="\n", file=sys.stderr)
        return 1
    print(f"Проверено записей ADR — {count}. Ошибок не найдено.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
