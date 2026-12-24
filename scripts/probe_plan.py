#!/usr/bin/env python3
"""Проверяет валидатор из поставки на примерах из той же версии DevFlow."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

SKILLS = {"architecture", "discovery", "planning", "dev", "review", "release"}
PLANNING = Path("skills/planning")
VALIDATOR = PLANNING / "scripts/validate-plan.py"
SCOPE = PLANNING / "scripts/scope.py"
EXAMPLE = PLANNING / "references/plan-format.md"


def invoke(script, path, *flags, code=0):
    proc = subprocess.run([sys.executable, "-I", "-B", "-S", script, "--json", *flags, path],
                          cwd=path.parent, capture_output=True, encoding="utf-8", timeout=10)
    if proc.returncode != code:
        raise SystemExit(f"{script} {flags} — ожидался код {code}, получен {proc.returncode}. "
                         f"{proc.stdout}{proc.stderr}")
    data = json.loads(proc.stdout)
    if (data["result"] != ("invalid" if code else "valid")
            or bool(data["issues"]) != bool(code)
            or data["complete"] is not ("--complete" in flags and not code)):
        raise SystemExit(f"{script} — неверный результат для {flags}. {proc.stdout}")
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


def probe_scope(script, path, ready, done, evidence):
    """Replan a finished v3 task, then recheck the unchanged C1 out of order."""
    journal = path.with_name("what_done.md")
    journal.write_text("", encoding="utf-8")
    path.write_text(ready.replace("devflow:plan-v2", "devflow:plan-v3"), encoding="utf-8")
    scope = invoke(script, path, "--init-scope", "--source", "Учебное задание из справки")["scope"]
    if scope["revision"] != 1 or not path.with_name("scope.jsonl").is_file():
        raise SystemExit(f"{script} — исходный снимок v3 не создан")

    done = done.replace("devflow:plan-v2", "devflow:plan-v3")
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


def probe_plan(plugin):
    plugin = plugin.resolve()
    source = Path(__file__).resolve().parents[1] / "plugins/devflow"
    for resource in (VALIDATOR, SCOPE):
        target = (plugin / resource).resolve()
        original = source / resource
        if (not target.is_relative_to(plugin) or not target.is_file()
                or not original.is_file() or target.read_bytes() != original.read_bytes()):
            raise SystemExit(f"{target} — файл отсутствует или отличается от проверяемого исходника")
    script = plugin / VALIDATOR

    reference = (plugin / EXAMPLE).read_text(encoding="utf-8")
    blocks = re.findall(r"^```markdown\n(.*?)^```$", reference, re.M | re.S)
    if len(blocks) < 2:
        raise SystemExit(f"{plugin / EXAMPLE} — нужны примеры плана и журнала")
    ready, evidence = blocks[:2]
    broken = ready.replace("C3 · R2 · F2", "C3 · R2 · F1")
    done = re.sub(r"^ready$", "done", ready, flags=re.M).replace("- [ ] ", "- [x] ")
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path, help="каталог плагина с plugin.json")
    probe_plan(parser.parse_args().plugin)
