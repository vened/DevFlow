#!/usr/bin/env python3
"""Validate DevFlow plans v1–v3. Only explicit scope operations write a file."""

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
from runpy import run_path
import sys
from typing import Optional


MARKER = "<!-- devflow:plan-v1 -->"
MARKER_V2 = "<!-- devflow:plan-v2 -->"
MARKER_V3 = "<!-- devflow:plan-v3 -->"
FINAL_LINKS = "<!-- devflow:final-links -->"
CID = r"C[1-9][0-9]*"
FINAL_LINK = re.compile(rf"По ({CID})\s*—\s*(.*)")
SCENARIOS = re.compile(r"\[(S[1-9][0-9]*(?:,\s*S[1-9][0-9]*)*)\](?:\s+|$)")
# A list marker followed by a declaration, including one glued to another line.
DECLARATION = re.compile(r"(?:[-*+]\s+|(?<!\w)\d+[.)]\s*)R\d+\b\s*[—–:-]")
STATUSES = ("draft", "ready", "in_progress", "blocked", "done")
RID = r"R[1-9][0-9]*"
SID = r"S[1-9][0-9]*"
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


def visible_lines(lines, *, keep_literals=False, keep_marker=False, strict_indent=False, on_unclosed=None):
    """Keep original positions. Samples inside code fences and comments are inert."""
    fence = None
    comment = False
    indented_code = False
    for number, line in enumerate(lines, 1):
        if fence:
            if fence.fullmatch(line):
                fence = None
            continue
        if not comment:
            # A paragraph or a list item can continue on an indented line.
            # In v3 a code sample must start after a blank line.
            if line.expandtabs(4).startswith("    "):
                if not strict_indent or indented_code or number == 1 or not lines[number - 2].strip():
                    indented_code = True
                    continue
            else:
                indented_code = False
            if keep_marker and line.strip() == FINAL_LINKS:
                yield number, FINAL_LINKS
                continue
            # A backtick fence cannot contain another backtick in its info string.
            opening = re.match(r"^ {0,3}(~{3,}|`{3,}(?=[^`]*$))", line)
            if opening:
                run = opening[1]
                start = number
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
                start = number
                comment = True
            else:
                parts.append(token[0] if keep_literals else "код")
        text = "".join(parts).strip()
        if text:
            yield number, text
    if on_unclosed and (fence or comment):
        on_unclosed(start, "markdown", "Закройте блок кода или комментарий, он скрывает конец документа.")


@dataclass
class Phase:
    line: int
    fields: dict = field(default_factory=dict)
    checked: Optional[bool] = None
    checkbox_line: int = 0
    requirements: list = field(default_factory=list)
    dependencies: list = field(default_factory=list)
    conditions: dict = field(default_factory=dict)


class Plan:
    def __init__(self, path=None):
        self.path = path
        self.v2 = False
        self.v3 = False
        self.scope = None
        self.requirement_text = {}
        self.criterion_text = {}
        self.scenarios = {}
        self.sources = {}
        self.cucumber_inputs = []
        self.behavior = {}
        self.indented_decisions = set()
        self.final_text = {}
        self.require_complete = False
        self.required_runs = set()
        self.run_hashes = {}
        self.criteria = {}
        self.issues = []
        self.status = None
        self.requirements = {}
        self.phases = {}
        self.links = []
        self.final_checks = []
        self.require_final_links = False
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
        for line, text in visible_lines(lines, keep_literals=self.v2, keep_marker=self.v2, strict_indent=self.v3,
                                        on_unclosed=self.issue if self.v2 else None):
            if text == FINAL_LINKS:
                self.require_final_links = True
                continue
            acceptance = section in ("Критерии приёмки", "Требования и приёмка")
            if section == "Поведение" and lines[line - 1][0].isspace():
                self.indented_decisions.add(line)
            if self.v3 and (acceptance or section in ("Фазы", "Требования", "Финальные проверки")):
                heading = text.startswith("## ") or (section == "Фазы" and text.startswith("### "))
                if not heading and (not text.startswith("- ") or lines[line - 1][0].isspace()):
                    self.issue(line, "scope_format", "В v3 запишите каждый пункт и поле фазы на одной строке без отступа.")
            if self.v2 and not acceptance and re.match(r"- \[[ xX]\]\s+C\d+\s*·", text):
                self.issue(line, "criterion", "Перенесите критерий C · R · F в раздел приёмки.")
            checklists = self.v2 and (acceptance or section in ("Фазы", "Финальные проверки"))
            if checklists and re.match(r"^(?:\d+[.)]\s*|[-*+]\s+)?\[[ xX]\]", text) and not CHECK.fullmatch(text):
                self.issue(line, "checkbox", "Используйте ненумерованный пункт «- [ ] текст».")
            outside = mask_literals(text)
            if self.v2:
                # Only one declaration is allowed, at the beginning of a requirements row.
                for decl in DECLARATION.finditer(outside):
                    if section != "Требования" or decl.start() != 0:
                        self.issue(line, "requirement", "Каждое требование запишите отдельной строкой "
                                   "«- R1 — текст» в разделе требований.")
                        break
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
        if name == "Критерий готовности":
            phase.conditions["ready"] = value
        if name == "Обязательная проверка":
            phase.conditions["check"] = value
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
            self.requirement_text[rid] = body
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
                if self.v3 and body.startswith("[run]"):
                    self.required_runs.add(cid)
                    self.content(line, body[5:].strip(), cid)
                if self.v3:
                    self.scenario_refs(link, body.removeprefix("[run]").lstrip())
                if cid in self.criteria:
                    prior = self.criteria[cid]["line"]
                    self.issue(line, "duplicate", f"Критерий {cid} уже объявлен на строке {prior}.")
                else:
                    self.criteria[cid] = link
                    self.criterion_text[cid] = body
            self.links.append(link)
            label = f"{rid} · {fid}"
            self.check_done(line, link["checked"], f"{link['criterion']} · {label}" if self.v2 else label)
        if not self.links:
            self.issue(self.sections.get(name, (1,))[0], "criterion", "Нет критериев приёмки R · F.")

    def scenario_refs(self, link, text):
        line, cid = link["line"], link["criterion"]
        refs = SCENARIOS.match(text)
        if refs:
            ids = [s.strip() for s in refs[1].split(",")]
            if len(set(ids)) != len(ids):
                self.issue(line, "scenario", f"{cid} — повтор сценария.")
            link["scenarios"] = ids
            text = text[refs.end():]
            self.content(line, text, cid)
            if text.startswith("[run]"):
                self.issue(line, "scenario", f"{cid} — [run] ставится перед списком сценариев.")
        if re.match(r"\[\s*@?[Ss](?:\s*\d|\s*[,\]])", text):
            self.issue(line, "scenario", f"{cid} — нужен один список вида [S1,S2] перед описанием.")

    def load_behavior(self):
        refs = [link for link in self.links if "scenarios" in link]
        if not refs:
            return 0
        line = refs[0]["line"]
        task = self.path.absolute()
        if task.parts[-4:-2] != ("docs", "tasks") or task.name != "plan.md":
            self.issue(line, "scenario", "Для ссылок на сценарии нужен docs/tasks/N-slug/plan.md.")
            return 1
        root = task.parents[2] / "behavior"
        try:
            module = run_path(str(Path(__file__).resolve().with_name("behavior.py")))
            catalog = module["catalog"](root, sources=self.sources)
        except ImportError:
            self.issue(line, "dependency", "Для сценариев установите gherkin-official==33.1.0 в Python валидатора.")
            return 2
        except (OSError, ValueError) as exc:
            self.issue(line, "scenario", str(exc), path=root)
            return 2 if isinstance(exc, OSError) else 1
        for link in refs:
            for sid in link["scenarios"]:
                if sid not in catalog:
                    self.issue(link["line"], "scenario", f"{link['criterion']} — нет @{sid} в {root}.")
                else:
                    self.scenarios[sid] = catalog[sid]
        return int(bool(self.issues))

    def check_behavior(self):
        """Check the planner's decisions against actual C → S links, independently per R."""
        if "Поведение" not in self.sections:
            self.issue(1, "behavior_required", "Добавьте «## Поведение». Для каждого R укажите "
                       "основной исход и отказы или причину технической правки.")
            return
        links = {rid: set() for rid in self.requirements}
        for link in self.links:
            if link["requirement"] in links:
                links[link["requirement"]].update(link.get("scenarios", ()))
        for line, text in self.section("Поведение"):
            fields = [part.strip() for part in text.removeprefix("- ").split("·")]
            if line in self.indented_decisions or not text.startswith("- ") or len(fields) not in (3, 4):
                self.issue(line, "behavior_format", "Пример строки — «- R1 · основной S1 · отказы S2».")
                continue
            rids = self.ids(line, fields[0], RID, "R1, R2")
            try:
                decision = behavior_decision(fields[1:])
            except ValueError as exc:
                self.issue(line, "behavior_format", str(exc))
                continue
            if decision["kind"] == "behavior" and len(rids) != 1:
                self.issue(line, "behavior_format", "Для каждого изменяемого правила укажите отдельный R.")
                continue
            for rid in rids:
                if rid not in self.requirements or rid in self.behavior:
                    self.issue(line, "behavior_requirement", f"{rid} — неизвестное или повторное требование.")
                    continue
                self.behavior[rid] = decision
                if decision["kind"] == "technical":
                    continue
                expected = set(decision["main"] + decision["failures"])
                for missing in sorted(expected - links[rid]):
                    self.issue(line, "behavior_link", f"{rid} — свяжите {missing} с критерием этого требования.")
                for extra in sorted(links[rid] - expected):
                    self.issue(line, "behavior_link", f"{rid} — укажите роль {extra} в разделе «Поведение».")
                for sid in sorted(expected & links[rid]):
                    info = self.scenarios[sid]
                    if not info["outcome"]:
                        self.issue(line, "behavior_outcome", f"{rid} — у {sid} нет шага Тогда/Then "
                                   f"({info['file']}:{info['line']}).")
        for rid, line in self.requirements.items():
            if rid not in self.behavior:
                self.issue(line, "behavior_required", f"{rid} — нет решения в разделе «Поведение».")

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
                elif (text.startswith(("-", "*", "+")) or re.match(r"R[0-9]", text)
                      or (self.v2 and re.match(r"\d+[.)]\s*R\d", text))):
                    self.issue(line, "requirement", "Используйте «- R1 — текст требования».")
        self.acceptance(combined)
        if not self.requirements:
            self.issue(1, "requirement", "Не найдено ни одного требования R.")
        if not self.phases:
            self.issue(self.sections.get("Фазы", (1,))[0], "phase", "В разделе «## Фазы» нужна хотя бы одна фаза.")
        self.read_final_checks()

    def read_final_checks(self):
        final = self.section("Финальные проверки")
        seen = set()
        for line, text in final:
            check = CHECK.fullmatch(text)
            if check:
                checked = check[1] != " "
                body = check[2]
                cid = None
                if self.v2 and re.match(r"По\s+[CС]\s*\d", body, re.I):
                    self.require_final_links = True
                    match = FINAL_LINK.fullmatch(body)
                    if match:
                        cid, body = match.groups()
                        self.final_text[cid] = body
                        if cid in seen:
                            self.issue(line, "final_link", f"Повторная финальная проверка по {cid}.")
                        elif cid not in self.criteria:
                            self.issue(line, "final_link", f"Нет критерия {cid} для финальной проверки.")
                        elif checked and not self.criteria[cid]["checked"]:
                            self.issue(line, "final_link", f"Финальная проверка отмечена, но {cid} открыт.")
                        seen.add(cid)
                self.content(line, body, "Финальная проверка")
                self.check_done(line, checked, "Финальная проверка")
                self.final_checks.append({"line": line, "criterion": cid, "checked": checked})
            elif text.startswith(("-", "*", "+")) and not text.startswith("- Дополнительная —"):
                self.issue(line, "checkbox", "Для обязательной финальной проверки нужен флажок.")
        if not self.final_checks:
            self.issue(self.sections.get("Финальные проверки", (1,))[0], "final", "Добавьте финальную проверку с флажком.")
        if self.require_final_links:
            for item in self.final_checks:
                if item["criterion"] is None:
                    self.issue(item["line"], "final_link", "Укажите критерий в виде «- [ ] По C1 — проверка».")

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
    r"(?:v([1-9][0-9]{0,8})\s*·\s*)?"
    r"(pass|fail|blocked|revoked)\s+—\s+(.+)"
)
# Catch damaged attempts before skipping free-form journal prose. A missing
# newline or extra punctuation must not silently preserve an earlier pass.
ATTEMPT = re.compile(r"(?:^|[-*+]|\d+[.)])\s*Доказательство\s*[:—-]?\s*"
                     r"(?:[CС]\s*(\d+)|(?=[^·]*·))", re.I)
AUTO = re.compile(rf"- Доказательство {CID} · {RID} · {FID} · v[0-9]+ · auto — ")
TRIPLE = re.compile(r"\b[CС](\d+)\s*·\s*R\d+\s*·\s*F\d+\s*·\s*"
                    r"(?:v\d+\s*·\s*)?(?:pass|fail|blocked|revoked|auto)\b", re.I)
GENERIC = re.compile(r"(?:todo|tbd|ok|ок|pass|готово|успех|проверено|всё работает|все работает)[.!]?", re.I)


def substantive(value):
    """Reject blank fields, leftover prompts and bare assertions."""
    clean = plain_label(value)
    return bool(clean and not GENERIC.fullmatch(clean) and not PROMPT.search(mask_literals(value)))


def behavior_decision(fields):
    """Keep syntax and role checks deterministic. The reviewer checks meaning and omissions."""
    def examples(field, role):
        label, _, names = field.partition(" ")
        ids = [s.strip() for s in names.split(",")]
        if label != role or not all(re.fullmatch(SID, key) for key in ids):
            raise ValueError(f"Для роли «{role}» укажите ID сценариев через запятую.")
        if len(set(ids)) != len(ids):
            raise ValueError("Повтор ID в списке сценариев.")
        return sorted(ids)

    def reason(value):
        if not substantive(value) or plain_label(value).casefold() in {
            "нет", "причина", "позже", "none", "n/a", "не применимо", "неприменимо", "без отказов",
        }:
            raise ValueError("Объясните, почему сценарии или отказы неприменимы.")
        return value

    if fields[0] == "техническое" and len(fields) == 2:
        return {"kind": "technical", "reason": reason(fields[1])}
    main = examples(fields[0], "основной")
    if len(fields) == 3 and fields[1] == "без отказов":
        return {"kind": "behavior", "main": main, "failures": [], "reason": reason(fields[2])}
    if len(fields) != 2 or fields[1] == "без отказов":
        raise ValueError("Укажите «отказы S2» или «без отказов · причина».")
    failures = examples(fields[1], "отказы")
    if set(main).intersection(failures):
        raise ValueError("Один сценарий нельзя одновременно считать основным исходом и отказом.")
    return {"kind": "behavior", "main": main, "failures": failures}


def read_evidence(plan, journal, lines, history=None):
    # A later attempt supersedes an earlier one, even when it fails.
    def journal_issue(line, code, message):
        plan.issue(line, code, message, path=journal)

    runs = None
    seen = set()
    invalid = set()

    def reject_run(number):
        raw = lines[number - 1]
        invalid.update(re.findall(r'(?:Доказательство |"criterion":")(C[0-9]+)', raw))
        journal_issue(number, "invalid_run", "Не удалось проверить запись запуска, её место или версию.")

    # A generated record cannot be quoted out to hide a later failure.
    reserved = {i for i, raw in enumerate(lines, 1)
                if plan.v3 and '"run_id":' in raw and '"journal_hash":' in raw
                and '"workspace_digest":' in raw and '"criterion_revision":' in raw
                and 'Доказательство' in raw and '"run_id":' in mask_literals(raw)}
    for number, text in visible_lines(lines, keep_literals=True, strict_indent=plan.v3, on_unclosed=journal_issue):
        data = None
        if plan.v3 and (number in reserved or AUTO.match(text)):
            reserved.discard(number)
            try:
                if runs is None:
                    runs = run_path(str(Path(__file__).resolve().with_name("runs.py")))
                data = runs["parse"](lines[number - 1], history, number, seen)
            except (ValueError, KeyError, TypeError, RecursionError, OverflowError, ImportError, OSError):
                reject_run(number)
                continue
            cid, rid, fid = data["criterion"], data["requirement"], data["phase"]
            revision, status = data["criterion_revision"], data["result"]
            link = plan.criteria.get(cid)
            check, result = runs["encode"](data["command"]), runs["summary"](data)
        else:
            row = RECORD.fullmatch(text)
            outside = mask_literals(row[6] if row else text)
            damaged = {"C" + digits for pattern in (ATTEMPT, TRIPLE) for digits in pattern.findall(outside)}
            if plan.v3 and re.fullmatch(r"- Доказательство(?: [CС])?", text, re.I):
                journal_issue(number, "evidence_format", "Незавершённая запись доказательства.")
                continue
            if row and ((row[4] and not plan.v3) or (plan.v3 and lines[number - 1][0].isspace())):
                damaged.add(row[1])
            if damaged:
                if row:
                    damaged.add(row[1])
                for cid in damaged & plan.criteria.keys():
                    plan.criteria[cid]["evidence"] = None
                version = "v1 · " if plan.v3 else ""
                journal_issue(number, "evidence_format", "Каждую попытку запишите отдельной строкой без отступа "
                              f"«- Доказательство C1 · R1 · F1 · {version}pass — проверка → результат».")
                continue
            if not row:
                continue
            cid, rid, fid, version, status, body = row.groups()
            revision = int(version or 1)
            link = plan.criteria.get(cid)
            separator = outside.find(" → ")
            check, result = body[:separator], body[separator + 3:]
            if separator < 0 or not substantive(check) or not substantive(result):
                if link:
                    link["evidence"] = None
                plan.issue(number, "evidence_content",
                           f"{cid} — укажите конкретную проверку и наблюдаемый результат через « → ».",
                           path=journal)
                continue
        if history and history.historical(plan, journal, number, cid, rid, fid, revision, status):
            continue
        if link is None:
            plan.issue(number, "unknown", f"В плане нет критерия {cid}.", path=journal)
            continue
        link["evidence"] = None
        if (rid, fid) != (link["requirement"], link["phase"]):
            plan.issue(number, "evidence_mismatch",
                       f"Для {cid} в плане указана пара {link['requirement']} · {link['phase']}, "
                       f"получена {rid} · {fid}.", path=journal)
            continue
        evidence = {"line": number, "status": status, "check": check.strip(), "result": result.strip()}
        link["evidence"] = evidence
        if plan.v3:
            evidence.update(revision=revision, source="manual")
            if data:
                plan.required_runs.add(cid)
                evidence.update(source="run", run=data)

    for number in sorted(reserved):
        reject_run(number)
    for cid in invalid & plan.criteria.keys():
        plan.criteria[cid]["evidence"] = None
    check_evidence(plan, journal, history, runs)


def check_evidence(plan, journal, history, runs):
    """Only the current pass needs a fresh snapshot. Prior failures remain in the journal."""
    for link in plan.links:
        evidence = link["evidence"]
        cid = link["criterion"]
        if plan.v3:
            link["require_run"] = cid in plan.required_runs
        if cid in plan.run_hashes and (not evidence
                or evidence.get("run", {}).get("hash") != plan.run_hashes[cid]):
            plan.issue(link["line"], "run_hash", f"{cid} — последняя запись не совпадает с заданным хешем запуска.")
            if evidence and evidence["status"] == "pass":
                evidence["status"] = "run_hash"
            continue
        if evidence and evidence["status"] == "pass" and cid in plan.required_runs:
            if evidence["source"] != "run" or (link.get("cucumber") and
                    not (evidence["run"].get("tests") or {}).get("run_passed")):
                evidence["status"] = "run_required"
                if link["checked"]:
                    mode = " --tests cucumber" if link.get("cucumber") else ""
                    plan.issue(link["line"], "run_required", f"{cid} — требуется успешный запуск run-check.py{mode}.")
                continue
            data = evidence["run"]
            changed, unreadable = runs["differences"](plan.path, data["inputs"], data["files"])
            if changed:
                history.stale.add(cid)
                evidence.update(status="stale", changed_inputs=changed, input_error=unreadable)
                if link["checked"]:
                    why = "не удалось сверить" if unreadable else "изменены"
                    plan.issue(link["line"], "stale_run", f"{cid} — повторите запуск, {why} "
                               + runs["encode"](changed) + ".")
                continue
        if not link["checked"]:
            continue
        if history and link["criterion"] in history.stale:
            plan.issue(link["line"], "stale_evidence", f"{link['criterion']} — после изменения условий "
                       "повторите проверку и укажите фактически проверенную версию постановки.")
            continue
        if not evidence or evidence["status"] != "pass":
            reason = (f"Последняя запись в {journal.name} на строке {evidence['line']} "
                      f"имеет исход {evidence['status']}." if evidence else f"Нет записи в {journal.name}.")
            ids = f"{link['criterion']} · {link['requirement']} · {link['phase']}"
            plan.issue(link["line"], "missing_evidence", f"{ids} отмечен без подтверждения. {reason}")


def validate(path, strict, complete, args=None):
    if args is None:
        args = arguments().parse_args(["--", str(path)])
        args.complete = complete
    plan = Plan(path)
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError) as exc:
        plan.issue(1, "read", f"Не удалось прочитать план в UTF-8. {exc}")
        return plan, 2
    first = next((text.strip() for text in lines if text.strip()), "")
    plan.v3 = first == MARKER_V3
    plan.v2 = first == MARKER_V2 or plan.v3  # v3 uses the v2 evidence grammar
    plan.require_final_links = plan.v3
    scope_file = path.with_name("scope.jsonl")
    writing = args.init_scope or args.record_change
    if not plan.v3 and (scope_file.exists() or scope_file.is_symlink() or writing
                        or args.require_scope or args.require_run or args.scope_head is not None):
        plan.issue(1, "scope_required", f"Для контроля истории нужна метка {MARKER_V3}. Проверьте версию плана.")
        return plan, 1
    plan.require_complete = complete and plan.v2
    if first != MARKER and not plan.v2:
        if first.startswith("<!-- devflow:plan"):
            plan.issue(1, "format", "Поддерживаются версии плана v1, v2 и v3.")
            return plan, 1
        if not strict:
            plan.issue(1, "legacy", "Нет метки плана. Нужна ручная сверка или проверка структуры v1 с --strict.")
            return plan, 3
    plan.read(lines)
    plan.structure()
    plan.relations()
    plan.cycles()
    if plan.v3:
        error = plan.load_behavior()
        if error:
            return plan, error
    for spec in args.require_run:
        cid, sep, expected = spec.partition("=")
        plan.required_runs.add(cid)
        if sep:
            if not re.fullmatch("[a-f0-9]{64}", expected) or plan.run_hashes.setdefault(cid, expected) != expected:
                plan.issue(1, "usage", f"Для {cid} укажите одну контрольную сумму запуска SHA-256.")
                return plan, 2
    for cid in sorted(plan.required_runs - plan.criteria.keys()):
        plan.issue(1, "unknown", f"В плане нет критерия {cid} для --require-run.")
    if plan.v2:
        journal = path.with_name("what_done.md")
        try:
            records = journal.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError) as exc:
            plan.issue(1, "read", f"Не удалось прочитать журнал в UTF-8. {exc}", path=journal)
            return plan, 2
        history = None
        if plan.v3:
            try:
                # Only load our sibling, even under -I -S or when another "scope" is importable.
                module = run_path(str(Path(__file__).resolve().with_name("scope.py")))
                history = module["prepare"](plan, records, args)
            except (OSError, ImportError) as exc:
                plan.issue(1, "read", f"Не удалось прочитать историю. {exc}", path=scope_file)
                return plan, 2
        if args.require_run and not history:
            plan.issue(1, "run_required", "Для --require-run нужна действующая история v3.")
        read_evidence(plan, journal, records, history)
        if complete and plan.status != "done":
            line = plan.sections.get("Статус", (1,))[0]
            plan.issue(line, "incomplete", "Для завершения нужны статус done, все отметки и подтверждения.")
        if history:
            if writing and not plan.issues:
                try:
                    history.save(path, lines)
                except (OSError, UnicodeError) as exc:
                    plan.issue(1, "write", f"Не удалось сохранить историю. {exc}", path=scope_file)
                    return plan, 2
            if not writing or not plan.issues:
                plan.scope = history.report()
    elif complete and not plan.issues:
        plan.issue(1, "legacy", "План v1. Доказательства нужно сверить вручную.")
        return plan, 3
    plan.issues.sort(key=lambda i: (i["path"], i["line"]))
    return plan, int(bool(plan.issues))


def brief_report(path, plan, code, complete, coverage, as_json):
    result = ("valid", "invalid", "error", "legacy")[code]
    scope = plan.scope
    opened = [cid for cid, link in plan.criteria.items() if not link["checked"]]
    if as_json:
        runs = {}
        for cid, link in plan.criteria.items():
            evidence = link.get("evidence") or {}
            if "run" in evidence:
                run = evidence["run"]
                runs[cid] = {"id": run["run_id"], "status": evidence["status"], "hash": run["hash"],
                             "environment": run["environment"], "commit": run["commit"],
                             "command": run["command"], "inputs": run["inputs"], "tests": run["tests"]}
        print(json.dumps({
            "path": str(path) if path else None, "result": result, "status": plan.status,
            "complete": complete, "coverage": coverage, "open": opened, "runs": runs,
            "scope": {k: scope[k] for k in ("revision", "head", "stale", "retired")} if scope else None,
            "issues": plan.issues,
        }, ensure_ascii=False))
        return
    fields = [str(path), result, plan.status or "—"]
    if scope:
        fields.append(f"v{scope['revision']}")
    if coverage:
        fields.append(f"{coverage['confirmed']}/{coverage['total']} C")
    if plan.scenarios:
        fields.append(f"{len(plan.scenarios)} S")
    fields.append("завершено" if complete else "завершение не подтверждено")
    if plan.issues:
        first = plan.issues[0]
        fields.append(f"{first['path']}:{first['line']} [{first['code']}] {first['message'][:240]}")
        if len(plan.issues) > 1:
            fields.append(f"ещё {len(plan.issues) - 1}, подробнее без --brief")
    print(" · ".join(fields).replace("\n", " "), file=sys.stderr if code else sys.stdout)


def report(path, plan, code, as_json, brief=False):
    complete = plan.v2 and code == 0 and plan.status == "done"
    coverage = plan.coverage()
    if brief:
        return brief_report(path, plan, code, complete, coverage, as_json)
    if as_json:
        print(json.dumps({
            "path": str(path) if path is not None else None, "result": ("valid", "invalid", "error", "legacy")[code],
            "status": plan.status, "requirements": list(plan.requirements), "phases": list(plan.phases),
            "links": plan.links, "issues": plan.issues, "complete": complete, "coverage": coverage,
            "final_checks": plan.final_checks if plan.v2 else None,
            "scope": plan.scope,
            **({"behavior": plan.behavior} if plan.behavior else {}),
            **({"scenarios": plan.scenarios} if plan.scenarios else {}),
            "verification_scope": ("structure_journal_and_scope" if plan.scope else "structure_and_journal"
                                   if plan.v2 else "structure" if plan.status else None),
        }, ensure_ascii=False))
        return
    if code:
        for issue in plan.issues:
            print(f"{issue['path']}:{issue['line']} [{issue['code']}] {issue['message']}", file=sys.stderr)
    else:
        print(f"{path} — структура и связи корректны ({plan.status}). "
              f"Требований {len(plan.requirements)}, фаз {len(plan.phases)}, "
              f"критериев {len(plan.links)}.")
    if plan.scenarios:
        label = "Обязательные сценарии Cucumber" if plan.cucumber_inputs else "Сценарии (без исполнения)"
        print(label + " — " + ", ".join(plan.scenarios), file=sys.stderr if code else sys.stdout)
    if coverage is not None:
        stream = sys.stderr if code else sys.stdout
        if plan.scope:
            scope = plan.scope
            print(f"Версия объёма задачи {scope['revision']}, SHA-256 {scope['head']}", file=stream)
            last = scope["history"][-1]
            print(f"{last['date'][:10]} — {last['source'].rstrip('.')}. {last['reason']}", file=stream)
            for kind, title in (("R", "Требования"), ("C", "Критерии")):
                counts = [sum(key.startswith(kind) for key in scope[field])
                          for field in ("initial", "active", "added", "changed", "retired")]
                print(f"{title} — исходно {counts[0]}, активно {counts[1]}, добавлено {counts[2]}, "
                      f"изменено {counts[3]}, выведено {counts[4]}.", file=stream)
            for field, label in (("added", "Добавлены"), ("changed", "Изменены")):
                if scope[field]:
                    print(label + " за всё время — " + ", ".join(scope[field]) + ".", file=stream)
            for key, decision in scope["retired"].items():
                target = decision["target"]
                print(f"{key} — {decision['status']}" + (f" → {target}" if target else ""), file=stream)
            if scope["stale"]:
                print("Перепроверьте " + ", ".join(scope["stale"]) + ".", file=stream)
        elif not code:
            print("История изменений объёма задачи не проверена.", file=stream)
        print(f"По журналу — {coverage['confirmed']} из {coverage['total']} с отметкой и pass, "
              f"отмечено {coverage['checked']}. "
              + ("Формальные условия завершения выполнены." if complete else "Завершение не подтверждено."),
              file=stream)
        manual = [str(item["line"]) for item in plan.final_checks if not item["criterion"]]
        if manual and not plan.require_final_links:
            print("Финальные проверки без ссылки на критерий сверьте вручную, строки "
                  + ", ".join(manual) + ".", file=stream)
        if plan.v3:
            for link in plan.links:
                evidence = link["evidence"]
                if not evidence:
                    continue
                if evidence["source"] == "manual":
                    label = "вручную, " + evidence["status"]
                else:
                    label = f'запуск {evidence["run"]["run_id"]}, {evidence["result"]}'
                    if evidence["status"] == "stale":
                        label += " — устарел, проверьте " + json.dumps(evidence["changed_inputs"], ensure_ascii=False)
                print(f'{link["criterion"]} — {label}', file=stream)
            print("Сверены записи и выбранные файлы. Команды не запускались. "
                  "Уместность проверок и ручные результаты оцените отдельно.", file=stream)
        else:
            print("Скрипт не проверяет код, факт запуска и актуальность результатов.", file=stream)
    elif not code:
        print("План v1. Доказательства требуют ручной сверки.")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if "--json" in sys.argv[1:]:
            plan = Plan()
            plan.issue(1, "usage", f"Проверьте аргументы команды. {message}")
            report(None, plan, 2, True, "--brief" in sys.argv[1:])
            self.exit(2)
        super().error(message)


def arguments():
    parser = Parser(allow_abbrev=False, description="Проверить структуру плана и доказательства из соседнего what_done.md.")
    parser.add_argument("path", type=Path, help="путь к plan.md")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--complete", action="store_true", help="потребовать done и доказательства по всем C")
    mode.add_argument("--init-scope", action="store_true", help="создать исходный снимок v3 в scope.jsonl")
    mode.add_argument("--record-change", action="store_true", help="добавить согласованное изменение в scope.jsonl")
    parser.add_argument("--source", help="источник постановки или согласованного решения")
    parser.add_argument("--reason", help="причина изменения")
    parser.add_argument("--cancel", action="append", default=[], metavar="ID", help="снять R или C")
    parser.add_argument("--supersede", action="append", default=[], metavar="ID=NEW", help="заменить R или C")
    parser.add_argument("--defer", action="append", default=[], metavar="ID=TASK", help="перенести R или C")
    parser.add_argument("--require-run", action="append", default=[], metavar="C1[=SHA256]",
                        help="требовать запуск в v3, при указании хеша сверить последнюю запись. Можно повторять")
    parser.add_argument("--require-scope", action="store_true", help="требовать v3 с историей")
    parser.add_argument("--scope-head", metavar="SHA256", help="сверить внешнюю контрольную сумму последней версии")
    parser.add_argument("--strict", action="store_true", help="применять v1 и без метки")
    parser.add_argument("--brief", action="store_true", help="краткая сводка без истории и списка файлов")
    parser.add_argument("--json", action="store_true", help="вывести один JSON-объект")
    return parser


def main():
    parser = arguments()
    args = parser.parse_args()
    if args.init_scope or args.record_change:
        if not substantive(args.source or ""):
            parser.error("Укажите основание в --source.")
    elif args.source is not None:
        parser.error("--source нужен только для записи истории.")
    if args.record_change:
        if not substantive(args.reason or ""):
            parser.error("Укажите причину в --reason.")
    elif args.reason is not None or args.cancel or args.supersede or args.defer:
        parser.error("Причина и решения о снятии допустимы только с --record-change.")
    if args.scope_head is not None and not re.fullmatch(r"[a-f0-9]{64}", args.scope_head):
        parser.error("--scope-head требует 64 шестнадцатеричные цифры в нижнем регистре.")
    plan, code = validate(args.path, args.strict, args.complete, args)
    report(args.path, plan, code, args.json, args.brief)
    return code


if __name__ == "__main__":
    sys.exit(main())
