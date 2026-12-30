"""Приёмка plan-v3 через публичный CLI, без Git и внешних зависимостей."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_evidence import C1, C2, C3, LOG, V2
from test_final_checks import READY
from test_plan import PLAN, SCRIPT


BASE_V3 = V2.replace("plan-v2", "plan-v3").replace("Найти текст", "По C3 — Найти текст")
V3 = BASE_V3.replace("## Требования", "## Поведение\n- R1,R2 · техническое · "
                     "Проверяем прежние контракты хранения и поиска.\n\n## Требования")
INIT = ("--init-scope", "--source", "Постановка №42")
RECORD = ("--record-change", "--source", "Решение владельца №43", "--reason", "Изменился формат")
EDIT = V3.replace("Файл в UTF-8.", "Файл в UTF-16.")
WITHOUT_C2 = V3.replace("- [ ] C2 · R1 · F1 — Файл в UTF-8.\n", "")
FRESH = C2.replace("UTF-8", "UTF-16").replace("· pass", "· v2 · pass")
ACTIVE = ["R1", "R2", "C1", "C2", "C3"]


def finish(plan):
    return plan.replace("ready", "done").replace("[ ]", "[x]")


def without_search(plan):
    """Drop requirement R2, the entire phase F2 and C3. Keep valid links."""
    first_phase = (plan.split("### F2.")[0].replace("- R2 — Поиск по тексту.\n", "")
                   .replace("R1,R2 ·", "R1 ·"))
    criteria = plan[plan.index("## Критерии приёмки"):plan.index("- [ ] C3")]
    return first_phase + criteria + "\n## Финальные проверки\n- [ ] По C1 — Прочитать файл.\n"


class ScopeCli(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        folder = self.root / "Моя задача"
        folder.mkdir()
        self.path = folder / "plan.md"
        self.journal = folder / "what_done.md"
        self.history = folder / "scope.jsonl"
        self.journal.write_text("", encoding="utf-8")

    def cli(self, plan, *flags, log=None, code=0, human=False):
        self.path.write_text(plan, encoding="utf-8")
        if log is not None:
            self.journal.write_text(log, encoding="utf-8")

        def files():
            return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

        before = files()
        args = [] if human else ["--json"]
        result = subprocess.run([sys.executable, "-I", "-B", "-S", SCRIPT, self.path, *flags, *args],
                                cwd=self.root, capture_output=True, encoding="utf-8", timeout=10)
        output = result.stdout + result.stderr
        self.assertIn(result.returncode, (code,) if isinstance(code, int) else code, output)
        after = files()
        if not result.returncode and ("--init-scope" in flags or "--record-change" in flags):
            self.assertTrue(after.pop(self.history).startswith(before.pop(self.history, b"")))
        self.assertEqual(before, after)
        if human:
            return output
        data = json.loads(result.stdout)
        if result.returncode:
            self.assertFalse(data["complete"])
            self.assertTrue(data["issues"])
        else:
            self.assertEqual(data["issues"], [])
        return data


class ScopeTest(ScopeCli):
    def test_baseline_and_progress(self):
        scope = self.cli(V3, *INIT)["scope"]
        self.assertEqual(scope["revision"], 1)
        self.assertRegex(scope["head"], "^[0-9a-f]{64}$")
        self.assertCountEqual(scope["initial"], ACTIVE)
        self.cli(V3, *INIT, code=(1, 2))
        partial = V3.replace("ready", "in_progress").replace("[ ] C1", "[x] C1")
        self.cli(partial, log=C1)
        data = self.cli(finish(V3), "--complete", "--scope-head", scope["head"], log=LOG)
        self.assertTrue(data["complete"])
        self.assertEqual(data["scope"]["pending"], [])
        self.assertEqual(data["scope"]["head"], scope["head"])
        self.assertCountEqual(data["scope"]["active"], ACTIVE)

    def test_initialization_requires_source_and_unstarted_task(self):
        draft = V3.replace("ready", "draft")
        self.cli(draft)
        self.cli(draft, "--require-scope", code=1)
        self.cli(V3, code=(1, 2))
        self.cli(V3, "--init-scope", code=(1, 2))
        for plan, log in [(draft, ""), (V3, C1), (V3.replace("По C3 — ", ""), ""),
                          (V3.replace("[ ] C1", "[x] C1"), C1), (finish(V3), LOG)]:
            with self.subTest(plan=plan[:100], log=log[:40]):
                self.cli(plan, *INIT, log=log, code=(1, 2))
        self.assertFalse(self.history.exists())

    def test_blocked_status_requires_an_initial_ready_snapshot(self):
        plan = V3 + "\n## Решения и открытые вопросы\n- Блокер — нет доступа к стенду.\n"
        self.cli(plan.replace("ready", "draft"))
        blocked = plan.replace("ready", "blocked")
        for flags, issue in [((), "scope_missing"), (INIT, "scope_change")]:
            with self.subTest(flags=flags):
                result = self.cli(blocked, *flags, code=1)
                self.assertIn(issue, {i["code"] for i in result["issues"]})
        self.assertFalse(self.history.exists())
        initial = self.cli(plan, *INIT)["scope"]
        result = self.cli(blocked, "--require-scope")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["scope"]["head"], initial["head"])

    def test_combined_acceptance_still_tracks_requirement_text(self):
        plan = (WITHOUT_C2.split("## Требования")[0]
                + "## Фазы" + WITHOUT_C2.split("## Фазы")[1].replace(
                    "## Критерии приёмки", "## Требования и приёмка"))
        self.cli(plan, *INIT)
        log = C1 + C3
        self.cli(finish(plan), "--complete", log=log)
        edit = plan.replace("Файл содержит текст.", "Файл существует.")
        pending = self.cli(finish(edit), "--complete", code=1)["scope"]["pending"]
        self.assertCountEqual([row["id"] for row in pending], ["C1", "R1"])

    def test_legacy_and_marker_downgrade(self):
        for plan in [PLAN, READY]:
            self.cli(plan)
            self.cli(plan, "--require-scope", code=(1, 3))
        self.cli(V3, *INIT)
        self.cli(finish(READY), "--complete", log=LOG, code=1)

    def test_unrecorded_edits_including_joint_deletion(self):
        self.cli(V3, *INIT)
        for old, new in [("Сохранять заметки на диске.", "Только поиск."),
                         ("Сохранение текста.", "Наличие файла."),
                         ("Файл в UTF-8.", "Любая кодировка."),
                         ("Открыть файл.", "Сверить название."),
                         ("Найти текст после перезапуска.", "Запустить поиск.")]:
            with self.subTest(field=old):
                changed = V3.replace(old, new)
                self.cli(changed, code=1)
                self.cli(finish(changed), "--complete", log=LOG, code=1)
        plan = finish(WITHOUT_C2)
        data = self.cli(plan, "--complete", log=LOG.replace(C2, ""), code=1)
        self.assertIn("C2", {item["id"] for item in data["scope"]["pending"]})
        self.assertIn("C2", self.cli(plan, code=1, human=True))
        self.cli(plan, *RECORD, code=1)
        data = self.cli(finish(without_search(V3)), "--complete", log=LOG.replace(C3, ""), code=1)
        self.assertIn("R2", {item["id"] for item in data["scope"]["pending"]})

    def test_change_needs_source_and_reason_and_preserves_history(self):
        first = self.cli(V3, *INIT)["scope"]
        for args in [RECORD[:3], (RECORD[0], *RECORD[3:]), (*RECORD[:4], " ")]:
            with self.subTest(flags=args):
                self.cli(EDIT, *args, code=(1, 2))
        self.cli(EDIT, *RECORD)
        current = self.cli(EDIT)["scope"]
        self.assertEqual(current["revision"], 2)
        self.assertNotEqual(first["head"], current["head"])
        self.assertIn("C2", current["changed"])
        self.assertIn("C2", self.cli(EDIT, human=True))
        self.cli(EDIT, "--scope-head", first["head"], code=1)
        records = [json.loads(row) for row in self.history.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(records), 2)
        for record, values in zip(records, [(INIT[-1], "UTF-8"), (RECORD[2], RECORD[4], "UTF-16")]):
            text = json.dumps(record, ensure_ascii=False)
            self.assertRegex(text, r"\d{4}-\d{2}-\d{2}")
            for value in values:
                self.assertIn(value, text)

    def test_continuations_cannot_hide_new_conditions(self):
        self.cli(V3, *INIT)
        for field in ("Сохранение текста.", "Файл в UTF-8.", "Открыть файл.", "Найти текст после перезапуска."):
            for extra in ("  Проверить и на MacBook.", "    Проверить и на MacBook.", "  - Запустить на macOS."):
                with self.subTest(field=field, extra=extra):
                    plan = V3.replace(field, field + "\n" + extra)
                    data = self.cli(finish(plan), "--complete", log=LOG, code=1)
                    self.assertIn("scope_format", {i["code"] for i in data["issues"]})
                    self.cli(plan, *RECORD, code=1)
        examples = V3.replace("Открыть файл.", "Открыть файл.\n\n    Образец кода.\n\n```\nПример.\n```")
        self.cli(finish(examples), "--complete", log=LOG)

    def test_archive_cannot_hide_a_malformed_attempt(self):
        self.cli(V3, *INIT)
        broken = LOG.replace("Проверить кодировку → Файл прочитан в UTF-8.", "TODO")
        for plan, extra in [(WITHOUT_C2, ("--cancel", "C2")), (EDIT, ())]:
            data = self.cli(plan, *RECORD, *extra, log=broken, code=1)
            self.assertIn("evidence_content", {i["code"] for i in data["issues"]})

    def test_goal_continuation_is_not_a_code_example(self):
        goal = "Сохранять заметки на диске."
        original = V3.replace(goal, goal + "\n    В исходном регистре.\n    Вместе с заголовком.")
        self.cli(original, *INIT)
        edit = original.replace("Вместе с заголовком.", "Без заголовка.")
        result = self.cli(finish(edit), "--complete", log=LOG, code=1)
        self.assertEqual([it["id"] for it in result["scope"]["pending"]], ["goal"])
        self.assertCountEqual(result["scope"]["stale"], ["C1", "C2", "C3"])
        example = original.replace(goal, "\n    Пример кода.\n\n" + goal)
        self.cli(finish(example), "--complete", log=LOG)

    def test_drift_report_survives_structure_errors(self):
        self.cli(V3, *INIT)
        incomplete = EDIT.replace("## Цель и границы", "## Контекст")
        result = self.cli(incomplete, code=1)
        self.assertEqual({i["id"] for i in result["scope"]["pending"]}, {"goal", "C2"})

    def test_new_requirement_cannot_arrive_already_proven(self):
        self.cli(V3, *INIT)
        added = (V3.replace("## Фазы", "- R3 — Записать автора.\n\n## Фазы")
                 .replace("R1,R2 ·", "R1,R2,R3 ·")
                 .replace("Основание — R1", "Основание — R1, R3")
                 .replace("## Финальные", "- [ ] C4 · R3 · F1 — Имя автора сохранено.\n\n## Финальные"))
        proof = "- Доказательство C4 · R3 · F1 · v2 · pass — Прочитать файл → Имя автора найдено.\n"
        pending = self.cli(added, code=1)["scope"]["pending"]
        self.assertTrue({"R3", "C4"} <= {row["id"] for row in pending})
        self.cli(added, *RECORD, log=proof, code=1)
        self.cli(added, *RECORD, log="")
        self.cli(finish(added), "--complete", log=LOG + proof.replace("v2 · ", ""), code=1)
        scope = self.cli(finish(added), "--complete", log=LOG + proof)["scope"]
        self.assertCountEqual(scope["added"], ["C4", "R3"])
        self.assertCountEqual(scope["initial"], ACTIVE)

    def test_broken_history_never_becomes_a_new_baseline(self):
        self.cli(V3, *INIT)
        self.cli(EDIT, *RECORD)
        baseline, delta = self.history.read_bytes().splitlines(keepends=True)
        for damaged in [b"", b"{}\n", baseline.replace(b"UTF-8", b"ASCII") + delta,
                        b'{"revision":7,' + baseline[1:] + delta, delta, baseline + delta + delta, baseline + b"{"]:
            with self.subTest(corruption=damaged[:20]):
                self.history.write_bytes(damaged)
                self.cli(EDIT, code=(1, 2))
                self.cli(EDIT, *INIT, code=(1, 2))

    def test_changed_criterion_needs_new_attempt_even_after_reverting(self):
        self.cli(V3, *INIT)
        self.cli(finish(V3), "--complete", log=LOG)
        self.cli(finish(EDIT), *RECORD, code=1)
        self.cli(EDIT, *RECORD)
        stale = self.cli(finish(EDIT), "--complete", code=1)
        self.assertEqual(stale["scope"]["stale"], ["C2"])
        self.assertEqual(stale["coverage"]["confirmed"], 2)
        self.cli(finish(EDIT), "--complete", log=LOG + FRESH)
        self.cli(V3, *RECORD)
        self.cli(finish(V3), "--complete", code=1)
        self.cli(finish(V3), "--complete", log=LOG + FRESH + C2, code=1)
        self.cli(finish(V3), "--complete", log=LOG + FRESH + C2.replace("· pass", "· v3 · pass"))

    def test_delayed_agent_result_must_match_tested_revision(self):
        self.cli(V3, *INIT)
        changed = V3.replace("Сохранение текста.", "Сохранение текста с проверкой прав.")
        head = self.cli(changed, *RECORD)["scope"]["head"]
        for late in (LOG, LOG.replace("· pass", "· v1 · pass")):
            data = self.cli(finish(changed), "--complete", "--scope-head", head, log=late, code=1)
            self.assertCountEqual(data["scope"]["stale"], ["C1", "C2"])
            self.assertEqual(data["coverage"]["confirmed"], 1)
        fresh = (C1 + C2).replace("· pass", "· v2 · pass")
        result = self.cli(finish(changed), "--complete", log=LOG + fresh)
        self.assertEqual([link["evidence"]["revision"] for link in result["links"]], [2, 2, 1])
        self.cli(finish(changed), "--complete", log=LOG + fresh + C1.replace("pass", "fail"), code=1)

    def test_delayed_pass_does_not_replace_a_current_result(self):
        self.cli(V3, *INIT)
        self.cli(EDIT, *RECORD)
        late = C2.replace("· pass", "· v1 · pass")
        for status in ("pass", "fail"):
            log = LOG + FRESH.replace("pass", status) + late
            data = self.cli(finish(EDIT), "--complete", log=log, code=int(status != "pass"))
            self.assertEqual(data["scope"]["stale"], [])
            evidence = data["links"][1]["evidence"]
            self.assertEqual((evidence["revision"], evidence["status"]), (2, status))

    def test_future_revision_cannot_be_preloaded(self):
        self.cli(V3, *INIT)
        self.cli(V3, log=FRESH, code=1)
        self.cli(EDIT, *RECORD, log=FRESH, code=1)
        self.cli(V3, log=C1.replace("· pass", "· v1 · pass"))
        self.cli(V3, log=LOG + "C1 · R1 · F1 · v1 · fail — Сбой.\n", code=1)

    def test_only_affected_criteria_require_fresh_checks(self):
        self.cli(V3, *INIT)
        updated = V3
        history = LOG
        for old, new, stale, fresh in [
            ("Сохранение текста.", "Сохранение текста заметки.", ["C1", "C2"], C1 + C2),
            ("Открыть файл.", "Прочитать файл.", ["C1", "C2"], C1 + C2),
            ("Найти текст после перезапуска.", "Повторить поиск после запуска.", ["C3"], C3),
        ]:
            with self.subTest(changed=old):
                updated = updated.replace(old, new)
                self.cli(updated, *RECORD, log=history)
                report = self.cli(finish(updated), "--complete", code=1)
                self.assertCountEqual(report["scope"]["stale"], stale)
                history += fresh.replace("· pass", f"· v{report['scope']['revision']} · pass")
                self.cli(finish(updated), "--complete", log=history)

    def test_cancel_and_prohibit_reuse_or_rebinding(self):
        self.cli(V3, *INIT)
        moved = V3.replace("C2 · R1 · F1", "C2 · R2 · F2")
        self.cli(moved, *RECORD, code=1)
        self.cli(WITHOUT_C2, *RECORD, "--cancel", "C2", log=LOG)
        data = self.cli(finish(WITHOUT_C2), "--complete")
        self.assertEqual(data["scope"]["retired"]["C2"]["status"], "cancelled")
        self.assertEqual(data["coverage"], {"total": 2, "checked": 2, "confirmed": 2})
        self.cli(V3, *RECORD, code=1)
        self.cli(WITHOUT_C2, log=LOG + C2, code=1)
        self.cli(WITHOUT_C2, log=LOG.replace(C2, ""), code=1)

    def test_supersede_and_defer_without_losing_old_entries(self):
        self.cli(V3, *INIT)
        self.cli(WITHOUT_C2, *RECORD, "--supersede", "C2=C1", code=1)
        for target in ("TODO", "?", "...", "---"):
            self.cli(WITHOUT_C2, *RECORD, "--defer", "C2=" + target, code=1)
        updated = EDIT.replace("C2 ·", "C4 ·")
        self.cli(updated, code=1)
        self.cli(updated, *RECORD, "--supersede", "C2=C9", code=1)
        self.cli(updated, *RECORD, "--supersede", "C2=C4", log=LOG)
        history = LOG + FRESH.replace("C2 ·", "C4 ·")
        scope = self.cli(finish(updated), "--complete", log=history)["scope"]
        self.assertIn("C4", scope["added"])
        self.assertEqual(scope["retired"]["C2"]["status"], "superseded")
        self.assertEqual(scope["retired"]["C2"]["target"], "C4")
        shorter = without_search(updated)
        self.cli(shorter, *RECORD, code=1)
        self.cli(shorter, *RECORD, "--defer", "R2=TASK-72")
        fresh = C1.replace("· pass", "· v3 · pass") + FRESH.replace("C2 ·", "C4 ·")
        scope = self.cli(finish(shorter), "--complete", log=history + fresh)["scope"]
        self.assertEqual(scope["retired"]["R2"]["status"], "deferred")
        self.assertEqual(scope["retired"]["R2"]["target"], "TASK-72")
        self.assertCountEqual(scope["retired"], ["R2", "C2", "C3"])
        self.assertCountEqual(scope["active"], ["R1", "C1", "C4"])
        self.cli(updated, *RECORD, code=1)
