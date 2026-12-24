"""Приёмка расширения v2 через CLI с проверкой старых документов."""
from test_evidence import C3, DONE, LOG, V2, EvidenceCli
from test_plan import line_of


MARKER = "<!-- devflow:final-links -->"
FINAL = "Найти текст после перезапуска."
LINK = "По C3 — " + FINAL
OLD = DONE.replace(FINAL, LINK)
LINKED = OLD.replace("# План", MARKER + "\n# План")
READY = V2.replace("# План", MARKER + "\n# План").replace(FINAL, LINK)


class FinalChecksTest(EvidenceCli):
    def test_checked_link_and_report(self):
        for plan in [LINKED, OLD]:
            data = self.invoke(plan, LOG, 0, "--complete")
            self.assertEqual(data["final_checks"], [
                {"line": line_of(plan, LINK), "criterion": "C3", "checked": True}])
            self.assertEqual(data["verification_scope"], "structure_and_journal")
        output = self.invoke(LINKED, LOG, 0, "--complete", human=True)
        self.assertIn("по журналу", output.lower())
        self.assertIn("не проверя", output.lower())
        self.assertNotIn("Выполнение подтверждено", output)

    def test_old_v2_requires_manual_review_of_unlinked_finals(self):
        data = self.invoke(DONE, LOG, 0, "--complete")
        self.assertEqual(data["final_checks"], [
            {"line": line_of(DONE, FINAL), "criterion": None, "checked": True}])
        output = self.invoke(DONE, LOG, 0, "--complete", human=True)
        self.assertIn("вручную", output)

    def test_unlinked_mixed_malformed_and_duplicate(self):
        for plan in [LINKED.replace(LINK, FINAL), LINKED + "- [x] Проверить версию.\n",
                     OLD + "- [x] Проверить версию.\n",
                     LINKED + "- [x] По C3 — Другой тест.\n",
                     OLD.replace("По C3", "По C03"), LINKED.replace("По C3", "По C45"),
                     LINKED.replace(LINK, "По C3 — TODO")]:
            with self.subTest(plan=plan):
                data = self.invoke(plan, LOG, 1, "--complete")
                self.assertTrue(any(i["code"] in ("final_link", "empty") for i in data["issues"]))

    def test_open_link_valid_until_checked(self):
        self.invoke(READY, "", 0)
        self.invoke(READY.replace("По C3", "По C49"), "", 1)
        checked = READY.replace("[ ] По C3", "[x] По C3")
        data = self.invoke(checked, LOG, 1)
        self.assertIn(("final_link", line_of(checked, LINK)),
                      {(i["code"], i["line"]) for i in data["issues"]})
        self.invoke(checked.replace("[ ] C3", "[x] C3"), C3, 0)

    def test_comment_cannot_disable_final_links(self):
        plan = LINKED.replace(MARKER, "<!-- пояснение -->\n" + MARKER).replace(LINK, FINAL)
        data = self.invoke(plan, LOG, 1, "--complete")
        self.assertIn("final_link", {i["code"] for i in data["issues"]})
        for sample in ["`" + MARKER + "`", "```markdown\n" + MARKER + "\n```"]:
            self.invoke(DONE + sample, LOG, 0, "--complete")

    def test_latest_attempt_of_referenced_criterion_matters(self):
        for outcome in ("fail", "blocked", "revoked"):
            data = self.invoke(LINKED, LOG + C3.replace("pass", outcome), 1, "--complete")
            self.assertIn("missing_evidence", {i["code"] for i in data["issues"]})
        self.invoke(LINKED, LOG.replace(C3, ""), 1, "--complete")

    def test_passing_recovery_cannot_clear_a_failed_review(self):
        plan = (LINKED.replace("Файл содержит текст.", "Ревью без блокирующих замечаний.")
                .replace("Файл в UTF-8.", "Прежняя версия восстановлена.")
                + "- [x] По C1 — Ревью.\n- [x] По C2 — Восстановление.\n")
        journal = ("- Доказательство C1 · R1 · F1 · fail — Ревью → Обнаружен блокирующий дефект.\n"
                   "- Доказательство C2 · R1 · F1 · pass — Проверить возврат → Прежняя версия запущена.\n"
                   + C3)
        data = self.invoke(plan, journal, 1, "--complete")
        self.assertEqual([(i["code"], i["line"]) for i in data["issues"]],
                         [("missing_evidence", line_of(plan, "C1 · R1"))])
        self.assertEqual(data["coverage"]["confirmed"], 2)
