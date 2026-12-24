"""Приёмка plan-v2 через CLI с настоящими файлами плана и журнала."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_plan import FIRST_PHASE, MARK, PLAN, SCRIPT, line_of

V2 = (PLAN.replace(MARK, "<!-- devflow:plan-v2 -->")
      .replace("[ ] R1 · F1", "[ ] C1 · R1 · F1")
      .replace("- [ ] R2 · F2", "- [ ] C2 · R1 · F1 — Файл в UTF-8.\n- [ ] C3 · R2 · F2"))
DONE = V2.replace("ready", "done").replace("[ ]", "[x]")
C1 = "- Доказательство C1 · R1 · F1 · pass — Прочитать файл → Сохранён текст заметки.\n"
C2 = "- Доказательство C2 · R1 · F1 · pass — Проверить кодировку → Файл прочитан в UTF-8.\n"
C3 = "- Доказательство C3 · R2 · F2 · pass — Поиск слова → Найдена одна заметка.\n"
LOG = "# Журнал\n\n" + C1 + C2 + C3


class EvidenceCli(unittest.TestCase):
    def invoke(self, plan, log, code, *flags, human=False):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            folder = root / "Задача с пробелами"
            folder.mkdir()
            path = folder / "plan.md"
            path.write_text(plan, encoding="utf-8")
            journal = folder / "what_done.md"
            if log is not None:
                journal.write_bytes(log if isinstance(log, bytes) else log.encode())
            # CLI получает путь к плану из другого каталога. Журнал ищем рядом с планом.
            (root / "what_done.md").write_text(LOG, encoding="utf-8")

            def snapshot():
                return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}

            before = snapshot()
            args = [] if human else ["--json"]
            proc = subprocess.run([sys.executable, "-B", "-S", SCRIPT, *args, *flags, path],
                                  cwd=root, text=True, capture_output=True, timeout=10)
            self.assertEqual(snapshot(), before)
            self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
            if human:
                return proc.stdout + proc.stderr
            data = json.loads(proc.stdout)
            self.assertEqual(data["result"], ("valid", "invalid", "error", "legacy")[code])
            self.assertEqual(data["path"], str(path))
            expected = code == 0 and data["status"] == "done" and "devflow:plan-v2" in plan
            self.assertIs(data.get("complete"), expected)
            if not code:
                self.assertEqual(data["issues"], [])
            elif code in (1, 2):
                self.assertTrue(data["issues"])
                for issue in data["issues"]:
                    self.assertIn(issue["path"], (str(path), str(journal)))
                    self.assertGreaterEqual(issue["line"], 1)
                    self.assertTrue(issue["message"].strip())
                    self.assertTrue(issue["code"])
            return data


class EvidenceTest(EvidenceCli):
    def test_completed_and_traceable(self):
        for flags in [(), ("--complete",)]:
            data = self.invoke(DONE, LOG, 0, *flags)
            self.assertIs(data["complete"], True)
            self.assertEqual(data["coverage"], {"total": 3, "checked": 3, "confirmed": 3})
            by_id = {link["criterion"]: link for link in data["links"]}
            self.assertEqual(set(by_id), {"C1", "C2", "C3"})
            self.assertEqual(by_id["C2"]["line"], line_of(DONE, "C2 · R1"))
            self.assertEqual(by_id["C2"]["evidence"], {
                "line": line_of(LOG, C2), "status": "pass",
                "check": "Проверить кодировку", "result": "Файл прочитан в UTF-8.",
            })

    def test_one_record_cannot_cover_two_criteria_of_same_pair(self):
        for plan in [DONE, V2.replace("[ ] C2", "[x] C2")]:
            data = self.invoke(plan, C1 + C3, 1)
            missing = [i for i in data["issues"] if i["code"] == "missing_evidence"]
            self.assertEqual(len(missing), 1)
            self.assertEqual(Path(missing[0]["path"]).name, "plan.md")
            self.assertEqual(missing[0]["line"], line_of(plan, "C2 · R1"))
            self.assertIn("C2", missing[0]["message"])

    def test_partial_progress_is_not_completion(self):
        data = self.invoke(V2, "", 0)
        self.assertEqual(data["coverage"], {"total": 3, "checked": 0, "confirmed": 0})
        self.assertTrue(all(link["evidence"] is None for link in data["links"]))
        partial = V2.replace("ready", "in_progress").replace("[ ] C1", "[x] C1")
        data = self.invoke(partial, C1, 0)
        self.assertEqual(data["coverage"], {"total": 3, "checked": 1, "confirmed": 1})
        self.invoke(partial, C1, 1, "--complete")
        self.invoke(DONE.replace("done", "in_progress"), LOG, 1, "--complete")

    def test_done_also_requires_closed_phase_criterion_and_final_check(self):
        for item in ["F2 выполнена", "C3 · R2", "Найти текст"]:
            with self.subTest(item=item):
                self.invoke(DONE.replace("[x] " + item, "[ ] " + item), LOG, 1, "--complete")

    def test_only_latest_record_for_each_criterion_counts(self):
        for status in ("fail", "blocked", "revoked"):
            with self.subTest(status=status):
                last = C2.replace("pass", status).replace("Файл прочитан в UTF-8.", "Ошибка чтения файла.")
                log = LOG + last + C3
                data = self.invoke(DONE, log, 1)
                self.assertEqual(data["coverage"], {"total": 3, "checked": 3, "confirmed": 2})
                self.assertIn("missing_evidence", {i["code"] for i in data["issues"]})
                reopened = V2.replace("ready", "blocked")
                links = self.invoke(reopened, log, 0)["links"]
                self.assertEqual(next(i for i in links if i["criterion"] == "C2")["evidence"]["status"],
                                 status)
                restored = self.invoke(DONE, log + C2, 0, "--complete")
                self.assertEqual(restored["coverage"]["confirmed"], 3)

    def test_invalid_criterion_ids_in_plan(self):
        for replacement in ["C1", "C0", "C01", ""]:
            with self.subTest(new_id=replacement):
                self.invoke(V2.replace("C2", replacement), "", 1)

    def test_unknown_or_wrong_triple_even_when_other_records_cover_plan(self):
        for alternative in ["C9 · R1 · F1", "C1 · R2 · F1", "C1 · R1 · F2", "C1 · R2 · F2"]:
            with self.subTest(triple=alternative):
                bad = C1.replace("C1 · R1 · F1", alternative)
                log = LOG + bad
                issues = self.invoke(DONE, log, 1)["issues"]
                self.assertIn(("what_done.md", line_of(log, bad)),
                              {(Path(i["path"]).name, i["line"]) for i in issues})

    def test_malformed_record_cannot_preserve_a_previous_success(self):
        for bad in [C1.replace("pass", "unknown"), C1.replace(" → ", " "),
                    C1.replace("Прочитать файл", ""), C1.replace("Сохранён текст заметки.", "")]:
            with self.subTest(record=bad):
                self.invoke(DONE, LOG + bad, 1)

    def test_evidence_requires_a_real_check_and_observation(self):
        for field in ("Прочитать файл", "Сохранён текст заметки."):
            for value in ("...", "TODO", "<подсказка>", "OK", "`TODO`"):
                with self.subTest(field=field, value=value):
                    self.invoke(DONE, LOG.replace(field, value), 1)

    def test_code_and_comments_are_not_records(self):
        for example in ["<!--\n" + C2 + "-->\n", "```markdown\n" + C2 + "```\n",
                        "~~~\n" + C2 + "~~~\n", "    " + C2]:
            with self.subTest(example=example):
                self.invoke(DONE, C1 + C3 + example, 1)
                self.invoke(DONE, LOG + example.replace("pass", "fail"), 0)

    def test_commands_in_journal_are_text(self):
        log = LOG.replace("Прочитать файл", "`touch unwanted`")
        self.invoke(DONE, log, 0, "--complete")

    def test_combined_acceptance(self):
        combined = (DONE.split("## Требования")[0] + "## Требования и приёмка\n"
                    + "- [x] C1 · R1 · F1 — Файл содержит текст.\n\n"
                    + "## Фазы\n\n" + FIRST_PHASE.replace("[ ]", "[x]")
                    + DONE[DONE.index("## Финальные"):])
        data = self.invoke(combined, C1, 0, "--complete")
        self.assertEqual(data["coverage"], {"total": 1, "checked": 1, "confirmed": 1})
        self.invoke(combined, "", 1)
        repeated = combined.replace("## Фазы", "- [x] C2 · R1 · F1 — Файл в UTF-8.\n\n## Фазы")
        self.invoke(repeated, C1 + C2, 1)

    def test_v2_journal_required_and_utf8(self):
        for journal in (None, b"\xff"):
            with self.subTest(journal=journal):
                issues = self.invoke(V2, journal, 2)["issues"]
                self.assertIn("what_done.md", {Path(i["path"]).name for i in issues})

    def test_legacy_cannot_claim_verified_completion(self):
        v1 = PLAN.replace("ready", "done").replace("[ ]", "[x]")
        data = self.invoke(v1, None, 0)
        self.assertIsNone(data["coverage"])
        self.assertIs(data["complete"], False)
        for plan in (v1, v1.removeprefix(MARK)):
            with self.subTest(first_line=plan.splitlines()[0]):
                self.invoke(plan, LOG, 3, "--complete")

    def test_human_error_identifies_file_line_and_criterion(self):
        bad = C2.replace("C2", "C42")
        output = self.invoke(DONE, LOG + bad, 1, human=True)
        self.assertIn("what_done.md", output)
        self.assertRegex(output, rf"\b{line_of(LOG + bad, bad)}\b")
        self.assertIn("C42", output)

    def test_paired_templates_are_incomplete(self):
        assets = SCRIPT.parents[1] / "assets"
        plan = (assets / "plan.md").read_text(encoding="utf-8")
        journal = (assets / "what_done.md").read_text(encoding="utf-8")
        data = self.invoke(plan, journal, 1)
        self.assertIn("placeholder", {issue["code"] for issue in data["issues"]})
        self.assertTrue(all(Path(i["path"]).name == "plan.md" for i in data["issues"]))
        self.invoke(V2, journal, 0)
        self.invoke(DONE, journal, 1, "--complete")

    def test_markdown_and_punctuation_cannot_mask_empty_evidence(self):
        for text in ("`TODO`.", "**OK**.", "TODO…", "«ОК»", "[...]", "   — "):
            with self.subTest(text=text):
                self.invoke(DONE, LOG.replace("Сохранён текст заметки.", text), 1, "--complete")

    def test_only_separator_outside_inline_code_counts(self):
        cmd = '`printf "A → B"`'
        no_result = LOG.replace("Прочитать файл → Сохранён текст заметки.", cmd)
        self.invoke(DONE, no_result, 1, "--complete")
        log = LOG.replace("Прочитать файл", cmd)
        data = self.invoke(DONE, log, 0, "--complete")
        self.assertEqual(data["links"][0]["evidence"]["check"], cmd)

    def test_freeform_journal_paragraph(self):
        self.invoke(DONE, LOG + "Доказательство сохранено в отчёте.\n", 0, "--complete")

    def test_numbered_checklists_cannot_hide_work(self):
        for heading, row in [("## Критерии приёмки", "1. [ ] C4 · R1 · F1 — Другой критерий."),
                             ("## Финальные проверки", "1) [ ] Повторить проверку.")]:
            with self.subTest(row=row):
                self.invoke(DONE.replace(heading, heading + "\n" + row), LOG, 1, "--complete")

    def test_complete_mode_lists_unchecked_criteria(self):
        output = self.invoke(V2, "", 1, "--complete", human=True)
        for cid in ("C1", "C2", "C3"):
            self.assertIn(cid, output)

    def test_joined_attempts_cannot_hide_regression(self):
        combined = LOG.rstrip() + C3.replace("pass", "fail")
        self.invoke(DONE, combined, 1, "--complete")

    def test_damaged_failure_cannot_leave_a_green_journal(self):
        failure = "- Доказательство C3 · R2 · F2 · fail — Повторить поиск → Нет совпадений.\n"
        for row in [failure.replace("Доказательство", "Доказательство:"),
                    "Повторный запуск." + failure]:
            with self.subTest(row=row):
                journal = LOG + row
                data = self.invoke(DONE, journal, 1, "--complete")
                self.assertIn(("what_done.md", line_of(journal, row), "evidence_format"),
                              {(Path(i["path"]).name, i["line"], i["code"]) for i in data["issues"]})
                self.assertEqual(data["coverage"]["confirmed"], 2)

    def test_unclosed_markdown_cannot_hide_work_or_failures(self):
        for opening in ["<!--", "```text", "~~~"]:
            for plan, journal, name in [
                (DONE, LOG + opening + "\n" + C2.replace("pass", "fail"), "what_done.md"),
                (DONE + opening + "\n- [ ] Повторить запуск.", LOG, "plan.md"),
            ]:
                with self.subTest(opening=opening, name=name):
                    data = self.invoke(plan, journal, 1, "--complete")
                    self.assertIn((name, "markdown"),
                                  {(Path(i["path"]).name, i["code"]) for i in data["issues"]})

    def test_inline_triple_backticks_cannot_hide_failure(self):
        sample = "\n```пример```\n"
        self.invoke(DONE, LOG + sample, 0, "--complete")
        journal = LOG + sample + C3.replace("pass", "fail") + "\n```\n```код```\n```\n"
        data = self.invoke(DONE, journal, 1, "--complete")
        self.assertEqual(data["coverage"]["confirmed"], 2)

    def test_damaged_or_misplaced_requirement_cannot_disappear(self):
        text = "R6 — Проверить на Windows."
        original = "- R2 — Поиск по тексту."
        for prefix in ["\n1. ", "\n1) ", "- ", "\n## Дополнительно\n- "]:
            with self.subTest(prefix=prefix):
                plan = DONE.replace(original, original + prefix + text)
                data = self.invoke(plan, LOG, 1, "--complete")
                self.assertIn(("plan.md", line_of(plan, text), "requirement"),
                              {(Path(i["path"]).name, i["line"], i["code"]) for i in data["issues"]})

    def test_examples_are_not_damaged_records_or_requirements(self):
        def examples(row):
            return f"Пример `{row}`.\n<!--\n{row}\n-->\n```markdown\n{row}\n```\n"

        plan = DONE + "## Пояснения\nСвязь R1 с R2 описана выше.\n" + examples("- R6 — Проверить на Windows.")
        journal = LOG + "Результат C3 · R2 · F2 описан выше.\n" + examples(C3.strip().replace("pass", "fail"))
        self.invoke(plan, journal, 0, "--complete")

    def test_numbered_declarations_and_plain_references(self):
        for row in ["1. R3 - Проверить Windows.", "1) R3: Проверить Windows.", "2. R3 Уточнить размер."]:
            with self.subTest(row=row):
                plan = DONE.replace("## Требования", "## Требования\n" + row)
                self.invoke(plan, LOG, 1, "--complete")
        notes = "## Заметки\nРеализовать R1. R2 — во второй фазе. Диапазон R1-R2 — релиз 1.\n"
        self.invoke(DONE + notes, LOG, 0, "--complete")

    def test_inline_parameters_and_criterion_placeholders(self):
        log = LOG.replace("Прочитать файл", '`grep "<title>" index.html`')
        self.invoke(DONE, log, 0, "--complete")
        self.invoke(DONE.replace("Файл содержит текст.", "`TODO`."), LOG, 1, "--complete")

    def test_joined_checkboxes_cannot_hide_work(self):
        for plan in [DONE.rstrip() + "- [ ] Повторить запуск.",
                     DONE.replace("Файл в UTF-8.", "Файл в UTF-8.- [ ] C4 · R1 · F1 — Другой критерий."),
                     DONE.replace("Добавить поиск.", "Добавить поиск.- [ ] Еще одна проверка.")]:
            with self.subTest(plan=plan):
                self.invoke(plan, LOG, 1, "--complete")
        self.invoke(DONE.replace("Файл в UTF-8.", "Файл содержит пример `- [ ] C4`."), LOG, 0, "--complete")

    def test_malformed_record_retained_as_literal(self):
        typo = C1.replace("pass", "pas")
        self.invoke(DONE, C2 + C3 + typo + C1, 1, "--complete")
        self.invoke(DONE, C2 + C3 + "```text\n" + typo + "```\n" + C1, 0, "--complete")

    def test_criterion_outside_acceptance_is_not_a_final_check(self):
        criterion = next(row for row in DONE.splitlines() if row.startswith("- [x] C2"))
        rest = DONE.replace(criterion, "")
        for heading in ("", "## Дополнительно\n"):
            with self.subTest(section=heading):
                self.invoke(rest + heading + criterion, C1 + C3, 1, "--complete")
