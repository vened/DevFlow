"""Порядок доставки отчётов разных исполнителей в журнал v3."""
from itertools import permutations, product

from test_scope import C1, C3, EDIT, FRESH, INIT, LOG, RECORD, V3, ScopeCli, finish


NEGATIVE = ("fail", "blocked", "revoked")
OLD = (C1, C1.replace("· pass", "· v1 · pass"))
CURRENT = C1.replace("· pass", "· v2 · pass")


def negative(status, revision):
    return (f"- Доказательство C1 · R1 · F1 · v{revision} · {status} — "
            "Открыть файл → Текст заметки недоступен.\n")


class ReportOrderTest(ScopeCli):
    def setUp(self):
        super().setUp()
        self.cli(V3, *INIT)
        # Условия C1 и C3 прежние. Затронут только C2, его проверили заново.
        head = self.cli(EDIT, *RECORD)["scope"]["head"]
        self.flags = ("--complete", "--require-scope", "--scope-head", head)

    def check_attempts(self, attempts, success):
        data = self.cli(finish(EDIT), *self.flags, log=C3 + FRESH + attempts, code=0 if success else 1)
        self.assertEqual(data["coverage"]["confirmed"], 3 if success else 2)
        self.assertEqual(data["scope"]["required_revision"], {"C1": 2, "C2": 2, "C3": 1})
        if success:
            self.assertEqual(data["links"][0]["evidence"]["revision"], 2)
        return data

    def test_old_success_cannot_clear_a_negative_report_delivered_in_v2(self):
        for status, revision, old in product(NEGATIVE, (1, 2), OLD):
            with self.subTest(status=status, revision=revision, old=old):
                result = self.check_attempts(negative(status, revision) + old, False)
                self.assertIn(result["links"][0]["evidence"]["status"], NEGATIVE)

    def test_all_orders_of_negative_old_and_current_success(self):
        for status, old in product(NEGATIVE, OLD):
            problem = negative(status, 2)
            for order in permutations((old, CURRENT, problem)):
                with self.subTest(status=status, order=order):
                    recovered = order.index(CURRENT) > order.index(problem)
                    result = self.check_attempts("".join(order), recovered)
                    self.assertEqual(result["links"][0]["evidence"]["status"], "pass" if recovered else status)

    def test_replay_uses_the_revision_when_each_report_arrived(self):
        # Порог от отказа в v2 переживает регистрацию v3. Уже пройденный
        # в v2 повтор тоже сохраняется, даже если его строка последняя перед v3.
        second = C3 + FRESH + negative("fail", 2) + CURRENT
        third = EDIT.replace("Файл в UTF-16.", "Файл в UTF-32.")
        self.cli(third, *RECORD, log=second)
        log = second + FRESH.replace("UTF-16", "UTF-32").replace("v2", "v3")
        data = self.cli(finish(third), "--complete", log=log + OLD[1])
        self.assertEqual(data["scope"]["required_revision"], {"C1": 2, "C2": 3, "C3": 1})
        self.assertEqual(data["links"][0]["evidence"]["revision"], 2)
        retry = log + negative("blocked", 1) + CURRENT
        self.cli(finish(third), "--complete", log=retry, code=1)
        self.cli(finish(third), "--complete", log=retry + CURRENT.replace("v2", "v3"))

    def test_success_without_new_failure_survives_unrelated_change(self):
        data = self.cli(finish(EDIT), *self.flags, log=LOG + FRESH)
        self.assertEqual(data["scope"]["required_revision"]["C1"], 1)
        self.assertEqual(data["links"][0]["evidence"]["revision"], 1)

    def test_indented_attempt_is_not_a_code_sample_after_a_list_item(self):
        for indent, attempt in product(("  ", "    ", "\t"), (negative("fail", 2), CURRENT)):
            with self.subTest(indent=indent, attempt=attempt):
                log = C3 + FRESH + CURRENT + indent + attempt
                data = self.cli(finish(EDIT), *self.flags, log=log, code=1)
                self.assertIn(("evidence_format", 4), {(i["code"], i["line"]) for i in data["issues"]})
                self.assertEqual(data["coverage"]["confirmed"], 2)

    def test_code_examples_remain_inert(self):
        example = negative("fail", 2)
        for sample in ("\n    " + example, "\n\t" + example, "```markdown\n" + example + "```\n"):
            self.cli(finish(EDIT), *self.flags, log=LOG + FRESH + sample)
