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
EXAMPLE = PLANNING / "references/plan-format.md"


def verify(script, path, *, final=False, errors=(), confirmed=0):
    flags = ["--complete"] if final else []
    proc = subprocess.run([sys.executable, "-I", "-B", "-S", script, "--json", *flags, path],
                          cwd=path.parent, capture_output=True, encoding="utf-8", timeout=10)
    code = 1 if errors else 0
    if proc.returncode != code:
        raise SystemExit(f"{script} — ожидался код {code}, получен {proc.returncode}. "
                         f"{proc.stdout}{proc.stderr}")
    data = json.loads(proc.stdout)
    issues = {issue["code"] for issue in data["issues"]}
    coverage = {"total": 3, "checked": 3 if final else 0, "confirmed": confirmed}
    if (data["result"] != ("invalid" if errors else "valid") or issues != set(errors)
            or data["complete"] is not (final and not errors)
            or data["verification_scope"] != "structure_and_journal"
            or data["coverage"] != coverage):
        raise SystemExit(f"{script} — неверная диагностика для {flags}, {errors}. {proc.stdout}")
    if not errors and [item["criterion"] for item in data["final_checks"]] != ["C3"]:
        raise SystemExit(f"{script} — пример должен ссылаться на C3 в финале")


def probe_plan(plugin):
    script = (plugin / VALIDATOR).resolve()
    source = Path(__file__).resolve().parents[1] / "plugins/devflow" / VALIDATOR
    if not script.is_relative_to(plugin.resolve()) or script.read_bytes() != source.read_bytes():
        raise SystemExit(f"{script} — валидатор отличается от проверяемого исходника")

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
    print("Примеры ready и done приняты. Ошибки фазы, доказательств, финала и требований обнаружены.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path, help="каталог плагина с plugin.json")
    probe_plan(parser.parse_args().plugin)
