"""Обязательное описание поведения в новых планах v3 через публичный CLI."""
import unittest

import test_behavior
from test_catalog import FEATURE, RU
from test_scope import BASE_V3, C1, C2, INIT, LOG, RECORD, finish


R1 = "- R1 · основной S1 · отказы S2"
R2 = "- R2 · основной S3 · без отказов · Подсчёт определён и для пустого списка."
TECH = "- R1,R2 · техническое · Только переименование внутренних функций."
LINKED = (BASE_V3.replace("Файл содержит текст.", "[S1] Файл содержит текст.")
          .replace("Файл в UTF-8.", "[S2] Файл в UTF-8.")
          .replace("Слово найдено.", "[S3] Слово найдено."))


def classified(plan, *rows):
    return plan + "\n## Поведение\n" + "\n".join(rows) + "\n"


PLAN = classified(LINKED, R1, R2)

# Строка scope.jsonl для BASE_V3, записанная CLI 0.7.0 после --init-scope.
OLD_SCOPE = (
    '{"date":"2026-12-30T21:26:20.282563+00:00","hash":"5dcc2c288bb172da23861141a3edff6c1527f8cf4452dcbd22a104de1cd0b585",'
    '"items":{"C1":{"final":null,"phase":"F1","requirement":"R1","text":"Файл содержит текст."},'
    '"C2":{"final":null,"phase":"F1","requirement":"R1","text":"Файл в UTF-8."},'
    '"C3":{"final":"Найти текст после перезапуска.","phase":"F2","requirement":"R2","text":"Слово найдено."},'
    '"F1":{"check":"Открыть файл.","dependencies":[],"ready":"Данные на диске."},'
    '"F2":{"check":"Найти слово.","dependencies":["F1"],"ready":"Выведены совпадения."},'
    '"R1":"Сохранение текста.","R2":"Поиск по тексту.","goal":"Сохранять заметки на диске."},'
    '"journal_hash":"4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945","journal_lines":0,'
    '"previous":null,"reason":"Исходная постановка","retired":{},"revision":1,"source":"Постановка №42"}\n'
)


class RequiredBehavior(unittest.TestCase):
    setUp = test_behavior.BehaviorPlan.setUp
    invoke = test_behavior.BehaviorPlan.invoke

    def reject(self, plan, *, code=1, isolated=False):
        data = self.invoke(plan, *INIT, code=code, isolated=isolated)
        self.assertTrue(data["issues"])
        self.assertFalse(self.history.exists())

    def test_links_are_combined_per_requirement(self):
        data = self.invoke(PLAN, *INIT)
        self.assertEqual([link["scenarios"] for link in data["links"]], [["S1"], ["S2"], ["S3"]])
        self.journal.write_text(LOG, encoding="utf-8")
        self.assertTrue(self.invoke(finish(PLAN), "--complete")["complete"])

    def test_multiple_scenarios_and_technical_requirement(self):
        base = LINKED.replace("[S2]", "[run] [S2,S3]").replace("[S3] ", "")
        plan = classified(base, R1 + ",S3", TECH.replace("R1,R2", "R2"))
        self.reject(plan, code=2, isolated=True)
        self.invoke(plan, *INIT)
        self.invoke(plan.replace("основной S1 · отказы S2,S3", "основной S1,S2 · отказы S3"), *RECORD)

    def test_technical_group_needs_no_parser(self):
        self.en.unlink()
        (self.directory / "ru.feature").unlink()
        self.directory.rmdir()
        self.invoke(classified(BASE_V3, TECH), *INIT, isolated=True)

    def test_missing_duplicate_or_unknown_requirement(self):
        for rows in ((), (R1,), (R1, R2, R1), (R1, R2, "- R9 · техническое · Переименование.")):
            with self.subTest(rows=rows):
                self.reject(classified(LINKED, *rows))
        self.reject(BASE_V3)
        self.reject(LINKED)
        self.reject(classified(LINKED, R1, "  " + R2))
        self.reject(classified(BASE_V3, TECH, TECH.replace("R1,R2", "R2")))
        both = LINKED.replace("[S3]", "[S1,S2]")
        self.reject(classified(both, R1.replace("R1", "R1,R2")))

    def test_main_and_failures_are_distinct_and_explicit(self):
        for row in ("- R1 · основной S1,S2", "- R1 · отказы S1,S2",
                    "- R1 · основной S1,S1 · отказы S2", R1 + ",S2", R1 + ",S1"):
            with self.subTest(row=row):
                self.reject(classified(LINKED, row, R2))

    def test_exceptions_need_reasons(self):
        for suffix in ("", " · ", " · TODO", " · Не применимо.", " · Без отказов"):
            with self.subTest(suffix=suffix):
                self.reject(classified(LINKED, R1, "- R2 · основной S3 · без отказов" + suffix))
                self.reject(classified(BASE_V3, "- R1,R2 · техническое" + suffix))

    def test_links_must_match_declared_scenarios_for_each_requirement(self):
        for old, new in (("[S1] ", ""), ("[S2] ", ""), ("[S2]", "[S2,S3]"),
                         ("отказы S2", "отказы S2,S3"), ("S2", "S99")):
            with self.subTest(old=old, new=new):
                self.reject(PLAN.replace(old, new))
        # Набор S всего плана не изменился, но у каждого требования чужая ссылка.
        self.reject(PLAN.replace("[S2]", "[S3]").replace("[S3] Слово", "[S2] Слово"))

    def test_each_outcome_needs_a_then_step(self):
        self.en.write_text(FEATURE.replace("Then both appear", "When reading Then"), encoding="utf-8")
        self.reject(PLAN)
        self.en.write_text(FEATURE.replace("Then I see", "And I see"), encoding="utf-8")
        self.reject(PLAN)
        self.en.write_text(FEATURE, encoding="utf-8")
        (self.directory / "ru.feature").write_text(RU.replace("Тогда найдено", "Когда найдено"), encoding="utf-8")
        self.reject(PLAN)

    def test_change_cannot_remove_or_weaken_required_links(self):
        self.invoke(PLAN, *INIT)
        before = self.history.read_bytes()
        for changed in (LINKED, PLAN.replace("[S2] ", ""), PLAN.replace(R2, "")):
            self.invoke(changed, *RECORD, code=1)
            self.assertEqual(self.history.read_bytes(), before)

    def test_switching_roles_requires_new_evidence_only_for_that_requirement(self):
        self.invoke(PLAN, *INIT)
        self.journal.write_text(LOG, encoding="utf-8")
        changed = PLAN.replace(R1, "- R1 · основной S2 · отказы S1")
        self.invoke(finish(changed), "--complete", code=1)
        self.invoke(changed, *RECORD)
        data = self.invoke(finish(changed), "--complete", code=1)
        self.assertCountEqual(data["scope"]["stale"], ["C1", "C2"])
        self.assertEqual(data["coverage"]["confirmed"], 1)
        with self.journal.open("a", encoding="utf-8") as log:
            log.write((C1 + C2).replace("· pass", "· v2 · pass"))
        self.assertTrue(self.invoke(finish(changed), "--complete")["complete"])

    def test_old_behavior_notes_do_not_opt_in(self):
        self.history.write_text(OLD_SCOPE, encoding="utf-8")
        self.journal.write_text(LOG, encoding="utf-8")
        plan = classified(BASE_V3, "- R1 · После сохранения появляется уведомление.",
                          "- R2 · основной сценарий поиска уже работает.")
        data = self.invoke(finish(plan), "--complete", "--require-scope", isolated=True)
        self.assertTrue(data["complete"])
        # A partial opt-in must be detected even when the planner aligns columns.
        for row in (R1, "-  R1  ·  основной  S1  ·  отказы S2", "-  R1 · техническое · Только имена."):
            result = self.invoke(finish(classified(BASE_V3, row)), "--complete", isolated=True, code=1)
            self.assertIn("behavior_required", {i["code"] for i in result["issues"]})
        self.assertEqual(self.history.read_text(encoding="utf-8"), OLD_SCOPE)

    def test_old_scope_can_opt_in_but_cannot_drop_classification(self):
        self.history.write_text(OLD_SCOPE, encoding="utf-8")
        self.journal.write_text(LOG, encoding="utf-8")
        self.assertTrue(self.invoke(finish(BASE_V3), "--complete", isolated=True)["complete"])
        plan = classified(BASE_V3, TECH)
        self.invoke(plan, code=1)
        self.assertEqual(self.history.read_text(encoding="utf-8"), OLD_SCOPE)
        scope = self.invoke(plan, *RECORD)["scope"]
        self.assertEqual(scope["revision"], 2)
        self.assertCountEqual(scope["stale"], ["C1", "C2", "C3"])
        before = self.history.read_bytes()
        self.assertTrue(before.startswith(OLD_SCOPE.encode("utf-8")))
        self.invoke(BASE_V3, *RECORD, code=1)
        self.assertEqual(self.history.read_bytes(), before)
