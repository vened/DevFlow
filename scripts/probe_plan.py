#!/usr/bin/env python3
"""Проверяет валидатор из поставки на примере из той же версии DevFlow."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

PLANNING = Path("skills/task-planning")
VALIDATOR = PLANNING / "scripts/validate-plan.py"
EXAMPLE = PLANNING / "references/plan-format.md"


def probe_plan(plugin):
    script = (plugin / VALIDATOR).resolve()
    source = Path(__file__).resolve().parents[1] / "plugins/devflow" / VALIDATOR
    if not script.is_relative_to(plugin.resolve()) or script.read_bytes() != source.read_bytes():
        raise SystemExit(f"{script} — валидатор отличается от проверяемого исходника")

    reference = (plugin / EXAMPLE).read_text(encoding="utf-8")
    match = re.search(r"^```markdown\n(.*?)^```$", reference, re.M | re.S)
    if not match or match[1].count("R2 · F2") != 1:
        raise SystemExit(f"{plugin / EXAMPLE} — нужен пример с одним критерием R2 · F2")
    example = match[1]
    # Оба ID существуют, но у F1 в основании только R1.
    broken = example.replace("R2 · F2", "R2 · F1")
    with tempfile.TemporaryDirectory(prefix="devflow-plan-") as tmp:
        path = Path(tmp) / "plan.md"
        for text, code, result in ((example, 0, "valid"), (broken, 1, "invalid")):
            path.write_text(text, encoding="utf-8")
            proc = subprocess.run([sys.executable, "-I", "-B", "-S", script, "--json", path],
                                  cwd=tmp, capture_output=True, encoding="utf-8", timeout=10)
            if proc.returncode != code:
                raise SystemExit(f"{script} — ожидался код {code}, получен {proc.returncode}. "
                                 f"{proc.stdout}{proc.stderr}")
            data = json.loads(proc.stdout)
            issues = {issue["code"] for issue in data["issues"]}
            expected = {"mismatch", "uncovered"} if code else set()
            if data["result"] != result or issues != expected:
                raise SystemExit(f"{script} — неверная диагностика для {result}. {proc.stdout}")
    print("Проверка плана — пример принят, подмена фазы обнаружена")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", type=Path, help="каталог плагина с plugin.json")
    probe_plan(parser.parse_args().plugin)
