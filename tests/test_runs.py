"""Public runner/validator contract, using real child processes and temporary projects."""
import json
import os
import runpy
import subprocess
import sys
import unittest
from unittest.mock import patch

from test_scope import ScopeCli, INIT, RECORD, V3, EDIT, V2, C1, C2, C3, LOG, finish, SCRIPT


RUN = SCRIPT.with_name("run-check.py")
PYTHON = [sys.executable, "-B", "-I", "-S"]
PASS = PYTHON + ["-c", "pass"]
MARKED = V3.replace("— Файл в UTF-8.", "— [run] Файл в UTF-8.")
REQUIRE = ["--require-run", "C2"]
RUNS = runpy.run_path(str(RUN.with_name("runs.py")))


class CheckRuns(ScopeCli):
    def setUp(self):
        super().setUp()
        self.project = self.path.parent
        self.src = self.project / "src"
        self.src.mkdir()
        self.code = self.src / "note.py"
        self.code.write_text("text = 'заметка'\n", encoding="utf-8")
        self.config = self.project / "test.cfg"
        self.config.write_bytes(b"mode = test")

    def initialize(self, plan=V3, log=C1+C3):
        self.head = self.cli(plan, *INIT, log="")["scope"]["head"]
        self.journal.write_text(log, encoding="utf-8")

    def launch(self, argv=PASS, *options, criterion="C2", code=0):
        before = self.journal.read_bytes()
        proc = subprocess.run([*PYTHON, RUN, self.path, "--criterion", criterion, "--input", "src",
                               "--input", "test.cfg", "--json", *options, "--", *argv],
                              cwd=self.root, text=True, capture_output=True, timeout=12)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        self.assertFalse(proc.stderr, proc.stderr)
        data = json.loads(proc.stdout)
        if code == 2:
            self.assertEqual(data["result"], "error")
            self.assertEqual(before, self.journal.read_bytes())
        else:
            self.assertTrue(self.journal.read_bytes().startswith(before))
            self.assertEqual(json.loads(self.journal.read_text().splitlines()[-1].split(" · auto — ")[1]), data)
        return data

    def test_explicit_argv_read_only_validation_and_no_output_leak(self):
        self.initialize(MARKED)
        script = ("from pathlib import Path\nimport sys,os,json\n"
                  "print(os.environ['FAKE_SECRET'])\n"
                  "Path('args').write_text(json.dumps(sys.argv[1:]))")
        args = ["a b", ";touch surprise", "$(touch surprise)", "--", "--json", "a\n<!--\u2028`я`", ""]
        argv = PYTHON + ["-c", script, *args]
        with patch.dict(os.environ, FAKE_SECRET="never-persist-this"):
            data = self.launch(argv, "--scope-head", self.head)
        self.assertEqual(data["command"], argv)
        self.assertEqual(json.loads((self.project / "args").read_text()), args)
        self.assertFalse((self.project / "surprise").exists())
        self.assertNotIn("never-persist-this", self.journal.read_text())
        self.assertEqual(data["criterion_revision"], 1)
        self.assertEqual(data["scope_head"], self.head)
        self.assertEqual(data["stdout"]["bytes"], 19)
        self.assertIsNone(data["tests"])
        self.assertIsNone(data["commit"])
        self.assertEqual(data["environment"]["cwd"], ".")
        self.assertEqual(set(data["files"]), {"test.cfg", "src/note.py"})
        (self.project / "args").unlink()
        report = self.cli(finish(MARKED), "--complete")
        self.assertEqual(report["links"][1]["evidence"]["run"], data)
        self.assertEqual(report["links"][0]["evidence"]["source"], "manual")
        self.assertIn(data["run_id"], self.cli(finish(MARKED), human=True))
        self.assertFalse((self.project / "args").exists())

    def test_preflight_never_executes_on_invalid_request(self):
        command = PYTHON + ["-c", "open('launched','w').close()"]
        for plan in [V2, V3]:
            self.path.write_text(plan)
            self.launch(command, code=2)
        self.initialize()
        for flags in [("--scope-head", "0"*64), ("--timeout", "nan"), ("--input", "missing"),
                      ("--input", "../src"), ("--tests", "guess"), ("--timeout", "0")]:
            with self.subTest(flags=flags):
                self.launch(command, *flags, code=2)
        self.launch(command, criterion="C99", code=2)
        self.launch([], code=2)
        for plan in [EDIT, V3.replace("ready", "blocked"), V3.replace("ready", "draft")]:
            self.path.write_text(plan)
            self.launch(command, code=2)
        self.assertFalse((self.project / "launched").exists())

    def test_manual_policy_and_v2_compatibility(self):
        self.cli(finish(V2), "--complete", log=LOG)
        self.cli(finish(V2), *REQUIRE, code=1)
        self.initialize(V3, LOG)
        self.cli(finish(V3), "--complete")
        invalid = self.cli(finish(V3), *REQUIRE, "--require-run", "C3", code=1)
        self.assertEqual(invalid["coverage"]["confirmed"], 1)
        self.cli(V3, "--require-run", "C99", code=1)
        self.cli(MARKED, *RECORD)
        report = self.cli(finish(MARKED), log=LOG + C2.replace("· pass", "· v2 · pass"), code=1)
        self.assertEqual(report["issues"][0]["code"], "run_required")
        self.launch()
        self.cli(finish(MARKED), "--complete")

    def test_affected_scope_and_unrelated_criterion(self):
        self.initialize(log=C3)
        first = self.launch(criterion="C1")
        self.launch()
        report = self.cli(EDIT, *RECORD)
        self.assertEqual(report["scope"]["stale"], ["C2"])
        self.assertEqual(report["links"][0]["evidence"]["run"]["run_id"], first["run_id"])
        self.launch(PASS, "--scope-head", self.head, code=2)
        retry = self.launch()
        self.assertEqual(retry["criterion_revision"], 2)
        self.assertNotEqual(retry["scope_head"], self.head)
        self.cli(finish(EDIT), "--complete")

    def test_late_reports_on_either_side_of_a_retry(self):
        self.initialize()
        self.launch()
        self.cli(EDIT, *RECORD)
        # A late v1 failure invalidates a successful v2 rerun. A v1 pass
        # cannot repair it or mask a later v2 failure.
        self.launch()
        stale = self.journal.read_text() + C2.replace("pass", "fail") + C2
        self.cli(finish(EDIT), log=stale, code=1)
        self.launch(PYTHON + ["-c", "raise SystemExit(1)"], code=1)
        result = self.cli(finish(EDIT), log=self.journal.read_text() + C2, code=1)
        self.assertEqual(result["links"][1]["evidence"]["status"], "fail")
        latest = self.launch()
        result = self.cli(finish(EDIT), "--complete", log=self.journal.read_text() + C2)
        self.assertEqual(result["links"][1]["evidence"]["run"], latest)

    def test_plain_json_examples_in_old_journals_are_not_runs(self):
        api = ' Ответ API `{"run_id":"job","journal_hash":"abc"}`.\n'
        log = LOG.replace(C2, C2.rstrip() + api)
        self.initialize(log=log + '\n```json\n{"run_id":"example","workspace_digest":null}\n```\n')
        self.cli(finish(V3), "--complete")

    def test_external_hash_detects_loss_of_last_attempt(self):
        self.initialize()
        first = self.launch()
        done = finish(V3)
        pin = "--require-run", "C2=" + first["hash"]
        before = self.journal.read_text()
        self.cli(done, *pin, "--complete")
        failed = self.launch(PYTHON + ["-c", "raise SystemExit(4)"], code=1)
        self.cli(done, *pin, code=1)
        for fragment in ("- Доказательство", "- Доказательство C", "- Доказательство C2"):
            result = self.cli(done, "--complete", log=before + fragment, code=1)
            self.assertIn("evidence_format", {i["code"] for i in result["issues"]})
        # A local prefix alone is indistinguishable from an earlier valid journal.
        self.cli(done, "--complete", log=before)
        recent = "--require-run", "C2=" + failed["hash"]
        result = self.cli(done, *recent, "--complete", code=1)
        self.assertEqual(result["coverage"]["confirmed"], 2)
        self.assertIn("run_hash", {i["code"] for i in result["issues"]})
        self.cli(done, *pin, *recent, code=2)
        self.cli(done, "--require-run", "C2=bad", code=2)

    def test_failed_attempt_cannot_be_overwritten_by_old_or_manual_pass(self):
        self.initialize()
        old = self.launch()
        self.cli(finish(V3), "--complete")
        for argv, flags, error in [(PYTHON + ["-c", "raise SystemExit(7)"], [], None),
                                   (["./not-installed"], [], "spawn"),
                                   (PYTHON + ["-c", "import time; time.sleep(10)"], ["--timeout", ".1"], "timeout")]:
            with self.subTest(error=error):
                run = self.launch(argv, *flags, code=1)
                self.assertEqual(run["error"], error)
                self.assertEqual(run["result"], "blocked" if error else "fail")
                self.assertNotEqual(run["run_id"], old["run_id"])
                self.cli(finish(V3), code=1)
                after = self.journal.read_text()
                self.cli(finish(V3), log=after + C2, code=1)
                self.launch()
                self.cli(finish(V3))
        self.cli(finish(V3), log=self.journal.read_text() + C2.replace("pass", "revoked"), code=1)

    def test_input_changes_and_fresh_retry(self):
        self.initialize()
        first = self.launch()
        done = finish(V3)
        (self.project / "other").touch()
        self.cli(done, "--complete")
        extra = self.src / "extra"
        for file in [self.code, extra, self.config]:
            with self.subTest(path=file):
                file.write_bytes(b"new")
                report = self.cli(done, "--complete", code=1)
                self.assertEqual(report["issues"][0]["code"], "stale_run")
                evidence = report["links"][1]["evidence"]
                self.assertEqual(evidence["status"], "stale")
                self.assertEqual(evidence["changed_inputs"], [file.relative_to(self.project).as_posix()])
                self.assertIn(file.name, self.cli(done, human=True, code=1))
                self.assertNotEqual(self.launch()["workspace_digest"], first["workspace_digest"])
                self.cli(done, "--complete")
        extra.unlink()
        self.cli(done, code=1)
        self.config.unlink()
        self.assertTrue(self.cli(V3)["links"][1]["evidence"]["input_error"])

    def test_zero_exit_with_changed_or_missing_inputs_is_blocked(self):
        self.initialize()
        self.launch()
        for script in ["open('test.cfg','w').close()", "import os; os.unlink('test.cfg')"]:
            data = self.launch(PYTHON + ["-c", script], code=1)
            self.assertEqual(data["exit_code"], 0)
            self.assertEqual(data["result"], "blocked")
            self.assertIn("test.cfg", data["inputs_changed"])
            self.cli(finish(V3), code=1)

    def test_missing_file_does_not_implicate_other_inputs(self):
        self.initialize()
        self.launch()
        self.config.unlink()
        invalid = self.cli(finish(V3), "--complete", code=1)
        evidence = invalid["links"][1]["evidence"]
        self.assertTrue(evidence["input_error"])
        self.assertEqual(evidence["changed_inputs"], ["test.cfg"])
        self.assertNotIn("src", invalid["issues"][0]["message"])

    def test_test_report_is_explicit_and_checked(self):
        self.initialize()
        command = PYTHON + ["-c", "import unittest; unittest.main()"]
        for argv in [command, PASS]:
            run = self.launch(argv, "--tests", "unittest", code=1)
            self.assertNotEqual(run["result"], "pass")
        check = self.src / "check.py"
        check.write_text("import unittest\nclass Test(unittest.TestCase):\n"
                         "    def test_a(self): pass\n    def test_b(self): self.skipTest('later')\n"
                         "unittest.main()\n")
        data = self.launch(PYTHON + ["src/check.py"], "--tests", "unittest")
        self.assertEqual(data["tests"], {"passed": 1, "failed": 0, "skipped": 1})
        self.cli(finish(V3), "--complete")
        check.write_text(check.read_text().replace("): pass", "): self.fail()"))
        failed = self.launch(PYTHON + ["src/check.py"], "--tests", "unittest", code=1)
        self.assertEqual(failed["tests"], {"passed": 0, "failed": 1, "skipped": 1})
        self.cli(finish(V3), code=1)

    def test_invalid_line_or_replay_cannot_confirm(self):
        self.initialize()
        self.launch()
        good = self.journal.read_text()
        failed = self.launch(PYTHON + ["-c", "raise SystemExit(4)"], code=1)
        row = RUNS["line"](failed)
        attempts = [good + row + "\n" + good.splitlines()[-1], good + row[:-1],
                    good + "  " + row, good + row.replace(" · auto", " · pass"),
                    good + "<!--" + row + "-->", good + "\n" + row, good + row.replace("C2 ·", "C3 ·")]
        for override in (dict(exit_code=0), dict(result="pass"), dict(scope_head="f"*64), dict(exit_code=True),
                         dict(criterion_revision="1"),
                         dict(tests=dict(passed=1, skipped=0, failed=0)), dict(inputs=None)):
            data = {**failed, **override}
            del data["hash"]
            data["hash"] = RUNS["digest"](data)
            attempts.append(good + RUNS["line"](data))
        for log in attempts:
            invalid = self.cli(finish(V3), "--complete", log=log, code=1)
            self.assertIn("invalid_run", {i["code"] for i in invalid["issues"]})
            self.assertLess(invalid["coverage"]["confirmed"], 3)
        self.launch(code=2)
