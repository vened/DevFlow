"""Сохранение истории при сбое записи и параллельной правке задачи."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_evidence import C2
from test_plan import SCRIPT
from test_scope import EDIT, INIT, RECORD, V3


class ScopeWriteTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.plan = self.root / "plan.md"
        self.journal = self.root / "what_done.md"
        self.history = self.root / "scope.jsonl"
        self.plan.write_text(V3, encoding="utf-8")
        self.journal.write_bytes(b"")

    def files(self):
        return {p.name: p.read_bytes() for p in self.root.iterdir()}

    def cli(self, *flags, limit=None):
        command = [sys.executable, "-I", "-B", "-S"]
        if limit is not None:
            # Ограничиваем только дочерний процесс. Первые байты записи успевают попасть на диск.
            command.extend(["-c", """
import resource, runpy, signal, sys
limit = int(sys.argv[1])
sys.argv = sys.argv[2:]
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
runpy.run_path(sys.argv[0], run_name="__main__")
""", str(limit)])
        proc = subprocess.run([*command, SCRIPT, self.plan, *flags, "--json"], cwd=self.root,
                              capture_output=True, encoding="utf-8", timeout=10)
        self.assertEqual(proc.returncode, 0 if limit is None else 2, proc.stdout + proc.stderr)
        result = json.loads(proc.stdout)
        if limit is not None:
            self.assertIn("write", {issue["code"] for issue in result["issues"]})
        return result

    @unittest.skipUnless(os.name == "posix", "Нужен RLIMIT_FSIZE")
    def test_partial_init_leaves_no_file_and_allows_retry(self):
        before = self.files()
        self.cli(*INIT, limit=80)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.cli(*INIT)["scope"]["revision"], 1)

    @unittest.skipUnless(os.name == "posix", "Нужен RLIMIT_FSIZE")
    def test_partial_change_preserves_history_and_allows_retry(self):
        self.cli(*INIT)
        self.plan.write_text(EDIT, encoding="utf-8")
        before = self.files()
        self.cli(*RECORD, limit=self.history.stat().st_size + 80)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.cli(*RECORD)["scope"]["revision"], 2)

    def check_concurrent_edit(self, path, replacement):
        self.cli(*INIT)
        self.plan.write_text(EDIT, encoding="utf-8")
        validator = runpy.run_path(str(SCRIPT))
        scope = runpy.run_path(str(SCRIPT.with_name("scope.py")))
        args = validator["arguments"]().parse_args([str(self.plan), *RECORD])
        save = scope["History"].save
        before = self.files()

        def concurrent_save(history, *inputs):
            # Меняем файл после успешной проверки, непосредственно перед сохранением.
            path.write_bytes(replacement)
            save(history, *inputs)

        validate = validator["validate"]
        scope["History"].save = concurrent_save
        with patch.dict(validate.__globals__, run_path=lambda _: scope):
            plan, code = validate(self.plan, False, False, args)
        self.assertEqual(code, 2, plan.issues)
        self.assertIn("write", {issue["code"] for issue in plan.issues})
        self.assertEqual(self.files(), {**before, path.name: replacement})

    def test_late_journal_entry_cannot_count_as_fresh_evidence(self):
        self.check_concurrent_edit(self.journal, C2.encode())

    def test_concurrent_plan_change_aborts_save(self):
        self.check_concurrent_edit(self.plan, V3.encode())

    def test_concurrent_history_change_aborts_save(self):
        self.check_concurrent_edit(self.history, b"{}\n")
