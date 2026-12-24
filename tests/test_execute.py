"""Исполнение команд и разбор реальных отчётов unittest во временном проекте."""

import hashlib
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "plugins/devflow/skills/planning/scripts/execute.py"
execute = runpy.run_path(str(SCRIPT))["execute"]
PYTHON = [sys.executable, "-B"]


def output(data):
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


class ExecuteTest(unittest.TestCase):
    def setUp(self):
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.cwd = Path(project.name).resolve()

    def suite(self, methods, *flags):
        source = "import unittest\nclass Case(unittest.TestCase):\n" + methods
        (self.cwd / "checks.py").write_text(source, encoding="utf-8")
        return execute([*PYTHON, "-m", "unittest", *flags, "checks"], self.cwd, 10, "unittest")

    def test_literal_args_cwd_closed_stdin_binary_output_and_failure(self):
        value = "кириллица ; touch marker $(touch marker) *\n$HOME"
        script = """
import os, sys
assert not sys.stdin.buffer.read()
sys.stdout.buffer.write(os.fsencode(os.getcwd() + sys.argv[1]) + b'\\xff' * 200000)
sys.stderr.buffer.write(b'secret\\x00' * 20000)
sys.exit(23)
"""
        result = execute([*PYTHON, "-c", script, value], self.cwd, 10, None)
        self.assertEqual(result, {
            "exit_code": 23, "error": None, "tests": None,
            "stdout": output(os.fsencode(str(self.cwd) + value) + b"\xff" * 200000),
            "stderr": output(b"secret\x00" * 20000),
        })
        self.assertEqual(list(self.cwd.iterdir()), [])

    def test_command_does_not_infer_test_counts(self):
        result = execute([*PYTHON, "-c", "import unittest; unittest.main()"], self.cwd, 10, None)
        self.assertIsNone(result["tests"])
        self.assertIsNone(result["error"])
        self.assertGreater(result["stderr"]["bytes"], 0)

    def test_spawn_failure(self):
        result = execute([str(self.cwd / "missing")], self.cwd, 10, "unittest")
        self.assertEqual(result, {"exit_code": None, "error": "spawn", "tests": None,
                                  "stdout": output(b""), "stderr": output(b"")})

    @unittest.skipUnless(os.name == "posix", "Нужны группы процессов и flock")
    def test_timeout_stops_grandchild_too(self):
        import fcntl
        script = """
import fcntl, os, time
if not os.fork():
    lock = open('child', 'w')
    fcntl.flock(lock, fcntl.LOCK_EX)
    print('ready', flush=True)
time.sleep(10)
"""
        result = execute([*PYTHON, "-c", script], self.cwd, 0.5, "unittest")
        self.assertEqual(result, {"exit_code": None, "error": "timeout", "tests": None,
                                  "stdout": output(b"ready\n"), "stderr": output(b"")})
        # Убитый потомок освобождает блокировку, даже если его ещё не подобрал init.
        with (self.cwd / "child").open() as lock:
            for _ in range(50):
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return
                except BlockingIOError:
                    time.sleep(0.01)
        self.fail("После тайм-аута потомок удерживает блокировку.")

    @unittest.skipUnless(os.name == "posix", "Нужен SIGINT")
    def test_interruption_aborts_the_run(self):
        # Направляем SIGINT из команды изолированному исполнителю, не процессу тестов.
        child = "import os, signal, time; os.kill(os.getppid(), signal.SIGINT); time.sleep(10)"
        caller = """
import runpy, sys
execute = runpy.run_path(sys.argv[1])['execute']
result = execute([sys.executable, '-B', '-c', sys.argv[2]], '.', 5, None)
print(result['error'], result['exit_code'])
"""
        result = subprocess.run([*PYTHON, "-c", caller, str(SCRIPT), child], cwd=self.cwd,
                                capture_output=True, check=True, timeout=8)
        self.assertEqual(result.stdout, b"interrupted None\n")
        self.assertEqual(result.stderr, b"")

    def test_passes_and_skips(self):
        methods = """
    def test_one(self): pass
    @unittest.skip("skip")
    def test_two(self): pass
"""
        for flags in ([], ["-v"]):
            with self.subTest(flags=flags):
                result = self.suite(methods, *flags)
                self.assertEqual(result["exit_code"], 0)
                self.assertIsNone(result["error"])
                self.assertEqual(result["tests"], {"passed": 1, "failed": 0, "skipped": 1})
        quiet = self.suite(methods, "-q")
        self.assertEqual(quiet["error"], "test_report")
        self.assertIsNone(quiet["tests"])

    def test_skip_in_class_setup_is_not_a_test_method(self):
        methods = """
    def test_one(self): pass
    def test_two(self): pass

class Skipped(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        raise unittest.SkipTest("skip class")
    def test_three(self): pass
"""
        self.assert_ambiguous(methods, 0)

    def test_verbose_methods_with_descriptions_and_skip(self):
        result = self.suite("""
    def test_plain(self): pass
    def test_documented(self):
        '''Проверка поиска.'''
        self.assertTrue(True)
    @unittest.skip("later")
    def test_pending(self):
        '''Проверка обновления.'''
""", "-v")
        self.assertEqual(result["exit_code"], 0)
        self.assertIsNone(result["error"])
        self.assertEqual(result["tests"], {"passed": 2, "failed": 0, "skipped": 1})

    def test_multiple_subtest_failures_are_not_multiple_methods(self):
        methods = """
    def test_one(self): pass
    def test_two(self): pass
    def test_three(self):
        for i in range(2):
            with self.subTest(i=i):
                self.fail()
"""
        self.assert_ambiguous(methods, 1)

    def assert_ambiguous(self, methods, code):
        for flags in ([], ["-v"], ["-q"]):
            with self.subTest(flags=flags):
                result = self.suite(methods, *flags)
                self.assertEqual(result["exit_code"], code)
                self.assertEqual(result["error"], "test_report")
                self.assertIsNone(result["tests"])

    def test_quiet_run_after_large_diagnostic(self):
        result = self.suite("""
    def test_one(self):
        import sys
        print("x" * 200000, file=sys.stderr)
""", "-q")
        self.assertEqual(result["exit_code"], 0)
        self.assertIsNone(result["error"])
        self.assertEqual(result["tests"], {"passed": 1, "failed": 0, "skipped": 0})

    def test_counts_errors_failures_and_unexpected_successes(self):
        methods = """
    def test_one(self): pass
    def test_two(self): self.fail()
    def test_three(self): raise RuntimeError()
    def test_four(self): self.skipTest("skip")
    @unittest.expectedFailure
    def test_five(self): pass
"""
        for flags in ([], ["-v"]):
            with self.subTest(flags=flags):
                result = self.suite(methods, *flags)
                self.assertNotEqual(result["exit_code"], 0)
                self.assertIsNone(result["error"])
                self.assertEqual(result["tests"], {"passed": 1, "failed": 3, "skipped": 1})

    def test_empty_and_skipped_suites_never_pass(self):
        for methods in ("    pass", "    def test_only(self): self.skipTest('skip')"):
            result = self.suite(methods)
            self.assertEqual(result["tests"]["passed"], 0)
            self.assertTrue(result["exit_code"] or result["error"] == "test_report")

    def test_expected_failure_is_not_counted_as_a_pass(self):
        result = self.suite("""
    @unittest.expectedFailure
    def test_only(self): self.fail()
""")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["error"], "test_report")
        self.assertIsNone(result["tests"])

    def test_missing_ambiguous_or_inconsistent_summary_with_exit_zero(self):
        header = "-" * 70 + "\nRan 1 test in 0.000s\n\n"
        for report in ("", "OK\n", header + "FAILED (errors=1)\n", header + "OK (skipped=2)\n",
                       header + "OK (failures=1)\n", header + "OK (unknown=1)\n",
                       header + "OK\ntrailing text\n", header + "FAILED (errors=1)\n" + header + "OK\n"):
            with self.subTest(report=report):
                script = "import sys; sys.stderr.write(sys.argv[1])"
                result = execute([*PYTHON, "-c", script, report], self.cwd, 10, "unittest")
                self.assertEqual(result["exit_code"], 0)
                self.assertEqual(result["error"], "test_report")
