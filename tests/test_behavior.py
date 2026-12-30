"""Plan v3 and release handoff through the public CLIs."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_catalog import FEATURE, RU
from test_plan import ROOT
from test_scope import BASE_V3, INIT, LOG, RECORD, SCRIPT, V3, finish

LINKED = (BASE_V3.replace("Файл в UTF-8.", "[S2,S3] Файл в UTF-8.").replace("Слово найдено.", "[S1] Слово найдено.")
          + "\n## Поведение\n- R1 · основной S2 · отказы S3\n"
            "- R2 · основной S1 · без отказов · Сброс локального фильтра всегда доступен.\n")


class BehaviorPlan(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        folder = self.root / "docs/tasks/7-notes"
        folder.mkdir(parents=True)
        self.path = folder / "plan.md"
        self.journal = folder / "what_done.md"
        self.journal.touch()
        self.history = folder / "scope.jsonl"
        self.directory = self.root / "docs/behavior"
        self.directory.mkdir()
        self.en = self.directory / "en.feature"
        self.en.write_text(FEATURE, encoding="utf-8")
        (self.directory / "ru.feature").write_text(RU, encoding="utf-8")

    def invoke(self, plan, *options, code=0, script=SCRIPT, isolated=False, human=False):
        self.path.write_text(plan, encoding="utf-8")
        args = [sys.executable, "-B", "-I"]
        if isolated:
            args.append("-S")
        args.extend([script, self.path])
        if not human:
            args.append("--json")
        result = subprocess.run([*args, *options], cwd=self.root.parent, encoding="utf-8",
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout + result.stderr if human else json.loads(result.stdout)

    def test_devflow_catalog_allows_manual_acceptance_without_cucumber(self):
        self.directory.rename(self.root / "sample")
        shutil.copytree(ROOT / "docs/behavior", self.directory, symlinks=True)
        data = self.invoke(LINKED, *INIT)
        for link in data["links"]:
            self.assertNotIn("cucumber", link)
            self.assertFalse(link["require_run"])
        self.journal.write_text(LOG, encoding="utf-8")
        self.assertTrue(self.invoke(finish(LINKED), "--complete")["complete"])

    def test_scoped_scenarios_and_reapproval(self):
        data = self.invoke(LINKED, *INIT)
        self.assertEqual(data["links"][1]["scenarios"], ["S2", "S3"])
        self.assertEqual(data["scenarios"]["S3"]["file"], "ru.feature")
        self.journal.write_text(LOG, encoding="utf-8")
        self.en.write_text("# comment\n" + FEATURE, encoding="utf-8")
        self.invoke(finish(LINKED), "--complete")
        self.en.write_text(FEATURE.replace("abc", "xyz"), encoding="utf-8")
        drift = self.invoke(finish(LINKED), "--complete", code=1)
        self.assertEqual([d["id"] for d in drift["scope"]["pending"]], ["C2"])
        self.assertIn("scope_drift", [i["code"] for i in drift["issues"]])
        data = self.invoke(LINKED.replace("ready", "in_progress"), *RECORD)
        self.assertEqual(data["scope"]["stale"], ["C2"])
        self.invoke(finish(LINKED), "--complete", "--brief", code=1)
        with self.journal.open("a", encoding="utf-8") as log:
            log.write("- Доказательство C2 · R1 · F1 · v2 · pass — Повторить поиск → xyz найден.\n")
        self.assertTrue(self.invoke(finish(LINKED), "--complete", "--brief")["complete"])

    def test_bad_refs_and_missing_parser_do_not_seal(self):
        for bad in ("[S1,S1]", "[S9]", "[S0]", "[S1] [S2]", "[S1] [run]", "[S1,]", "[@S2]", "[S1"):
            with self.subTest(bad=bad):
                result = self.invoke(LINKED.replace("[S2,S3]", bad), *INIT, code=1)
                self.assertEqual(result["issues"][0]["code"], "scenario")
                self.assertFalse(self.history.exists())
        result = self.invoke(LINKED, *INIT, "--brief", isolated=True, code=2)
        self.assertEqual(result["issues"][0]["code"], "dependency")
        self.assertFalse(self.history.exists())
        self.en.write_text("invalid", encoding="utf-8")
        self.invoke(LINKED, *INIT, code=1)
        self.assertFalse(self.history.exists())
        self.invoke(V3, *INIT, isolated=True)

    def test_release_uses_same_run_until_inputs_change(self):
        plan = LINKED.replace("[S2,S3]", "[run] [S2,S3]")
        scope = self.invoke(plan, *INIT, "--brief")["scope"]
        self.journal.write_text(LOG, encoding="utf-8")
        src = self.root / "note.txt"
        src.write_bytes(b"one")
        marker = self.root / "runs"
        command = [sys.executable, "-c", "with open('runs', 'a') as f: f.write('x')"]
        runner = SCRIPT.with_name("run-check.py")
        flags = ["--criterion", "C2", "--input", "note.txt", "--", *command]
        data = self.invoke(plan, *flags, script=runner)
        before = self.journal.read_bytes()
        checks = ["--brief", "--require-scope", "--scope-head", scope["head"], "--require-run", "C2"]
        for stage in ("review", "release"):
            with self.subTest(stage=stage):
                result = self.invoke(finish(plan), *checks)
                self.assertTrue(result["complete"])
                self.assertEqual(result["runs"]["C2"]["id"], data["run_id"])
                self.assertEqual(result["runs"]["C2"]["status"], "pass")
                self.assertNotIn("history", result["scope"])
                self.assertNotIn("files", result["runs"]["C2"])
        src.write_bytes(b"two")
        result = self.invoke(finish(plan), *checks, code=1)
        self.assertEqual(result["runs"]["C2"]["status"], "stale")
        self.assertEqual(result["scope"]["stale"], ["C2"])
        error = self.invoke(finish(plan), *checks, code=1, human=True)
        self.assertEqual(len(error.splitlines()), 1)
        self.assertIn("stale_run", error)
        self.en.write_text(FEATURE.replace("abc", "xyz"), encoding="utf-8")
        self.invoke(plan, *flags, script=runner, code=2)
        self.assertEqual(marker.read_bytes(), b"x")
        self.assertEqual(self.journal.read_bytes(), before)

    def test_brief_preserves_failures_and_legacy(self):
        data = self.invoke(V3, *INIT, "--brief", isolated=True)
        self.assertEqual(data["open"], ["C1", "C2", "C3"])
        self.assertFalse(data["complete"])
        for options, code in ((["--complete"], 1), (["--unknown"], 2), (["--scope-head", "0"*64], 1)):
            for mode in ([], ["--brief"]):
                data = self.invoke(V3, *mode, *options, code=code)
                self.assertFalse(data["complete"])
                self.assertTrue(data["issues"])
        self.history.rename(self.history.with_suffix(".bak"))
        self.assertEqual(self.invoke("# old", "--brief", code=3)["result"], "legacy")
