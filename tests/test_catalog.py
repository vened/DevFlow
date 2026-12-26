"""Контракт общего каталога сценариев DevFlow."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest

from test_plan import SCRIPT


BEHAVIOR = SCRIPT.with_name("behavior.py")
catalog = runpy.run_path(str(BEHAVIOR))["catalog"]
FEATURE = """@shared
Feature: Search
  Background:
    Given two entries
  @S1 @smoke
  Scenario: Reset
    Then both appear
  @filtered
  Rule: Matching
    Background:
      Given a filter
    @S2
    Scenario Outline: Search for <term>
      When searching for <term>
      Then I see <count>
      @example
      Examples:
        | term | count |
        | abc  | 1     |
"""
RU = """# language: ru
Функциональность: Поиск
  @S3
  Структура сценария: Подсчёт
    Тогда найдено <сколько>
    Примеры:
      | сколько |
      | 1       |
"""


class CatalogTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "docs/behavior"
        self.root.mkdir(parents=True)

    def read(self, source):
        (self.root / "search.feature").write_text(source, encoding="utf-8-sig")
        return catalog(self.root)

    def test_nested_catalog_both_languages(self):
        nested = self.root / "Карточки"
        nested.mkdir()
        (nested / "поиск.feature").write_text(RU, encoding="utf-8")
        (nested / "notes.md").write_text("invalid", encoding="utf-8")
        items = self.read(FEATURE)
        self.assertEqual(set(items), {"S1", "S2", "S3"})
        self.assertEqual(items["S3"]["file"], "Карточки/поиск.feature")
        self.assertEqual(items["S3"]["line"], 4)
        self.assertEqual(items["S3"]["name"], "Подсчёт")
        self.assertRegex(items["S3"]["hash"], r"^[0-9a-f]{64}$")
        self.assertEqual(items["S2"]["line"], 13)

    def test_cli_and_missing_dependency(self):
        valid = self.read(FEATURE)

        def invoke(path, code=0, flags=()):
            run = subprocess.run([sys.executable, "-B", "-I", *flags, BEHAVIOR, path, "--json"],
                                 capture_output=True, encoding="utf-8", timeout=10)
            self.assertEqual(run.returncode, code, run.stderr)
            result = json.loads(run.stdout)
            self.assertEqual(result["result"], ("valid", "invalid", "error")[code])
            self.assertEqual(result["scenarios"], {} if code else valid)
            return result["message"]

        self.assertIn("не запускались", invoke(self.root))
        self.assertIn("pip install gherkin-official==33.1.0", invoke(self.root, 2, ["-S"]))
        self.assertIn("missing", invoke(self.root / "missing", 2))
        (self.root / "bad.feature").touch()
        self.assertIn("bad.feature", invoke(self.root, 1))

    def test_context_hashes(self):
        def hashes(source):
            return {key: item["hash"] for key, item in self.read(source).items()}

        before = hashes(FEATURE)
        for old, new, changed in (
            ("@shared", "@other", {"S1", "S2"}),
            ("Feature: Search", "Feature: Find", {"S1", "S2"}),
            ("two entries", "three entries", {"S1", "S2"}),
            ("both appear", "all appear\n    And are visible", {"S1"}),
            ("Matching", "Predicate", {"S2"}),
            ("@filtered", "@fast", {"S2"}),
            ("a filter", "a query", {"S2"}),
            ("abc", "def", {"S2"}),
            ("@example", "@small", {"S2"}),
            ("@S1", "# comment\n\n  @S1", set()),
        ):
            with self.subTest(old=old):
                current = hashes(FEATURE.replace(old, new))
                self.assertEqual({k for k in before if current[k] != before[k]}, changed)

        hashes(FEATURE)
        (self.root / "search.feature").rename(self.root / "renamed.feature")
        self.assertEqual({k: item["hash"] for k, item in catalog(self.root).items()}, before)

    def test_ids_are_unique_and_owned(self):
        for token in ("", "@S0", "@S01", "@S1 @S1", "@S1 @S4", "@S2"):
            with self.subTest(token=token), self.assertRaisesRegex(ValueError, "search.feature"):
                self.read(FEATURE.replace("@S1", token))
        for token in ("@shared", "@filtered", "@example"):
            with self.subTest(token=token), self.assertRaisesRegex(ValueError, "@S5"):
                self.read(FEATURE.replace(token, "@S5"))
        (self.root / "dup.feature").write_text(RU.replace("@S3", "@S1"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "search.feature.*@S1.*dup.feature"):
            self.read(FEATURE)

    def test_invalid_or_empty_input(self):
        with self.assertRaisesRegex(ValueError, "нет файлов"):
            catalog(self.root)
        for source in ("", "# comment", "Feature: Search", "Feature broken", "# language: xx",
                       "# language: fr\nFonctionnalité: Bonjour\n@S1\nScénario: A\nAlors B",
                       FEATURE.replace("Feature: Search", "Feature:"), FEATURE.replace("Reset", ""),
                       FEATURE.replace("Then both appear", ""), FEATURE.replace("Then both appear", "Then "),
                       FEATURE.split("@example")[0], RU.split("Примеры:")[0],
                       RU.split("| 1")[0], RU.replace("| сколько |", "| итог |"),
                       RU.replace("найдено <сколько>", "найдено\n      | <нет> |"),
                       RU.replace("найдено <сколько>", 'найдено\n      """\n      <нет>\n      """'),
                       FEATURE.replace("| term | count |", "| term | term |"),
                       FEATURE.replace("| term | count |", "| term |  |"),
                       FEATURE.replace("| abc  | 1     |", "| abc |")):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "search.feature"):
                self.read(source)

    def test_documents_are_data(self):
        file = self.root.parent / "other.feature"
        file.write_text(FEATURE, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "search.feature"):
            self.read(str(file))
        (self.root / "search.feature").write_bytes(b"\xff")
        with self.assertRaisesRegex(ValueError, "search.feature"):
            catalog(self.root)

    def test_no_symlinks(self):
        self.read(FEATURE)
        for target in (self.root, self.root / "search.feature"):
            with self.subTest(target=target):
                alias = self.root / "alias.feature"
                alias.symlink_to(target)
                with self.assertRaisesRegex(ValueError, "alias.feature"):
                    catalog(self.root)
                alias.unlink()
        alias = self.root.parent / "alias"
        alias.symlink_to(self.root)
        with self.assertRaisesRegex(ValueError, "alias"):
            catalog(alias)
