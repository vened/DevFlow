"""Публичный CLI бэклога. Все проекты и ветки существуют только во временной копии."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "plugins/devflow/skills/backlog/scripts/backlog.py"


class BacklogCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "Проект с пробелами"
        self.root.mkdir()
        self.path = self.root / "docs/backlog.md"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def plan(self, number, status, title="Поиск"):
        path = self.root / f"docs/tasks/{number}-search/plan.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# План — {title}\n\n## Статус\n{status}\n", encoding="utf-8")
        return path

    def cli(self, *args, code=0, human=False):
        def snapshot():
            return {p: p.read_bytes() for p in self.root.rglob("*")
                    if ".git" not in p.parts and p.is_file()}

        before = snapshot()
        command = [sys.executable, "-I", "-S", "-B", SCRIPT, self.path, *args]
        if not human:
            command.append("--json")
        run = subprocess.run(command, cwd=self.root.parent, env=self.env, capture_output=True,
                             encoding="utf-8", timeout=10)
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        after = snapshot()
        if not code and ("--add" in args or "--edit" in args or "--link-plan" in args):
            self.assertIn(self.path, after)
            before.pop(self.path, None)
            after.pop(self.path)
        self.assertEqual(before, after)
        if human:
            return run.stdout
        data = json.loads(run.stdout)
        self.assertEqual(data["result"], ("valid", "invalid", "error")[code])
        if code:
            self.assertTrue(data["message"])
        return data

    def add(self, title, *options, code=0):
        self.cli("--add", title, "--source", "Аудит A-12", "--result", "Данные сохраняются",
                 *options, code=code)

    def ids(self, *args):
        return [item["id"] for item in self.cli(*args)["items"]]

    def test_select_last_then_first_without_starting_either(self):
        self.assertEqual(self.cli("--next-id")["next_id"], 1)
        self.add("Заметки", "--priority", "P0")
        self.add("Синхронизация")
        self.add("Экспорт", "--priority", "P3", "--related", "1")
        self.assertCountEqual(self.ids(), [1, 2, 3])
        for ref in ("3", "№3", "#3", "эКСПОРТ"):
            self.assertEqual(self.ids("--select", ref), [3])
        self.assertEqual(self.cli("--select", "3")["items"][0]["action"], "planning")
        self.assertEqual(self.ids("--select", "3", "1"), [3, 1])
        self.assertEqual(self.ids("--select", "1"), [1])
        self.cli("--select", "Эксп", code=1)
        self.cli("--select", "3", "--select", "1", code=2)
        self.cli("--edit", "3", "--depends", "1", "--depends=2", code=2)
        self.cli("--select", "#9", code=1)
        self.cli("--select", code=2)
        self.assertFalse((self.root / "docs/tasks").exists())
        text = self.cli(human=True)
        self.assertIn("Экспорт", text)
        self.assertNotIn("Данные сохраняются", text)
        item = self.cli("--show", "#2")["items"][0]
        self.assertEqual((item["id"], item["status"], item["type"], item["priority"], item["plan"]),
                         (2, "backlog", "feature", "P2", None))
        self.assertEqual(item["source"], "Аудит A-12")
        self.assertEqual(item["result"], "Данные сохраняются")

    def test_pause_resume_and_link_to_live_plan(self):
        self.add("Первая")
        self.cli("--edit", "1", "--title", "Поиск", "--priority", "P1", "--state", "paused")
        self.cli("--select", "1", code=1)
        self.assertEqual(self.ids("--available"), [])
        self.cli("--edit", "1", "--state", "backlog")
        self.assertEqual(self.ids("--select", "Поиск"), [1])
        self.cli("--edit", "1", "--state", "plan", code=1)
        plan = self.plan(1, "ready")
        plan.with_name("what_done.md").write_text("# Журнал\n", encoding="utf-8")
        self.cli("--edit", "1", "--state", "plan")
        for status in ("ready", "in_progress"):
            self.plan(1, status)
            item = self.cli("--select", "1")["items"][0]
            self.assertEqual(item["status"], status)
            self.assertEqual(item["action"], "dev")
            self.assertEqual(item["plan"], plan.relative_to(self.root).as_posix())
        self.cli("--edit", "1", "--state", "paused")
        self.cli("--select", "1", code=1)
        self.cli("--edit", "1", "--state", "plan")
        self.assertEqual(self.cli("--show", "1")["items"][0]["status"], "in_progress")
        self.plan(1, "done")
        self.assertEqual(self.ids(), [])
        self.assertEqual(self.ids("--all"), [1])
        self.cli("--select", "1", code=1)

    def test_dependencies_cycles_and_failed_edits(self):
        self.cli("--add", "Без источника", code=2)
        self.add("Неизвестная связь", "--depends", "10", code=1)
        self.assertFalse(self.path.exists())
        self.add("Хранилище")
        self.add("Запись", "--depends", "1")
        self.add("Отчёт", "--depends", "2,1")
        self.cli("--check")
        self.assertCountEqual(self.cli("--show", "3")["items"][0]["blocked_by"], [1, 2])
        self.cli("--edit", "1", "--depends", "3", code=1)
        self.cli("--select", "2", code=1)
        self.assertEqual(self.ids("--available"), [1])
        self.plan(1, "done")
        self.cli("--edit", "1", "--state", "plan")
        self.assertEqual(self.ids("--available"), [2])
        self.cli("--edit", "3", "--depends", "-")
        self.assertEqual(self.ids("--select", "3", "2"), [3, 2])
        self.cli("--edit", "3", "--state", "cancelled")
        self.cli("--select", "3", code=1)
        self.assertEqual(self.cli("--next-id")["next_id"], 4)

    def test_conflicts_in_both_directions(self):
        self.add("Экспорт")
        self.add("Смена формата", "--conflicts", "1")
        self.assertIn("конфликт записан в #2", self.cli("--show", "1", human=True))
        for first, second in (("2", "1"), ("1", "2")):
            self.cli("--select", first, second, code=1)
            self.assertEqual(self.ids("--select", first), [int(first)])
        self.plan(2, "in_progress")
        self.cli("--edit", "2", "--state", "plan")
        self.cli("--select", "1", code=1)
        self.assertEqual(self.ids("--available"), [2])
        self.cli("--edit", "2", "--conflicts", "-")
        self.assertEqual(self.ids("--select", "1"), [1])

    def test_batch_link_checks_all_before_writing(self):
        self.add("Одна")
        self.add("Другая")
        self.plan(1, "in_progress")
        self.cli("--link-plan", "2", "1", code=1)
        self.plan(2, "ready")
        self.assertEqual(self.ids("--link-plan", "2", "1"), [2, 1])
        self.assertEqual(self.ids("--select", "2", "1"), [2, 1])
        self.cli("--link-plan", "1", code=1)

    def test_legacy_pause_and_header_compatibility(self):
        plan = self.plan(1, "ready")
        plan.write_text("# Старый план", encoding="utf-8")
        self.cli("--edit", "1", "--priority", "P1")
        self.cli("--edit", "1", "--state", "paused")
        self.cli("--edit", "1", "--state", "plan")
        self.cli("--select", "1", code=1)
        for heading in ("##  Статус", "##\tСтатус"):
            plan.write_text(f"<!-- devflow:plan-v3 -->\n# План\n{heading}\n    in_progress\n", encoding="utf-8")
            self.assertEqual(self.ids("--available"), [1])

    def test_edit_preserves_other_entries_and_bom(self):
        self.add("Отчёты")
        self.add("Документы")
        self.add("Дневник")
        for ending in ("\r\n", "\r"):
            raw = ending.join(self.path.read_text(encoding="utf-8-sig").splitlines())
            self.path.write_bytes(raw.encode("utf-8-sig"))
            self.cli("--edit", "2", "--priority", "P1")
            before, after = self.path.read_bytes().split(b"## #2.")
            self.assertTrue(before.startswith(b"\xef\xbb\xbf"))
            self.assertEqual(before, raw.encode("utf-8-sig").split(b"## #2.")[0])
            self.assertEqual(after.split(b"## #3.")[1], raw.encode().split(b"## #3.")[1])
            self.assertEqual(self.ids(), [1, 2, 3])
        self.cli("--edit", "2", "--result", "Текст\n## #4. Другая задача", code=1)

    def test_existing_plans_without_backlog_and_ambiguous_names(self):
        for number, status in enumerate(("draft", "blocked", "ready", "ready"), start=1):
            self.plan(number, status)
        self.assertCountEqual(self.ids("--available"), [3, 4])
        for ref in ("1", "2", "Поиск"):
            self.cli("--select", ref, code=1)
        self.assertEqual(self.ids("--select", "4"), [4])
        self.assertFalse(self.path.exists())
        self.assertEqual(self.cli("--next-id")["next_id"], 5)
        (self.root / "docs/tasks/7-reserved").mkdir()
        self.add("Архивация")
        self.assertEqual(self.ids("--select", "Архивация"), [8])

    @unittest.skipUnless(shutil.which("git"), "Нужен Git")
    def test_local_and_remote_tracking_branches_reserve_ids(self):
        def git(*args):
            return subprocess.run(["git", "-c", f"core.hooksPath={os.devnull}", *args], env=self.env,
                                  cwd=self.root, capture_output=True, check=True, timeout=10).stdout

        git("init")
        git("-c", "user.name=Test", "-c", "user.email=test@example.com",
            "commit", "--allow-empty", "-m", "Инициализация")
        git("branch", "feature/12-report")
        self.assertEqual(self.cli("--next-id")["next_id"], 13)
        git("update-ref", "refs/remotes/origin/feature/15-other", "HEAD")
        before = git("show-ref")
        self.add("Список")
        self.assertEqual(self.ids("--select", "Список"), [16])
        self.assertEqual(git("show-ref"), before)
