#!/usr/bin/env python3
"""Проверяет CLI из поставки на примерах из той же версии DevFlow."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SKILLS = {"architecture", "backlog", "discovery", "planning", "dev", "review", "release"}
BACKLOG = Path("skills/backlog/scripts/backlog.py")
BACKLOG_SCRIPTS = (BACKLOG, BACKLOG.with_name("registry.py"))
PLANNING = Path("skills/planning")
VALIDATOR = PLANNING / "scripts/validate-plan.py"
SCOPE = PLANNING / "scripts/scope.py"
RUN_CHECK = PLANNING / "scripts/run-check.py"
PLANNING_SCRIPTS = (
    VALIDATOR, SCOPE, RUN_CHECK, PLANNING / "scripts/behavior.py", PLANNING / "scripts/cucumber.py",
    PLANNING / "scripts/runs.py", PLANNING / "scripts/workspace.py", PLANNING / "scripts/execute.py",
)
SCRIPTS = (*PLANNING_SCRIPTS, *BACKLOG_SCRIPTS, Path("skills/architecture/scripts/validate-registry.py"))
EXAMPLE = PLANNING / "references/plan-format.md"


def call_json(script, cwd, *args, code):
    proc = subprocess.run([sys.executable, "-I", "-S", "-B", script, *args],
                          cwd=cwd, capture_output=True, encoding="utf-8", timeout=10)
    if proc.returncode != code:
        raise SystemExit(f"{script} {args} — ожидался код {code}, получен {proc.returncode}. "
                         f"{proc.stdout}{proc.stderr}")
    return json.loads(proc.stdout)


def invoke(script, path, *flags, code=0):
    data = call_json(script, path.parent, "--json", *flags, path, code=code)
    if (data["result"] != ("invalid" if code else "valid")
            or bool(data["issues"]) != bool(code)
            or data["complete"] is not ("--complete" in flags and not code)):
        raise SystemExit(f"{script} — неверный результат для {flags}. {data}")
    return data


def verify(script, path, *, final=False, errors=(), confirmed=0):
    flags = ["--complete"] if final else []
    data = invoke(script, path, *flags, code=1 if errors else 0)
    issues = {issue["code"] for issue in data["issues"]}
    coverage = {"total": 3, "checked": 3 if final else 0, "confirmed": confirmed}
    if (issues != set(errors)
            or data["verification_scope"] != "structure_and_journal"
            or data["coverage"] != coverage):
        raise SystemExit(f"{script} — неверная диагностика для {flags}, {errors}. {data}")
    if not errors and [item["criterion"] for item in data["final_checks"]] != ["C3"]:
        raise SystemExit(f"{script} — пример должен ссылаться на C3 в финале")


def finished(ready):
    return re.sub(r"^ready$", "done", ready, flags=re.M).replace("- [ ] ", "- [x] ")


def technical(plan):
    return (plan.replace("devflow:plan-v2", "devflow:plan-v3")
            + "\n## Поведение\n- R1,R2 · техническое · Проверяем прежний контракт поиска.\n")


def probe_scope(script, path, ready, done, evidence):
    """Replan a finished v3 task, then recheck the unchanged C1 out of order."""
    journal = path.with_name("what_done.md")
    journal.write_text("", encoding="utf-8")
    path.write_text(ready.replace("devflow:plan-v2", "devflow:plan-v3"), encoding="utf-8")
    rejected = invoke(script, path, "--init-scope", "--source", "Проба пропуска", code=1)
    if not any(i["code"] == "behavior_required" for i in rejected["issues"]) or path.with_name("scope.jsonl").exists():
        raise SystemExit("Зафиксирована постановка без решения о поведении")
    path.write_text(technical(ready), encoding="utf-8")
    scope = invoke(script, path, "--init-scope", "--source", "Учебное задание из справки")["scope"]
    if scope["revision"] != 1 or not path.with_name("scope.jsonl").is_file():
        raise SystemExit(f"{script} — исходный снимок v3 не создан")

    done = technical(done)
    path.write_text(done, encoding="utf-8")
    journal.write_text(evidence, encoding="utf-8")
    invoke(script, path, "--complete", "--scope-head", scope["head"])
    revised = re.sub(r"^(- \[x\] C2 · R1 · F2 — ).*$", r"\1По «пЛаН» видны только «Планы».", done, flags=re.M)
    path.write_text(revised, encoding="utf-8")
    pending = invoke(script, path, "--complete", code=1)["scope"]["pending"]
    if not any(item["id"] == "C2" for item in pending):
        raise SystemExit(f"{script} — пропущено изменение текста C2")

    reopened = (re.sub(r"^done$", "in_progress", revised, flags=re.M)
                .replace("[x] F2 выполнена", "[ ] F2 выполнена").replace("[x] C2 ·", "[ ] C2 ·"))
    path.write_text(reopened, encoding="utf-8")
    change = invoke(script, path, "--record-change", "--source", "Решение владельца учебной задачи",
                    "--reason", "Проверить смешанный регистр")["scope"]
    if change["revision"] != 2 or change["head"] == scope["head"] or "C2" not in change["changed"]:
        raise SystemExit(f"{script} — новая версия C2 не сохранена")
    path.write_text(revised, encoding="utf-8")
    stale = invoke(script, path, "--complete", code=1)
    if stale["scope"]["stale"] != ["C2"]:
        raise SystemExit(f"{script} — прежнее подтверждение C2 должно устареть")

    with journal.open("a", encoding="utf-8") as log:
        log.write("\n- Доказательство C2 · R1 · F2 · v1 · pass — Ввели «ЛАН» → видны только «Планы».\n")
    late = invoke(script, path, "--complete", code=1)
    if late["scope"]["stale"] != ["C2"] or late["coverage"]["confirmed"] != 2:
        raise SystemExit(f"{script} — запоздалый результат v1 не должен подтверждать C2 версии 2")

    with journal.open("a", encoding="utf-8") as log:
        log.write("- Доказательство C2 · R1 · F2 · v2 · pass — Ввели «пЛаН» → видны только «Планы».\n")
    result = invoke(script, path, "--complete", "--require-scope", "--scope-head", change["head"])
    if result["coverage"]["confirmed"] != 3 or result["scope"]["stale"]:
        raise SystemExit(f"{script} — повторная проверка не подтвердила 3 критерия")

    failure = "- Доказательство C1 · R1 · F1 · v2 · fail — Поиск «ЛАН» → видна заметка с совпадением только в тексте.\n"
    attempts = (journal.read_text(encoding="utf-8") + failure
                + "- Доказательство C1 · R1 · F1 · v1 · pass — Поиск «ЛАН» → видны только «Планы».\n")
    journal.write_text(attempts, encoding="utf-8")
    failed = invoke(script, path, "--complete", code=1)
    if failed["coverage"]["confirmed"] != 2:
        raise SystemExit(f"{script} — запоздалый pass v1 не должен отменять fail v2 по неизменённому C1")

    recovered = attempts + "- Доказательство C1 · R1 · F1 · v2 · pass — Поиск «ЛАН» → видны только «Планы».\n"
    journal.write_text(recovered + "    " + failure, encoding="utf-8")
    damaged = invoke(script, path, "--complete", code=1)
    if not any(issue["code"] == "evidence_format" for issue in damaged["issues"]):
        raise SystemExit(f"{script} — пропущен отступ перед fail v2 по C1")
    journal.write_text(recovered, encoding="utf-8")
    if invoke(script, path, "--complete")["coverage"]["confirmed"] != 3:
        raise SystemExit(f"{script} — свежий pass v2 по C1 должен восстановить все 3 подтверждения")


def probe_run(plugin, path, ready, partial):
    script = plugin / VALIDATOR
    ready = technical(ready).replace("C2 · R1 · F2 — ", "C2 · R1 · F2 — [run] ")
    path.write_text(ready, encoding="utf-8")
    journal = path.with_name("what_done.md")
    journal.write_text("", encoding="utf-8")
    scope = invoke(script, path, "--init-scope", "--source", "Проверка поиска из поставки")["scope"]
    journal.write_text(partial.replace("· pass —", "· v1 · pass —"), encoding="utf-8")
    example = path.with_name("example.py")
    source = ('import sys\n'
              'query = sys.argv[1] if len(sys.argv) > 1 else "ЛАН"\n'
              'found = [s for s in ["Дом", "Планы"] if query.casefold() in s.casefold()]\n'
              'sys.exit(0 if found == ["Планы"] else 1)\n')
    example.write_text(source, encoding="utf-8")

    def run(*args, code=0):
        plan = path.read_bytes()
        before = journal.read_bytes()
        result = call_json(plugin / RUN_CHECK, path.parent, path, "--criterion", "C2",
                           "--input", example.name, "--scope-head", scope["head"], "--json",
                           "--", sys.executable, "-B", example.name, *args, code=code)
        if result["result"] != ("fail" if code else "pass") or result["exit_code"] != code:
            raise SystemExit(f"{RUN_CHECK} — неверный результат команды для C2")
        after = journal.read_bytes()
        if (path.read_bytes() != plan or not after.startswith(before)
                or len(after[len(before):].strip().splitlines()) != 1):
            raise SystemExit(f"{RUN_CHECK} — ожидалась одна новая строка журнала без правок плана")

    run()
    path.write_text(finished(ready), encoding="utf-8")
    flags = ("--require-run", "C2", "--complete")
    invoke(script, path, *flags)
    example.write_text(source.replace("ЛАН", "ДОМ"), encoding="utf-8")
    stale = invoke(script, path, *flags, code=1)
    if not any(issue["code"] == "stale_run" for issue in stale["issues"]):
        raise SystemExit(f"{script} — не обнаружена подмена example.py")

    example.write_text(source, encoding="utf-8")
    invoke(script, path, *flags)
    run("ДОМ", code=1)
    failed = invoke(script, path, *flags, code=1)
    if failed["coverage"]["confirmed"] != 2:
        raise SystemExit(f"{script} — неудачная команда должна отменить подтверждение C2")
    run()
    if invoke(script, path, *flags)["coverage"]["confirmed"] != 3:
        raise SystemExit(f"{script} — успешный повтор не восстановил подтверждение C2")


def probe_behavior(plugin):
    """Test the additional dependency in a build environment, not the stdlib smoke test."""
    with tempfile.TemporaryDirectory(prefix="devflow-scenarios-") as tmp:
        root = Path(tmp)
        path = root / "docs/tasks/1-search/plan.md"
        path.parent.mkdir(parents=True)
        path.with_name("what_done.md").touch()
        skill = (plugin / PLANNING / "SKILL.md").read_text(encoding="utf-8")
        sample = re.search(r"^```markdown\n(.*?)^```$", skill, re.M | re.S)
        if not sample or "[run] " not in sample[1]:
            raise SystemExit("Нужен пример v3 с [run] в planning")
        path.write_text(sample[1], encoding="utf-8")
        feature = root / "docs/behavior/search.feature"
        feature.parent.mkdir()
        guide = (plugin / PLANNING / "references/behavior.md").read_text(encoding="utf-8")
        example = re.search(r"^```gherkin\n(.*?)^```$", guide, re.M | re.S)
        if not example or "@S1" not in example[1]:
            raise SystemExit("Нужен связанный пример Gherkin из справки")
        feature.write_text(example[1], encoding="utf-8")
        feature.with_name("cucumber.json").write_text('{"inputs":["steps.js"]}', encoding="utf-8")
        (root / "steps.js").touch()
        command = [sys.executable, "-I", "-B", plugin / VALIDATOR, path, "--json", "--brief"]
        first = subprocess.check_output([*command, "--init-scope", "--source", "Проба ZIP"], cwd=root, timeout=10)
        if json.loads(first)["open"] != ["C1"]:
            raise SystemExit("Проверьте краткий отчёт v3")
        empty = subprocess.run([sys.executable, "-I", "-B", plugin / RUN_CHECK, path, "--criterion", "C1",
                                "--tests", "cucumber", "--json", "--", sys.executable, "-I", "-c", "pass"],
                               cwd=root, capture_output=True, timeout=10)
        if empty.returncode != 1 or json.loads(empty.stdout)["tests"]["scenarios"] != {"S1": "invalid"}:
            raise SystemExit("Регистратор должен отклонить нулевой код без отчёта Cucumber")
        brief = json.loads(subprocess.check_output(command, cwd=root, timeout=10))
        if brief["runs"]["C1"]["status"] != "blocked":
            raise SystemExit("В сводке пропущен отказ Cucumber")
        feature.write_text(example[1] + "    И список пуст\n", encoding="utf-8")
        check = subprocess.run(command, cwd=root, capture_output=True, timeout=10)
        if check.returncode != 1 or json.loads(check.stdout)["issues"][0]["code"] != "scope_drift":
            raise SystemExit("Не замечена подмена связанного сценария")
    print("Gherkin — обнаружено изменение S1. Команда без отчёта Cucumber не подтверждает C1.")


def probe_backlog(plugin):
    with tempfile.TemporaryDirectory(prefix="devflow-backlog-") as tmp:
        root = Path(tmp)
        path = root / "docs/backlog.md"

        def cli(*args, code=0):
            return call_json(plugin / BACKLOG, root, path, "--json", *args, code=code)

        for title in ("Поиск", "Экспорт"):
            cli("--add", title, "--source", "Проба", "--result", "Проверка выбора")
        before = path.read_bytes()
        selected = cli("--select", "Экспорт")["items"]
        if ([i["id"] for i in selected] != [2] or selected[0]["action"] != "planning"
                or before != path.read_bytes() or (root / "docs/tasks").exists()):
            raise SystemExit("Ошибка отложенного планирования")
        cli("--edit", "1", "--depends", "2")
        before = path.read_bytes()
        cli("--edit", "2", "--depends", "1", code=1)
        cli("--select", "1", code=1)
        if path.read_bytes() != before:
            raise SystemExit("Неудачная операция изменила бэклог")
    print("Бэклог — проверены выбор второй задачи, зависимость и отказ при цикле.")


def probe_plan(plugin):
    plugin = plugin.resolve()
    source = Path(__file__).resolve().parents[1] / "plugins/devflow"
    for resource in (*PLANNING_SCRIPTS, *BACKLOG_SCRIPTS):
        target = (plugin / resource).resolve()
        original = source / resource
        if (not target.is_relative_to(plugin) or not target.is_file()
                or not original.is_file() or target.read_bytes() != original.read_bytes()):
            raise SystemExit(f"{target} — файл отсутствует или отличается от проверяемого исходника")
    script = plugin / VALIDATOR
    probe_backlog(plugin)

    reference = (plugin / EXAMPLE).read_text(encoding="utf-8")
    blocks = re.findall(r"^```markdown\n(.*?)^```$", reference, re.M | re.S)
    if len(blocks) < 2:
        raise SystemExit(f"{plugin / EXAMPLE} — нужны примеры плана и журнала")
    ready, evidence = blocks[:2]
    broken = ready.replace("C3 · R2 · F2", "C3 · R2 · F1")
    done = finished(ready)
    partial, removed = re.subn(r"^- Доказательство C2 · R1 · F2 · .*?$", "", evidence, flags=re.M)
    if broken == ready or removed != 1:
        raise SystemExit(f"{plugin / EXAMPLE} — проверьте примеры C2 и C3")

    with tempfile.TemporaryDirectory(prefix="devflow-plan-") as tmp:
        path = Path(tmp) / "plan.md"
        journal = path.with_name("what_done.md")
        journal.write_text("", encoding="utf-8")
        path.write_text(ready, encoding="utf-8")
        verify(script, path)
        # Оба ID существуют, но у F1 в основании только R1.
        path.write_text(broken, encoding="utf-8")
        verify(script, path, errors=("mismatch", "uncovered"))

        path.write_text(done, encoding="utf-8")
        journal.write_text(evidence, encoding="utf-8")
        verify(script, path, final=True, confirmed=3)
        journal.write_text(partial, encoding="utf-8")
        verify(script, path, final=True, errors=("missing_evidence",), confirmed=2)
        journal.write_text(evidence + "\n- Доказательство: C3 · R2 · F2 · fail — Очистка → Список пуст.\n",
                           encoding="utf-8")
        verify(script, path, final=True, errors=("evidence_format", "missing_evidence"), confirmed=2)
        journal.write_text(evidence, encoding="utf-8")
        path.write_text(done + "\n- [x] Проверка без ссылки.\n", encoding="utf-8")
        verify(script, path, final=True, errors=("final_link",), confirmed=3)
        path.write_text(done.replace("## Требования", "## Требования\n1. R3 — Сохранить порядок."),
                        encoding="utf-8")
        verify(script, path, final=True, errors=("requirement",), confirmed=3)
        probe_scope(script, path, ready, done, evidence)
    print("Примеры v2 проверены. В v3 обнаружены подмена C2 и отступ перед fail, поздний pass v1 не отменил fail v2 по C1.")
    with tempfile.TemporaryDirectory(prefix="devflow-run-") as tmp:
        probe_run(plugin, Path(tmp) / "plan.md", ready, partial)
    print("Запуск C2 подтверждён. Подмена example.py и неуспех команды сорвали приёмку, повтор её восстановил.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path, help="каталог плагина с plugin.json")
    probe_plan(parser.parse_args().plugin)
