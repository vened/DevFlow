"""Проверки на временных копиях, без изменений рабочего профиля Codex."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/devflow"
RUN_SCRIPTS = ("run-check.py", "runs.py", "workspace.py", "execute.py", "behavior.py", "cucumber.py")


def run(*args):
    return subprocess.run([sys.executable, "-B", *args], capture_output=True, text=True)


class PackageTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.plugin = shutil.copytree(PLUGIN, Path(temp.name) / "devflow")

    def check(self):
        return run(ROOT / "scripts/check.py", "--plugin", self.plugin)

    def test_portable(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_short_default_route(self):
        skills = self.plugin / "skills"
        route = [(skills / name / "SKILL.md").read_text(encoding="utf-8")
                 for name in ("planning", "dev", "review", "release")]
        # Offline size guard, independent of the model's tokenizer.
        self.assertLess(sum(map(len, route[:3])), 16000)
        self.assertLess(len(route[3]), 5500)
        for text in route:
            self.assertIn("--brief", text)
            self.assertIn("references/behavior.md", text)

    def test_no_standalone_prompt(self):
        path = self.plugin / "skills/review/agents/openai.yaml"
        path.write_text(path.read_text().replace("$devflow:", "$"))
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("default_prompt", result.stderr)

    def test_no_broken_reference(self):
        (self.plugin / "skills/release/references/recovery.md").unlink()
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("recovery.md", result.stderr)

    def test_plan_validator_is_required(self):
        (self.plugin / "skills/planning/scripts/validate-plan.py").unlink()
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("validate-plan.py", result.stderr)

    def test_scope_module_is_required(self):
        module = self.plugin / "skills/planning/scripts/scope.py"
        module.unlink(missing_ok=True)
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("scope.py", result.stderr)

    def test_backlog_scripts_are_required(self):
        for name in ("backlog.py", "registry.py"):
            with self.subTest(name=name):
                path = self.plugin / "skills/backlog/scripts" / name
                removed = path.rename(self.plugin.parent / name)
                try:
                    result = self.check()
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(name, result.stderr)
                finally:
                    removed.rename(path)

    def test_probe_rejects_different_scope_module(self):
        module = self.plugin / "skills/planning/scripts/scope.py"
        module.write_text("# Посторонняя версия модуля\n", encoding="utf-8")
        result = run(ROOT / "scripts/probe_plan.py", self.plugin)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("scope.py", result.stderr)
        self.assertIn("отличается", result.stderr)

    def test_run_scripts_are_required(self):
        for name in RUN_SCRIPTS:
            with self.subTest(name=name):
                path = self.plugin / "skills/planning/scripts" / name
                removed = path.rename(self.plugin.parent / name)
                try:
                    result = self.check()
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(name, result.stderr)
                finally:
                    removed.rename(path)

    def test_probe_rejects_different_run_scripts(self):
        for name in RUN_SCRIPTS:
            with self.subTest(name=name):
                path = self.plugin / "skills/planning/scripts" / name
                original = path.read_bytes()
                path.write_bytes(b"# changed\n")
                try:
                    result = run(ROOT / "scripts/probe_plan.py", self.plugin)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(name, result.stderr)
                    self.assertIn("отличается", result.stderr)
                finally:
                    path.write_bytes(original)

    def test_no_extra_script(self):
        (self.plugin / "skills/planning/scripts/extra.py").write_text("print(1)\n", encoding="utf-8")
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("extra.py", result.stderr)

    def test_no_missing_skill(self):
        (self.plugin / "skills/dev").rename(self.plugin / "moved")
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dev", result.stderr)

    def test_no_credentials_file(self):
        (self.plugin / ".env").touch()
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(".env", result.stderr)

    def test_no_symlink(self):
        (self.plugin / "assets/link").symlink_to("icon.svg")
        result = self.check()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("assets/link", result.stderr)


class RegistryTest(unittest.TestCase):
    def test_status_mismatch(self):
        validator = PLUGIN / "skills/architecture/scripts/validate-registry.py"
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            card = folder / "0001-access.md"
            index = folder / "README.md"
            card.write_text("# ADR-0001. Доступ\n\n- Статус — accepted\n")
            index.write_text("| [0001. Доступ](0001-access.md) | accepted |\n")
            result = run(validator, folder)
            self.assertEqual(result.returncode, 0, result.stderr)
            index.write_text(index.read_text().replace("accepted", "proposed"))
            result = run(validator, folder)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("proposed", result.stderr)
            self.assertIn("accepted", result.stderr)
