"""Контракт CLI проверки плана. Документы и рабочий каталог изолированы."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "plugins/devflow/skills/task-planning/scripts/validate-plan.py"
MARK = "<!-- devflow:plan-v1 -->"
PLAN = f"""{MARK}
# План — Заметки

## Статус
ready

## Цель и границы
Сохранять заметки на диске.

## Требования
- R1 — Сохранение текста.
- R2 — Поиск по тексту.

## Фазы

### F1. Запись
- [ ] F1 выполнена.
- Основание — R1
- Зависимости — нет
- Работа — Добавить запись.
- Критерий готовности — Данные на диске.
- Обязательная проверка — Открыть файл.

### F2. Поиск
- [ ] F2 выполнена.
- Основание — R2
- Зависимости — F1
- Работа — Добавить поиск.
- Критерий готовности — Выведены совпадения.
- Обязательная проверка — Найти слово.

## Критерии приёмки
- [ ] R1 · F1 — Файл содержит текст.
- [ ] R2 · F2 — Слово найдено.

## Финальные проверки
- [ ] Найти текст после перезапуска.
"""
FIRST_PHASE = PLAN[PLAN.index("### F1."):PLAN.index("### F2.")]


def line_of(plan, fragment):
    return plan.count("\n", 0, plan.index(fragment)) + 1


class PlanTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name).resolve() / "мой план.md"

    def run_cli(self, code, *args):
        proc = subprocess.run([sys.executable, "-B", "-S", SCRIPT, *args], cwd=self.path.parent,
                              text=True, capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc

    def check(self, plan, code=0, *flags):
        if plan is not None:
            self.path.write_text(plan, encoding="utf-8")
        proc = self.run_cli(code, "--json", *flags, self.path)
        if plan is not None:
            self.assertEqual(self.path.read_bytes(), plan.encode())
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertTrue(proc.stdout, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data["path"], str(self.path))
        self.assertEqual(data["result"], ("valid", "invalid", "error", "legacy")[code])
        self.assertIn("status", data)
        self.assertIsInstance(data["links"], list)
        self.assertIsInstance(data["issues"], list)
        if code == 0:
            self.assertEqual(data["issues"], [])
        elif code in (1, 2):
            self.assertTrue(data["issues"])
            for issue in data["issues"]:
                self.assertIn("line", issue)
                if code == 1:
                    self.assertIn(issue["line"], range(1, len(plan.splitlines()) + 1))
                self.assertTrue(issue["code"])
                self.assertTrue(issue["message"].strip())
        return data

    def test_ready(self):
        data = self.check(PLAN)
        self.assertEqual(data["status"], "ready")
        self.assertCountEqual(data["links"], [
            {"requirement": "R1", "phase": "F1", "line": line_of(PLAN, "R1 · F1"), "checked": False},
            {"requirement": "R2", "phase": "F2", "line": line_of(PLAN, "R2 · F2"), "checked": False},
        ])

    def test_required_headings_and_phase_fields(self):
        headings = [line for line in PLAN.splitlines() if line.startswith(("# ", "## "))]
        fields = [line for line in FIRST_PHASE.splitlines() if line.startswith("- ")]
        for line in headings + fields:
            with self.subTest(missing=line):
                self.check(PLAN.replace(line + "\n", ""), 1)

    def test_invalid_content(self):
        for old, new in [
            ("ready", "finished"),
            ("Сохранять заметки на диске.", ""),
            ("Сохранение текста.", ""),
            ("Добавить запись.", " "),
            ("Добавить запись.", "<конкретные изменения и затронутые файлы>"),
            ("Файл содержит текст.", ""),
            ("- [ ] Найти текст после перезапуска.", ""),
            ("- R1 —", "- R1 — Повтор.\n- R1 —"),
            (FIRST_PHASE, FIRST_PHASE * 2),
            ("[ ] F1 выполнена", "[ ] F2 выполнена"),
            ("- R1 —", "- R3 — Забытое требование.\n- R1 —"),
            ("Основание — R1", "Основание — R1 и текст"),
            ("R1 · F1", "R1 · F1, R2 · F2"),
            ("R1", "R0"),
            ("F1", "F0"),
        ]:
            with self.subTest(old=old, new=new):
                self.check(PLAN.replace(old, new), 1)

    def test_done_requires_all_three_kinds_of_checks(self):
        done = PLAN.replace("ready", "done").replace("[ ]", "[x]")
        self.assertTrue(all(link["checked"] for link in self.check(done)["links"]))
        for item in ("F2 выполнена.", "R2 · F2", "Найти текст"):
            with self.subTest(open_item=item):
                self.check(done.replace("[x] " + item, "[ ] " + item), 1)

    def test_unknown_references_report_source_line(self):
        for old, new, unknown in [
            ("Основание — R1", "Основание — R1, R9", "R9"),
            ("Зависимости — F1", "Зависимости — F9", "F9"),
            ("R1 · F1", "R9 · F1", "R9"),
            ("R2 · F2", "R2 · F9", "F9"),
        ]:
            with self.subTest(reference=new):
                plan = PLAN.replace(old, new)
                issues = self.check(plan, 1)["issues"]
                self.assertTrue(any(i["line"] == line_of(plan, new) and unknown in i["message"]
                                    for i in issues), issues)

    def test_swapping_phases_preserves_ids_but_breaks_pairs(self):
        plan = PLAN.replace("R1 · F1", "R1 · F2").replace("R2 · F2", "R2 · F1")
        issues = self.check(plan, 1)["issues"]
        for pair in ("R1 · F2", "R2 · F1"):
            self.assertIn(line_of(plan, pair), [i["line"] for i in issues])

    def test_each_pair_needs_at_least_one_criterion(self):
        plan = PLAN.replace("Основание — R2", "Основание — R1, R2")
        issues = self.check(plan, 1)["issues"]
        self.assertTrue(any("R1" in i["message"] and "F2" in i["message"] for i in issues), issues)
        plan = plan.replace("## Финальные", "- [ ] R1 · F2 — Проверить файл.\n"
                           "- [x] R1 · F2 — Проверить размер.\n\n## Финальные")
        links = self.check(plan)["links"]
        self.assertCountEqual([link["checked"] for link in links if link["requirement"] == "R1"
                               and link["phase"] == "F2"], [True, False])

    def test_dependency_cycle(self):
        issues = self.check(PLAN.replace("Зависимости — нет", "Зависимости — F2"), 1)["issues"]
        self.assertTrue(any("цикл" in i["message"].lower() for i in issues), issues)

    def test_combined_section(self):
        plan = (PLAN.split("## Требования")[0] + "## Требования и приёмка\n"
                + "- [ ] R1 · F1 — Файл содержит текст.\n\n"
                + "## Фазы\n\n" + FIRST_PHASE
                + PLAN[PLAN.index("## Финальные"):])
        self.assertEqual(len(self.check(plan)["links"]), 1)
        self.check(plan.replace("R1 · F1", "R1 · F2"), 1)

    def test_examples_are_inert(self):
        fake = "## Критерии приёмки\n- [ ] R9 · F9 — <пример>\ntouch side-effect"
        plan = PLAN + f"\n<!--\n{fake}\n-->\n```sh\n{fake}\n```\n"
        self.check(plan)
        real = "- [ ] R1 · F1 — Файл содержит текст."
        self.check(PLAN.replace(real, f"<!-- {real} -->\n```md\n{real}\n```"), 1)

    def test_legacy_and_strict(self):
        self.check("\n\n" + PLAN)
        legacy = PLAN.removeprefix(MARK)
        self.check(legacy, 3)
        self.check(legacy, 0, "--strict")
        self.check("# Старый план\n" + MARK, 3)
        proc = self.run_cli(3, self.path)
        self.assertIn("ручн", (proc.stdout + proc.stderr).lower())
        self.check("# Старый план", 1, "--strict")

    def test_human_diagnostics(self):
        plan = PLAN.replace("R2 · F2", "R2 · F9")
        self.path.write_text(plan, encoding="utf-8")
        proc = self.run_cli(1, self.path)
        text = proc.stdout + proc.stderr
        self.assertIn(str(self.path), text)
        self.assertIn("F9", text)
        self.assertRegex(text, rf"\b{line_of(plan, 'R2 · F9')}\b")

    def test_usage_and_read_errors(self):
        self.run_cli(2)
        usage = json.loads(self.run_cli(2, "--json").stdout)
        self.assertEqual(usage["result"], "error")
        self.assertEqual(usage["issues"][0]["code"], "usage")
        self.check(None, 2)
        self.path.write_bytes(b"\xff")
        self.check(None, 2)

    def test_literal_comment_cannot_hide_open_final_check(self):
        done = PLAN.replace("ready", "done").replace("[ ]", "[x]")
        for literal in ("`<!--`", "``код ` <!--``"):
            with self.subTest(literal=literal):
                tail = f"- [x] Сверить {literal} в тексте.\n- [ ] Сверить отчёт.\n"
                issues = self.check(done + tail, 1)["issues"]
                self.assertIn("unfinished", {i["code"] for i in issues})

    def test_indented_code_cannot_supply_a_criterion(self):
        row = "- [ ] R1 · F1 — Файл содержит текст."
        for indent in ("    ", "\t", " \t", "   \t"):
            with self.subTest(indent=indent):
                plan = PLAN.replace(row, f"\n{indent}{row}\n")
                issues = self.check(plan, 1)["issues"]
                self.assertIn("uncovered", {i["code"] for i in issues})

    def test_prompts_outside_required_fields(self):
        for heading, prompt in [
            ("## Фазы", "## Решения\n- Решение — <выбор> — <источник>."),
            ("- Работа —", "- Исполнитель — <роль и файлы>."),
        ]:
            with self.subTest(prompt=prompt):
                plan = PLAN.replace(heading, prompt + "\n" + heading, 1)
                issues = self.check(plan, 1)["issues"]
                self.assertIn(line_of(plan, prompt.splitlines()[-1]), [i["line"] for i in issues])
        self.check((SCRIPT.parents[1] / "assets/plan.md").read_text(encoding="utf-8"), 1)

    def test_comparison_and_quoted_parameters(self):
        for text in ("Размер < 100 МБ и свободное место > 1 ГБ.", "0<x и y>1.",
                     "Проверить `<поле>` по <https://example.org>.", "Код `-->` допустим."):
            with self.subTest(text=text):
                self.check(PLAN.replace("Сохранение текста.", text))

    def test_cannot_close_a_phase_early(self):
        closed = PLAN.replace("[ ] F2", "[x] F2")
        for plan in [closed, closed.replace("[ ] R2", "[x] R2"),
                     PLAN.replace("[ ] F1", "[x] F1")]:
            with self.subTest(plan=plan):
                self.assertIn("unfinished", {i["code"] for i in self.check(plan, 1)["issues"]})

    def test_stripping_template_prompts_does_not_fill_fields(self):
        for old, new in [
            ("План — Заметки", "План —"),
            ("Сохранять заметки на диске.", "- Входит — ."),
            ("Сохранение текста.", "."),
            ("Добавить запись.", "— ."),
            ("Файл содержит текст.", "… ."),
            ("Найти текст после перезапуска.", "Обязательная —  — ."),
        ]:
            with self.subTest(field=old):
                issues = self.check(PLAN.replace(old, new), 1)["issues"]
                self.assertIn(line_of(PLAN, old), [i["line"] for i in issues])
