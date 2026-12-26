"""Registry format, project boundary and legacy plans without Git or third-party packages."""
from pathlib import Path
import runpy
import tempfile
import unittest

MODULE = Path(__file__).resolve().parents[1] / "plugins/devflow/skills/backlog/scripts/registry.py"
registry = runpy.run_path(str(MODULE))
load, parse, render = (registry[name] for name in ("load", "parse", "render"))

HEADER = "# Бэклог\n\n"
CARD = """## #8. Поиск
- Тип — feature
- Приоритет — P2
- Статус — backlog
- Источник — Заметки после обсуждения
- Результат — Поиск находит «Планы» по «ЛАН».
"""


def card(number=8, state="backlog", links=""):
    return CARD.replace("#8", f"#{number}").replace("backlog", state) + links


class RegistryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.docs = self.root / "docs"
        self.path = self.docs / "backlog.md"
        self.tasks = self.docs / "tasks"
        self.tasks.mkdir(parents=True)

    def plan(self, number, text):
        path = self.tasks / f"{number}-поиск" / "plan.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8-sig")
        return path

    def test_round_trip_sections_without_loading_plans(self):
        with_links = card(8, "plan", "- Зависит от — #1, #2\n- Связано с — #3\n- Конфликтует с — #4\n")
        text = HEADER + with_links + "\n" + card(2)
        parsed = parse(text.replace("\n", "\r\n"))
        self.assertEqual(list(parsed), [8, 2])
        self.assertEqual(parsed[8]["status"], "plan")
        self.assertEqual(parsed[8]["depends"], [1, 2])
        self.assertIsNone(parsed[8]["plan"])
        self.assertEqual(parsed[2]["related"], [])
        self.assertEqual(HEADER + "\n\n".join(map(render, parsed.values())) + "\n", text)
        self.assertFalse(self.path.exists())
        with self.assertRaises(ValueError):
            render(dict(parsed[8], title="Ошибка\n## #7. Скрытая строка"))

    def test_strict_format(self):
        for bad in ("", "## Бэклог", HEADER + "строка", HEADER + CARD + CARD,
                    HEADER + CARD + "- Источник — ещё\n", HEADER + "- Тип — idea\n" + CARD,
                    HEADER + CARD + "- Зависит от — #1, #1", HEADER + CARD + "- Связано с — #0",
                    HEADER + CARD + "- Связано с — #1, ", HEADER + CARD + "- Конфликтует с — 1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse(bad)
        for old, new in (("#8", "#0"), ("#8", "#08"), ("Поиск", "   "), ("Источник", "Ссылка"),
                         ("feature", "unknown"), ("P2", "P4"), ("backlog", "done"),
                         ("- Тип — feature", ""), ("Заметки после обсуждения", " "),
                         ("Поиск", "<!-- скрыть бэклог")):
            with self.subTest(new=new), self.assertRaises(ValueError):
                parse(HEADER + CARD.replace(old, new))

    def test_auto_inclusion_is_read_only(self):
        self.plan(2, "# План — Экспорт\n## Статус\nready\n## Требования\nНе читать журнал.")
        self.plan(10, "# Исследование\nДополнительный материал без статуса.")
        self.plan(14, "~~~md\n## Статус\ndone\n~~~")
        (self.tasks / "старый-план").mkdir()
        (self.tasks / "1-пусто").mkdir()
        (self.tasks / "2-поиск/what_done.md").write_bytes(b"\xff")
        items = load(self.path)
        self.assertEqual(set(items), {2, 10, 14})
        self.assertEqual(items[2]["title"], "Экспорт")
        self.assertEqual(items[2]["status"], "ready")
        self.assertEqual(items[2]["state"], "legacy")
        self.assertEqual(items[2]["plan"], "docs/tasks/2-поиск/plan.md")
        self.assertEqual(items[10]["status"], "legacy")
        self.assertEqual(items[14]["status"], "legacy")
        self.assertFalse(self.path.exists())

    def test_plan_is_authoritative(self):
        self.path.write_text(HEADER + card(8, "plan"), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "не найден"):
            load(self.path)
        for status in ("draft", "ready", "blocked", "in_progress", "done"):
            self.plan(8, "# План — Тема\n<!--\n## Статус\ndone\n-->\n"
                         "```markdown\n## Статус\ndone\n```\n\n    ## Статус\n    done\n"
                         f"## Статус\n{status}\n## Требования")
            index = load(self.path)
            self.assertEqual(index[8]["status"], status)
            self.assertEqual(render(index[8]), card(8, "plan").strip())
            if status != "done":
                view = load(self.path, HEADER + card(8, "paused"))
                self.assertEqual(view[8]["status"], "paused")
                self.assertEqual(view[8]["plan"], index[8]["plan"])
        for state in ("paused", "backlog", "cancelled"):
            with self.subTest(state=state), self.assertRaises(ValueError):
                load(self.path, HEADER + card(8, state))
        self.assertEqual(self.path.read_text(), HEADER + card(8, "plan"))

    def test_ambiguous_plans_fail_closed(self):
        for text in ("## Статус\nunknown", "## Статус\n\n", "## Статус\ndone\nblocked",
                     "## Статус\nready\n## Статус\ndone", "<!-- devflow:plan-v3 -->\n# Без статуса",
                     "## Статус\ndone\n<!-- незакрытый комментарий"):
            self.plan(8, text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                load(self.path)
        self.plan(8, "## Статус\nready")
        (self.tasks / "8-другая").mkdir()
        with self.assertRaisesRegex(ValueError, "повтор"):
            load(self.path)

    def test_graph(self):
        self.plan(3, "## Статус\ndone")
        links = "- Зависит от — #3, #9\n- Связано с — #9\n- Конфликтует с — #9\n"
        items = load(self.path, HEADER + card(8, links=links) + card(9, links="- Связано с — #8\n"))
        self.assertEqual(items[8]["depends"], [3, 9])
        self.assertEqual(items[9]["conflicts"], [])
        for field in ("Зависит от", "Связано с", "Конфликтует с"):
            for target in (8, 12):
                with self.subTest(field=field, target=target), self.assertRaises(ValueError):
                    load(self.path, HEADER + card(8, links=f"- {field} — #{target}\n"))
        cycle = "".join(card(number, links=f"- Зависит от — #{other}\n")
                        for number, other in ((4, 5), (5, 6), (6, 4)))
        with self.assertRaisesRegex(ValueError, "#4 → #5 → #6 → #4"):
            load(self.path, HEADER + cycle)

    def test_long_chain(self):
        text = "".join(card(number, links=f"- Зависит от — #{number+1}\n") for number in range(1, 1100))
        self.assertEqual(len(load(self.path, HEADER + text + card(1100))), 1100)

    def test_reject_links_in_project(self):
        for path in (self.path, self.tasks / "8-каталог", self.tasks / "2-слово/plan.md"):
            path.parent.mkdir(exist_ok=True)
            path.symlink_to(self.root / "нет")
            with self.subTest(path=path), self.assertRaises(ValueError):
                load(self.path, HEADER)
            path.unlink()
        self.tasks.rename(self.root / "elsewhere")
        self.tasks.symlink_to(self.root / "elsewhere")
        with self.assertRaises(ValueError):
            load(self.path)
