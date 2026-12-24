#!/usr/bin/env python3
"""Проверяет README.md и соседние карточки NNNN-slug.md без изменения файлов."""

import argparse
from pathlib import Path
import re
import sys


CARD = re.compile(r"[0-9]{4}-[^/\s()#?]+\.md")
STATES = {"proposed", "accepted", "rejected", "superseded"}
STATUS = re.compile(r"^- Статус — (\S+)[ \t]*$|^\*\*([^*]+)\*\*\s*·", re.M)
ROW = re.compile(r"^\s*\|\s*\[([0-9]{4})\.\s+[^\]]+\]\(([^)]+)\)\s*\|\s*([^|]*)")
LINK = re.compile(rf"\]\((?:\./)?({CARD.pattern})(?:[?#][^)]*)?\)")


def read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path} — требуется обычный файл")
    return path.read_text(encoding="utf-8-sig")


def validate(folder):
    index = read(folder / "README.md")
    errors = []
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
        cards[name] = body
        if not re.match(rf"# ADR-{number}\. \S", body):
            errors.append(f"{name} — ожидается заголовок «# ADR-{number}. Заголовок»")
        status = STATUS.search(body)
        if not status:
            errors.append(f"{name} — не найден статус решения")
        else:
            value = status.group(1) or status.group(2)
            if value not in STATES:
                errors.append(f"{name} — неизвестный статус «{value}»")
            states[name] = value
    if not cards:
        errors.append(f"{folder} — нет карточек NNNN-slug.md")

    indexed = set()
    seen = set()
    for line_no, line in enumerate(index.splitlines(), 1):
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
        value = status.strip().strip("`")
        if value not in STATES:
            errors.append(f"{where} — неизвестный статус «{value}»")
        elif name in states and states[name] != value:
            errors.append(f"{where} — указан {value}, в {name} стоит {states[name]}")

    for name in sorted(cards.keys() - indexed):
        errors.append(f"{name} — нет строки в таблице README.md")
    for source, body in {"README.md": index, **cards}.items():
        for line_no, line in enumerate(body.splitlines(), 1):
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
