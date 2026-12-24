"""Проверка видимых записей и ссылок в реестре ADR через CLI."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "plugins/devflow/skills/architecture/scripts/validate-registry.py"
HEADER = "# ADR-0001. Доступ\n\n"
STATUS = "- Статус — accepted\n"
ROW = "| [0001. Доступ](0001-access.md) | `accepted` |\n"
MISSING = "[Другое решение](0002-gone.md)"


class RegistryMarkdownTest(unittest.TestCase):
    def check(self, body=STATUS, index=ROW, *, code=0):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "0001-access.md").write_text(HEADER + body, encoding="utf-8")
            (folder / "README.md").write_text(index, encoding="utf-8")
            result = subprocess.run([sys.executable, "-I", "-B", "-S", SCRIPT, folder],
                                    cwd=folder, capture_output=True, encoding="utf-8", timeout=10)
            self.assertEqual(result.returncode, code, result.stdout + result.stderr)
            return result.stderr

    def test_hidden_status_cannot_override_visible_status(self):
        body = "<!--\n" + STATUS + "-->\n- Статус — rejected\n"
        message = self.check(body, code=1)
        self.assertIn("README.md:1", message)
        self.assertIn("rejected", message)
        self.check(body, ROW.replace("accepted", "rejected"))

    def test_duplicate_statuses_are_ambiguous_even_if_equal(self):
        for other in (STATUS, "- Статус — rejected\n", "**rejected** · прежняя запись\n"):
            with self.subTest(other=other):
                message = self.check(STATUS + other, code=1)
                self.assertIn("0001-access.md:4", message)
                self.assertIn("статус", message)

    def test_samples_cannot_supply_a_status_or_index_entry(self):
        for wrapper in ("<!--\n{}\n-->", "```md\n{}\n```", "~~~\n{}\n~~~", "    {}", "\t{}", "`{}`"):
            with self.subTest(wrapper=wrapper):
                self.assertIn("статус", self.check(wrapper.format(STATUS.strip()), code=1))
                self.assertIn("нет строки", self.check(index=wrapper.format(ROW.strip()), code=1))

    def test_examples_are_inert_in_cards_and_index(self):
        samples = ("<!--\n" + STATUS + ROW + MISSING + "\n-->\n"
                   "   ````md\n```\n" + ROW + STATUS + MISSING + "\n````\n"
                   "~~~\n" + MISSING + "\n~~~\n    " + MISSING + "\n"
                   "Пример ``код ` <!-- " + MISSING + "`` и <!-- " + MISSING + " --> текст\n")
        self.check(samples + "**accepted** · 2026-01-01\n", samples + ROW)

    def test_real_broken_link_after_comment_keeps_line_number(self):
        body = STATUS + "<!--\n" + MISSING + "\n--> " + MISSING + "\n"
        message = self.check(body, code=1)
        self.assertIn("0001-access.md:6", message)
        self.assertEqual(message.count("0002-gone.md"), 1)

    def test_unclosed_blocks_cannot_hide_a_contradiction(self):
        for opening in ("<!--", "```markdown", "~~~"):
            with self.subTest(opening=opening):
                message = self.check(STATUS + opening + "\n- Статус — rejected\n", code=1)
                self.assertIn("0001-access.md:4", message)
                message = self.check(index=ROW + opening + "\n" + ROW, code=1)
                self.assertIn("README.md:2", message)

    def test_inline_triple_backticks_cannot_hide_status(self):
        sample = "\n```пример```\n"
        self.check(STATUS + sample)
        body = STATUS + sample + "- Статус — rejected\n\n```\n```код```\n```\n"
        self.assertIn("повторный статус", self.check(body, code=1))
