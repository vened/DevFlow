"""Проверки снимков и состояния Git только во временных каталогах."""
import hashlib
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_plan import SCRIPT


WORKSPACE = runpy.run_path(str(SCRIPT.with_name("workspace.py")))
root_for = WORKSPACE["root_for"]
snapshot = WORKSPACE["snapshot"]
git_info = WORKSPACE["git_info"]


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "мой проект"
        self.plan = self.write("docs/tasks/7-check/plan.md")

    def write(self, name, data=b""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_root_relative_and_standalone(self):
        self.assertEqual(root_for(self.plan), self.root)
        self.assertEqual(root_for(Path("docs/tasks/7/plan.md")), Path.cwd())
        self.assertEqual(root_for(Path("docs/plan.md")), Path.cwd() / "docs")
        self.assertEqual(root_for(self.plan.with_name("other.md")), self.plan.parent)

    def test_skip_only_generated_paths_and_own_documents(self):
        keep = ["plan.md", ".config", "docs/tasks/other/what_done.md", "docs/tasks/7-check/more",
                "build/a", ".gitignore", "docs/tasks/other/scope.jsonl", "docs/tasks/other/plan.md"]
        for path in keep:
            self.write(path)
        for name in ("scope.jsonl", "what_done.md"):
            self.plan.with_name(name).touch()
        for name in (".git", "__pycache__", ".venv", ".pytest_cache", "node_modules"):
            self.write(f"dir/{name}/data")
        with patch("subprocess.Popen", side_effect=AssertionError):
            self.assertEqual(list(snapshot(self.plan, ["build/a", "."])), sorted(keep))

    def test_changes_without_git(self):
        paths = ["src", "tests/check", ".settings"]
        code = self.write("src/app", b"\x00\xff")
        self.write("tests/check")
        self.write(".settings")
        before = snapshot(self.plan, paths)
        self.assertEqual(before["src/app"], hashlib.sha256(b"\0\0\xff").hexdigest())
        self.assertEqual(git_info(self.plan, paths), {"commit": None, "changed": []})
        with patch.dict(os.environ, PATH=str(self.root / "no-bin")):
            self.assertEqual(git_info(self.plan, paths), {"commit": None, "changed": []})
        self.write("elsewhere")
        self.assertEqual(snapshot(self.plan, paths), before)
        new = self.write("src/nested/.hidden")
        self.assertEqual(snapshot(self.plan, paths).keys() - before.keys(), {"src/nested/.hidden"})
        new.unlink()
        self.assertEqual(snapshot(self.plan, paths), before)
        code.write_bytes(b"\x00\xfe")
        self.assertNotEqual(snapshot(self.plan, paths), before)
        code.unlink()
        self.assertEqual(before.keys() - snapshot(self.plan, paths).keys(), {"src/app"})

    @unittest.skipUnless(os.name == "posix", "Нужны исполнимые биты")
    def test_executable_bit(self):
        path = self.write("check")
        path.chmod(0o644)
        before = snapshot(self.plan, ["check"])
        path.chmod(0o744)
        self.assertNotEqual(before, snapshot(self.plan, ["check"]))

    def test_invalid_or_empty_input(self):
        self.write("ok")
        self.write(".venv/app")
        (self.root / "empty").mkdir()
        for inputs in (None, "ok", [], [""], [3], ["ok", "missing"], ["empty"], ["dir/../ok"],
                       ["../out"], [str(self.root / "ok")], [".venv/app"], ["ok\0bad"]):
            with self.subTest(inputs=inputs), self.assertRaises((ValueError, OSError)):
                snapshot(self.plan, inputs)
        for name in ("what_done.md", "scope.jsonl", "plan.md"):
            path = self.plan.with_name(name)
            path.touch()
            with self.assertRaises(ValueError):
                snapshot(self.plan, ["ok", str(path.relative_to(self.root))])

    def test_reserved_names_on_case_insensitive_volumes(self):
        self.write(".git/config")
        aliases = ["docs/tasks/7-check/PLAN.md", ".GIT/config"]
        if (self.root / aliases[0]).exists():
            for name in aliases + ["DOCS/tasks/7-check"]:
                with self.subTest(name=name), self.assertRaises(ValueError):
                    snapshot(self.plan, [name])
        else:
            for name in aliases:
                self.write(name)
            self.assertEqual(list(snapshot(self.plan, ["."])), sorted(aliases))

    @unittest.skipUnless(os.name == "posix", "Нужны ссылки и FIFO")
    def test_no_links_or_special_files(self):
        self.write("src/app")
        (self.root / "alias").symlink_to(self.root / "src")
        (self.root / "src/link").symlink_to(self.root / "src/app")
        os.mkfifo(self.root / "pipe")
        for name in ("alias/app", "alias", "src/link", "src", "pipe"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                snapshot(self.plan, [name])

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                               *args], cwd=self.root, env=env, check=True, capture_output=True,
                              text=True, timeout=10).stdout.strip()

    @unittest.skipUnless(shutil.which("git"), "Нужен Git")
    def test_git_in_subdirectory_and_fixed_head(self):
        self.git("init", "--template=", "..")
        self.write("src/app")
        self.write("tests/test")
        deleted = self.write("src/deleted")
        self.write(".gitignore", b"ignored\n")
        self.write("src/ignored")
        self.git("add", ".")
        paths = ["src", "tests"]
        self.assertEqual(git_info(self.plan, paths), {
            "commit": None, "changed": ["src/app", "src/deleted", "tests/test"]})
        self.git("commit", "-m", "Основа")
        commit = self.git("rev-parse", "HEAD")
        self.assertEqual(git_info(self.plan, paths), {"commit": commit, "changed": []})
        before = snapshot(self.plan, paths)
        self.assertIn("src/ignored", before)
        self.write("src/app", b"staged")
        self.git("add", "src/app")
        self.write("tests/test", b"unstaged")
        self.write("src/new")
        self.write("src/ignored", b"ignored but selected")
        self.write("src/__pycache__/x")
        self.write("another")
        self.plan.with_name("what_done.md").touch()
        deleted.unlink()
        changed = ["src/app", "src/deleted", "src/new", "tests/test"]
        self.assertEqual(git_info(self.plan, paths), {"commit": commit, "changed": changed})
        self.assertEqual(git_info(self.plan, ["."])["changed"], ["another", *changed])
        after = snapshot(self.plan, paths)
        self.assertEqual(before.items() & after.items(), set())

    @unittest.skipUnless(os.name == "posix" and shutil.which("git"), "Нужны Git и POSIX")
    def test_literal_names_and_no_git_handlers(self):
        self.git("init", "--template=")
        self.write(".gitattributes", b"*.txt filter=external\n")
        self.write("check.txt")
        self.git("add", ".")
        self.git("config", "filter.external.clean", "touch FILTER; cat")
        self.git("config", "filter.external.required", "true")
        self.git("config", "core.fsmonitor", "touch MONITOR")
        self.write("check.txt", b"changed")
        names = ["-n", "a\nб", ":(glob)*", "$(touch SHELL)", "a[1]", "check.txt"]
        for name in names[:-1] + ["a1", "other"]:
            self.write(name)
        self.assertEqual(git_info(self.plan, names)["changed"], sorted(names))
        for marker in ("FILTER", "MONITOR", "SHELL"):
            self.assertFalse((self.root / marker).exists())
