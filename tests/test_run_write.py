"""Атомарная запись запусков и конфликты с другими авторами журнала v3."""
import json
import os
import subprocess
import sys
import unittest

from test_plan import SCRIPT
from test_scope import INIT, V3, ScopeCli


PYTHON = [sys.executable, "-I", "-B", "-S"]
OK = [*PYTHON, "-c", "pass"]
PREFIX = "\ufeff# Журнал\r\n".encode()


class RunWriteTest(ScopeCli):
    def setUp(self):
        super().setUp()
        self.journal.write_bytes(PREFIX)
        self.path.with_name("app.py").write_bytes(b"pass\n")
        self.cli(V3, *INIT)
        self.runner = [SCRIPT.with_name("run-check.py"), self.path, "--criterion", "C1",
                       "--input", "app.py", "--timeout", "5", "--json", "--"]

    def files(self):
        return {p.name: p.read_bytes() for p in self.path.parent.iterdir()}

    def run_check(self, command=OK, *, code=0, setup=None):
        python = PYTHON
        if setup:
            # Сбой затрагивает только дочерний процесс регистрации.
            wrapper = setup + """
import runpy, sys
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
            python = [*PYTHON, "-c", wrapper]
        proc = subprocess.run([*python, *self.runner, *command], cwd=self.root, timeout=10,
                              capture_output=True, encoding="utf-8")
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr, "")
        data = json.loads(proc.stdout)
        self.assertEqual(data["result"], ("pass", "fail", "error")[code])
        return data

    def assert_record(self, data, prefix=PREFIX):
        raw = self.journal.read_bytes()
        self.assertEqual(raw[:len(prefix)], prefix)
        self.assertEqual(len(raw[len(prefix):].splitlines()), 1)
        self.assertEqual(self.cli(V3)["links"][0]["evidence"]["run"], data)

    def test_preserve_bom_and_crlf(self):
        self.assert_record(self.run_check())
        self.assertTrue(self.journal.read_bytes().endswith(b"\r\n"))

    def test_separate_record_from_unterminated_last_line(self):
        prefix = PREFIX.rstrip(b"\r\n")
        self.journal.write_bytes(prefix)
        self.assert_record(self.run_check(), prefix + b"\n")

    def test_preserve_crlf_when_last_line_is_unterminated(self):
        prefix = PREFIX + "Проверка начата.".encode()
        self.journal.write_bytes(prefix)
        self.assert_record(self.run_check(), prefix + b"\r\n")
        self.assertTrue(self.journal.read_bytes().endswith(b"\r\n"))

    @unittest.skipUnless(os.name == "posix", "Нужны права доступа POSIX")
    def test_replace_preserves_journal_permissions(self):
        self.journal.chmod(0o640)
        self.run_check()
        self.assertEqual(self.journal.stat().st_mode & 0o777, 0o640)

    @unittest.skipUnless(os.name == "posix", "Нужен RLIMIT_FSIZE")
    def test_partial_flush_preserves_journal_and_allows_retry(self):
        before = self.files()
        self.run_check(code=2, setup="""
import resource, signal
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (80, 80))
""")
        self.assertEqual(self.files(), before)
        self.assert_record(self.run_check())

    def test_failed_replace_preserves_journal_and_allows_retry(self):
        before = self.files()
        error = self.run_check(code=2, setup="""
from unittest.mock import patch
patch("os.replace", side_effect=OSError("replace failed")).start()
""")
        self.assertIn("replace failed", error["message"])
        self.assertEqual(self.files(), before)
        self.assert_record(self.run_check())

    @unittest.skipUnless(os.name == "posix", "Нужен flock")
    def test_concurrent_runner_is_rejected_before_start(self):
        # Вложенный вызов гарантирует пересечение без задержек и опроса файлов.
        marker = self.path.with_name("second")
        command = [*PYTHON, "-c", "from pathlib import Path; Path('second').touch()"]
        first = self.run_check([*PYTHON, *self.runner, *command], code=1)
        self.assertEqual(first["exit_code"], 2)
        self.assertFalse(marker.exists())
        self.assert_record(first)
        self.run_check(command)
        self.assertTrue(marker.exists())

    def check_concurrent_edit(self, path):
        before = self.files()
        script = "import sys\nwith open(sys.argv[1], 'ab') as stream: stream.write(b'changed')"
        self.run_check([*PYTHON, "-c", script, path.name], code=2)
        before[path.name] += b"changed"
        self.assertEqual(self.files(), before)

    def test_concurrent_journal_edit_aborts_save(self):
        self.check_concurrent_edit(self.journal)

    def test_concurrent_plan_edit_aborts_save(self):
        self.check_concurrent_edit(self.path)

    def test_concurrent_scope_edit_aborts_save(self):
        self.check_concurrent_edit(self.history)
