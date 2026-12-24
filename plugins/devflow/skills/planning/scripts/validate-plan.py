#!/usr/bin/env python3
"""Read-only validator for the DevFlow plan-v1 and plan-v2 Markdown convention (Python 3.9+)."""

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import sys
from typing import Optional


MARKER = "<!-- devflow:plan-v1 -->"
MARKER_V2 = "<!-- devflow:plan-v2 -->"
CID = r"C[1-9][0-9]*"
STATUSES = ("draft", "ready", "in_progress", "blocked", "done")
RID = r"R[1-9][0-9]*"
FID = r"F[1-9][0-9]*"
FIELDS = ("Основание", "Зависимости", "Работа", "Критерий готовности", "Обязательная проверка")
CHECK = re.compile(r"- \[([ xX])\]\s+(.*)")
EMPTY = re.compile(r"(?:todo|tbd)\.?", re.I)
# Labels left behind when an author removes prompts from the template.
LABEL = re.compile(r"^(?:- )?(?:План|Входит|Не входит|Тип|Обязательная)\s+—\s*")
PROMPT = re.compile(r"(?<!\w)<(?:[^\W\d_][^<>]*|\.{3}|…)>")
# Mask inline literals before treating a comment opener as Markdown.
INLINE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)|<https?://[^<>\s]+>|<!--")


def mask_literals(text):
    """Hide separators and parameters inside inline code without moving offsets."""
    return INLINE.sub(lambda match: "_" * len(match[0]), text)


def plain_label(text):
    return re.sub(r"^[\W_]+|[\W_]+$", "", text)


def visible_lines(lines, *, keep_literals=False):
    """Keep original positions. Samples inside code fences and comments are inert."""
    fence = None
    comment = False
    for number, line in enumerate(lines, 1):
        if fence:
            if fence.fullmatch(line):
                fence = None
            continue
        if not comment:
            if line.expandtabs(4).startswith("    "):
                continue
            opening = re.match(r"^ {0,3}(~{3,}|`{3,})", line)
            if opening:
                run = opening[1]
                fence = re.compile(r" {0,3}%s{%d,}\s*" % (run[0], len(run)))
                continue
        parts = []
        pos = 0
        while pos < len(line):
            if comment:
                end = line.find("-->", pos)
                if end < 0:
                    break
                comment = False
                pos = end + 3
                continue
            token = INLINE.search(line, pos)
            if not token:
                parts.append(line[pos:])
                break
            parts.append(line[pos:token.start()])
            pos = token.end()
            if token[0] == "<!--":
                comment = True
            else:
                parts.append(token[0] if keep_literals else "код")
        text = "".join(parts).strip()
        if text:
            yield number, text


@dataclass
class Phase:
    line: int
    fields: dict = field(default_factory=dict)
    checked: Optional[bool] = None
    checkbox_line: int = 0
    requirements: list = field(default_factory=list)
    dependencies: list = field(default_factory=list)


class Plan:
    def __init__(self, path=None):
        self.path = path
        self.v2 = False
        self.require_complete = False
        self.criteria = {}
        self.issues = []
        self.status = None
        self.requirements = {}
        self.phases = {}
        self.links = []
        self.sections = {}
        self.title = None

    def issue(self, line, code, message, *, path=None):
        source = path or self.path
        self.issues.append({"path": str(source) if source else None,
                            "line": line, "code": code, "message": message})

    def coverage(self):
        if not self.v2:
            return None
        checked = [item for item in self.links if item["checked"]]
        confirmed = sum(1 for item in checked if item["evidence"] and item["evidence"]["status"] == "pass")
        return {"total": len(self.links), "checked": len(checked), "confirmed": confirmed}

    def content(self, line, text, label):
        value = plain_label(LABEL.sub("", text.strip()))
        if not value or EMPTY.fullmatch(value):
            self.issue(line, "empty", f"{label} — заполните поле вместо подсказки.")
            return False
        return True

    def read(self, lines):
        section = None
        active = None
        for line, text in visible_lines(lines, keep_literals=self.v2):
            acceptance = section in ("Критерии приёмки", "Требования и приёмка")
            if self.v2 and not acceptance and re.match(r"- \[[ xX]\]\s+C\d+\s*·", text):
                self.issue(line, "criterion", "Перенесите критерий C · R · F в раздел приёмки.")
            checklists = self.v2 and (acceptance or section in ("Фазы", "Финальные проверки"))
            if checklists and re.match(r"^(?:\d+[.)]\s*|[-*+]\s+)?\[[ xX]\]", text) and not CHECK.fullmatch(text):
                self.issue(line, "checkbox", "Используйте ненумерованный пункт «- [ ] текст».")
            outside = mask_literals(text)
            if checklists and re.search(r"(?:[-*+]|\d+[.)])\s+\[[ xX]\]", outside[1:]):
                self.issue(line, "checkbox", "Каждый пункт с флажком должен начинаться с новой строки.")
            if PROMPT.search(outside):
                self.issue(line, "placeholder", "Замените подсказку шаблона или удалите необязательное поле.")
            if re.match(r"^#\s", text):
                if self.title:
                    self.issue(line, "duplicate", "Оставьте один заголовок плана.")
                self.title = line
                self.content(line, text[1:], "Название плана")
                section = active = None
            elif re.match(r"^##\s", text):
                section = text[2:].strip().replace("приемк", "приёмк")
                active = None
                if section in self.sections:
                    self.issue(line, "duplicate", f"Раздел «{section}» уже есть на строке {self.sections[section][0]}.")
                self.sections.setdefault(section, (line, []))
            elif section == "Фазы" and text.startswith("### "):
                match = re.fullmatch(rf"### ({FID})\.\s*(.*)", text)
                active = None
                if not match:
                    self.issue(line, "phase", "Ожидается заголовок «### F1. Название фазы».")
                    continue
                fid, title = match.groups()
                if fid in self.phases:
                    self.issue(line, "duplicate", f"Фаза {fid} уже объявлена на строке {self.phases[fid].line}.")
                    continue
                self.content(line, title, fid)
                active = fid
                self.phases[fid] = Phase(line)
            elif section == "Фазы":
                if active:
                    self.phase_row(active, line, text)
                else:
                    self.issue(line, "phase", "Укажите заголовок фазы перед её полями.")
            elif section:
                self.sections[section][1].append((line, text))

    def phase_row(self, fid, line, text):
        phase = self.phases[fid]
        check = CHECK.fullmatch(text)
        if check:
            if not re.fullmatch(rf"{fid} выполнена\.?", check[2]):
                self.issue(line, "checkbox", f"Ожидается «- [ ] {fid} выполнена.»")
            elif phase.checked is not None:
                self.issue(line, "duplicate", f"Повторный флажок {fid}.")
            else:
                phase.checked = check[1] != " "
                phase.checkbox_line = line
            return
        if not text.startswith("- "):
            return
        name, _, value = text[2:].partition("—")
        name, value = name.strip(), value.strip()
        if name not in FIELDS:
            return
        if name in phase.fields:
            self.issue(line, "duplicate", f"{fid} — поле «{name}» указано дважды.")
            return
        phase.fields[name] = line
        if not self.content(line, value, f"{fid}, {name}"):
            return
        if name == "Основание":
            phase.requirements = self.ids(line, value, RID, "R1, R2")
        if name == "Зависимости" and value.lower().rstrip(".") != "нет":
            phase.dependencies = self.ids(line, value, FID, "F1, F2 или «нет»")

    def ids(self, line, text, pattern, example):
        values = [token.strip() for token in text.removesuffix(".").split(",")]
        if not all(re.fullmatch(pattern, item) for item in values):
            self.issue(line, "ids", f"Ожидаются идентификаторы вида {example}.")
            return []
        if len(set(values)) != len(values):
            self.issue(line, "duplicate", f"Повтор идентификатора в списке {text}.")
        return list(dict.fromkeys(values))

    def section(self, name):
        if name not in self.sections:
            self.issue(1, "section", f"Добавьте раздел «## {name}».")
            return []
        line, rows = self.sections[name]
        if not rows:
            self.issue(line, "empty", f"Заполните раздел «{name}».")
        return rows

    def requirement(self, line, rid, body):
        if rid in self.requirements:
            self.issue(line, "duplicate", f"{rid} уже объявлено на строке {self.requirements[rid]}.")
        else:
            self.requirements[rid] = line
        self.content(line, body, rid)

    def check_done(self, line, checked, label):
        if (self.status == "done" or self.require_complete) and not checked:
            self.issue(line, "unfinished", f"Остался открытым пункт «{label}».")

    def acceptance(self, combined):
        name = "Требования и приёмка" if combined else "Критерии приёмки"
        prefix = rf"(?P<criterion>{CID})\s*·\s*" if self.v2 else ""
        pattern = re.compile(
            rf"- \[(?P<mark>[ xX])\] {prefix}(?P<rid>{RID})\s*·\s*(?P<fid>{FID})\s*—\s*(?P<body>.*)"
        )
        for line, text in self.section(name):
            match = pattern.fullmatch(text)
            if not match:
                if text.startswith(("-", "*", "+")) or re.match(r"(?:\[.\]\s*)?[CR][0-9]", text):
                    ids = "C1 · R1 · F1" if self.v2 else "R1 · F1"
                    self.issue(line, "criterion", f"Используйте «- [ ] {ids} — критерий и проверка».")
                continue
            rid, fid, body = match["rid"], match["fid"], match["body"]
            if combined:
                self.requirement(line, rid, body)
            else:
                self.content(line, body, f"Приёмка {rid} · {fid}")
            link = {"requirement": rid, "phase": fid, "line": line, "checked": match["mark"] != " "}
            if self.v2:
                cid = match["criterion"]
                link.update(criterion=cid, evidence=None)
                if cid in self.criteria:
                    prior = self.criteria[cid]["line"]
                    self.issue(line, "duplicate", f"Критерий {cid} уже объявлен на строке {prior}.")
                else:
                    self.criteria[cid] = link
            self.links.append(link)
            label = f"{rid} · {fid}"
            self.check_done(line, link["checked"], f"{link['criterion']} · {label}" if self.v2 else label)
        if not self.links:
            self.issue(self.sections.get(name, (1,))[0], "criterion", "Нет критериев приёмки R · F.")

    def structure(self):
        if not self.title:
            self.issue(1, "title", "Добавьте заголовок «# План — название».")
        status = self.section("Статус")
        if status:
            self.status = status[0][1]
            if len(status) != 1 or self.status not in STATUSES:
                self.issue(status[0][0], "status", "Укажите один статус из " + ", ".join(STATUSES) + ".")
        for line, text in self.section("Цель и границы"):
            self.content(line, text, "Цель и границы")
        combined = "Требования и приёмка" in self.sections
        if combined:
            if "Требования" in self.sections or "Критерии приёмки" in self.sections:
                self.issue(self.sections["Требования и приёмка"][0], "section",
                           "Выберите либо совмещённую, либо раздельную форму приёмки.")
        else:
            for line, text in self.section("Требования"):
                match = re.fullmatch(rf"- ({RID})\s*—\s*(.*)", text)
                if match:
                    self.requirement(line, *match.groups())
                elif text.startswith(("-", "*", "+")) or re.match(r"R[0-9]", text):
                    self.issue(line, "requirement", "Используйте «- R1 — текст требования».")
        self.acceptance(combined)
        if not self.requirements:
            self.issue(1, "requirement", "Не найдено ни одного требования R.")
        if not self.phases:
            self.issue(self.sections.get("Фазы", (1,))[0], "phase", "В разделе «## Фазы» нужна хотя бы одна фаза.")
        final = self.section("Финальные проверки")
        count = 0
        for line, text in final:
            check = CHECK.fullmatch(text)
            if check:
                self.content(line, check[2], "Финальная проверка")
                self.check_done(line, check[1] != " ", "Финальная проверка")
                count += 1
            elif text.startswith(("-", "*", "+")) and not text.startswith("- Дополнительная —"):
                self.issue(line, "checkbox", "Для обязательной финальной проверки нужен флажок.")
        if not count:
            self.issue(self.sections.get("Финальные проверки", (1,))[0], "final", "Добавьте финальную проверку с флажком.")

    def relations(self):
        declared = {}
        used = set()
        for fid, phase in self.phases.items():
            if phase.checked is None:
                self.issue(phase.line, "checkbox", f"Добавьте флажок выполнения {fid}.")
            else:
                self.check_done(phase.checkbox_line, phase.checked, fid)
            for name in FIELDS:
                if name not in phase.fields:
                    self.issue(phase.line, "field", f"{fid} — добавьте поле «{name}».")
            for rid in phase.requirements:
                line = phase.fields["Основание"]
                if rid not in self.requirements:
                    self.issue(line, "unknown", f"{fid} ссылается на необъявленное требование {rid}.")
                else:
                    declared[rid, fid] = line
                    used.add(rid)
            for dep in phase.dependencies:
                line = phase.fields["Зависимости"]
                if dep not in self.phases:
                    self.issue(line, "unknown", f"{fid} зависит от неизвестной фазы {dep}.")
                elif phase.checked and not self.phases[dep].checked:
                    self.issue(line, "unfinished", f"Закрыта {fid}, но зависимость {dep} ещё открыта.")
        for rid, line in self.requirements.items():
            if rid not in used:
                self.issue(line, "orphan", f"{rid} не указано в основании ни одной фазы.")
        covered = set()
        for link in self.links:
            rid, fid, line = link["requirement"], link["phase"], link["line"]
            if rid not in self.requirements:
                self.issue(line, "unknown", f"В приёмке неизвестное требование {rid}.")
            if fid not in self.phases:
                self.issue(line, "unknown", f"В приёмке неизвестная фаза {fid}.")
            elif rid in self.requirements and (rid, fid) not in declared:
                self.issue(line, "mismatch", f"{rid} отсутствует в основании фазы {fid}.")
            else:
                covered.add((rid, fid))
                if self.status != "done" and self.phases[fid].checked and not link["checked"]:
                    self.issue(line, "unfinished", f"Фаза {fid} закрыта, а приёмка {rid} открыта.")
        for pair, line in declared.items():
            if pair not in covered:
                self.issue(line, "uncovered", f"Нет критерия приёмки для {pair[0]} · {pair[1]}.")

    def cycles(self):
        # Iterative depth-first traversal also handles plans deeper than Python's call stack.
        visited = set()
        for start in self.phases:
            if start in visited:
                continue
            stack = [(start, iter(self.phases[start].dependencies))]
            active = {start: 0}
            while stack:
                fid, children = stack[-1]
                dep = next(children, None)
                if dep is None:
                    visited.add(fid)
                    active.pop(fid)
                    stack.pop()
                elif dep in active:
                    path = [node for node, _ in stack[active[dep]:]] + [dep]
                    self.issue(self.phases[fid].fields["Зависимости"], "cycle",
                               "Цикл зависимостей " + " → ".join(path) + ".")
                elif dep in self.phases and dep not in visited:
                    active[dep] = len(stack)
                    stack.append((dep, iter(self.phases[dep].dependencies)))


RECORD = re.compile(
    rf"- Доказательство ({CID})\s*·\s*({RID})\s*·\s*({FID})\s*·\s*"
    r"(pass|fail|blocked|revoked)\s+—\s+(.+)"
)
RECORD_START = re.compile(r"^(?:(?:[-*+]|\d+[.)])\s*)?Доказательство\s+(?:[CС]\s*\d|[^·]*·)", re.I)
JOINED = re.compile(r"-\s*Доказательство\s+[CС]\d+\s*·", re.I)
GENERIC = re.compile(r"(?:todo|tbd|ok|ок|pass|готово|успех|проверено|всё работает|все работает)[.!]?", re.I)


def substantive(value):
    """Reject blank fields, leftover prompts and bare assertions."""
    clean = plain_label(value)
    return bool(clean and not GENERIC.fullmatch(clean) and not PROMPT.search(mask_literals(value)))


def read_evidence(plan, journal, lines):
    # A later attempt supersedes an earlier one, even when it fails.
    for number, text in visible_lines(lines, keep_literals=True):
        if not RECORD_START.match(text):
            continue
        row = RECORD.fullmatch(text)
        if not row:
            plan.issue(number, "evidence_format",
                       "Нужна запись «- Доказательство C1 · R1 · F1 · pass — проверка → результат».",
                       path=journal)
            continue
        cid, rid, fid, status, body = row.groups()
        link = plan.criteria.get(cid)
        if link is None:
            plan.issue(number, "unknown", f"В плане нет критерия {cid}.", path=journal)
            continue
        link["evidence"] = None
        if (rid, fid) != (link["requirement"], link["phase"]):
            plan.issue(number, "evidence_mismatch",
                       f"Для {cid} в плане указана пара {link['requirement']} · {link['phase']}, "
                       f"получена {rid} · {fid}.", path=journal)
            continue
        outside = mask_literals(body)
        if JOINED.search(outside):
            plan.issue(number, "evidence_format", f"{cid} — каждая попытка должна быть на новой строке.",
                       path=journal)
            continue
        separator = outside.find(" → ")
        check, result = body[:separator], body[separator + 3:]
        if separator < 0 or not substantive(check) or not substantive(result):
            plan.issue(number, "evidence_content",
                       f"{cid} — укажите конкретную проверку и наблюдаемый результат через « → ».",
                       path=journal)
            continue
        link["evidence"] = {"line": number, "status": status, "check": check.strip(), "result": result.strip()}

    for link in plan.links:
        if not link["checked"]:
            continue
        evidence = link["evidence"]
        if not evidence or evidence["status"] != "pass":
            reason = (f"Последняя запись в {journal.name} на строке {evidence['line']} "
                      f"имеет исход {evidence['status']}." if evidence else f"Нет записи в {journal.name}.")
            ids = f"{link['criterion']} · {link['requirement']} · {link['phase']}"
            plan.issue(link["line"], "missing_evidence", f"{ids} отмечен без подтверждения. {reason}")


def validate(path, strict, complete):
    plan = Plan(path)
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as exc:
        plan.issue(1, "read", f"Не удалось прочитать план в UTF-8. {exc}")
        return plan, 2
    first = next((text.strip() for text in lines if text.strip()), "")
    plan.v2 = first == MARKER_V2
    plan.require_complete = complete and plan.v2
    if first != MARKER and not plan.v2:
        if first.startswith("<!-- devflow:plan"):
            plan.issue(1, "format", f"Версия разметки не поддерживается. Ожидается {MARKER_V2} или {MARKER}")
            return plan, 1
        if not strict:
            plan.issue(1, "legacy", "Нет метки плана. Нужна ручная сверка или проверка структуры v1 с --strict.")
            return plan, 3
    plan.read(lines)
    plan.structure()
    plan.relations()
    plan.cycles()
    if plan.v2:
        journal = path.with_name("what_done.md")
        try:
            records = journal.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError) as exc:
            plan.issue(1, "read", f"Не удалось прочитать журнал в UTF-8. {exc}", path=journal)
            return plan, 2
        read_evidence(plan, journal, records)
        if complete and plan.status != "done":
            line = plan.sections.get("Статус", (1,))[0]
            plan.issue(line, "incomplete", "Для завершения нужны статус done, все отметки и подтверждения.")
    elif complete and not plan.issues:
        plan.issue(1, "legacy", "План v1. Доказательства нужно сверить вручную.")
        return plan, 3
    plan.issues.sort(key=lambda i: (i["path"], i["line"]))
    return plan, int(bool(plan.issues))


def report(path, plan, code, as_json):
    complete = plan.v2 and code == 0 and plan.status == "done"
    coverage = plan.coverage()
    if as_json:
        print(json.dumps({
            "path": str(path) if path is not None else None, "result": ("valid", "invalid", "error", "legacy")[code],
            "status": plan.status, "requirements": list(plan.requirements), "phases": list(plan.phases),
            "links": plan.links, "issues": plan.issues, "complete": complete, "coverage": coverage,
        }, ensure_ascii=False))
        return
    if code:
        for issue in plan.issues:
            print(f"{issue['path']}:{issue['line']} [{issue['code']}] {issue['message']}", file=sys.stderr)
    else:
        print(f"{path} — структура и связи корректны ({plan.status}). "
              f"Требований {len(plan.requirements)}, фаз {len(plan.phases)}, "
              f"критериев {len(plan.links)}.")
    if coverage is not None:
        print(f"Подтверждено {coverage['confirmed']} из {coverage['total']}, "
              f"отмечено {coverage['checked']}. "
              + ("Выполнение подтверждено по журналу." if complete else "Завершение не подтверждено."),
              file=sys.stderr if code else sys.stdout)
    elif not code:
        print("План v1. Доказательства требуют ручной сверки.")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if "--json" in sys.argv[1:]:
            plan = Plan()
            plan.issue(1, "usage", f"Проверьте аргументы команды. {message}")
            report(None, plan, 2, True)
            self.exit(2)
        super().error(message)


def main():
    parser = Parser(allow_abbrev=False, description="Проверить структуру плана и доказательства из соседнего what_done.md.")
    parser.add_argument("path", type=Path, help="путь к plan.md")
    parser.add_argument("--complete", action="store_true", help="потребовать done и доказательства по всем критериям v2")
    parser.add_argument("--strict", action="store_true", help="применять v1 и без метки")
    parser.add_argument("--json", action="store_true", help="вывести один JSON-объект")
    args = parser.parse_args()
    plan, code = validate(args.path, args.strict, args.complete)
    report(args.path, plan, code, args.json)
    return code


if __name__ == "__main__":
    sys.exit(main())
