#!/usr/bin/env python3
"""Собирает проверенный переносимый ZIP из файлов плагина."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from probe_plan import SCOPE, VALIDATOR, probe_plan

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/devflow"


def validate(*args):
    subprocess.run([sys.executable, "-B", str(ROOT / "scripts/check.py"), *args], check=True)


def entries():
    for path in sorted(PLUGIN.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(PLUGIN)
        parts = rel.parts
        allowed = (
            rel.as_posix() in ("plugin.json", "assets/icon.svg")
            or parts[0] == "skills" and (
                parts[2:] in (("SKILL.md",), ("agents", "openai.yaml"))
                or len(parts) == 4 and parts[2] in ("references", "assets")
                and path.suffix == ".md"
                or rel.as_posix() == "skills/architecture/scripts/validate-registry.py"
                or rel in (VALIDATOR, SCOPE)
            )
        )
        if not allowed or any(part.startswith(".") for part in parts):
            raise SystemExit(f"Проверьте лишний файл в поставке: {rel}")
        yield rel.as_posix(), path.read_bytes()


def main():
    validate()
    version = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))["version"]
    output = ROOT / "dist" / f"devflow-{version}.zip"
    output.parent.mkdir(exist_ok=True)
    files = dict(entries())
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        archive = Path(tmp) / output.name
        # Стабильные даты, права и порядок файлов упрощают сравнение сборок.
        with ZipFile(archive, "w") as package:
            for name, content in files.items():
                info = ZipInfo(name)
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                package.writestr(info, content, compress_type=ZIP_DEFLATED)
        with ZipFile(archive) as package:
            if package.namelist() != list(files) or any(
                package.read(name) != content for name, content in files.items()
            ):
                raise SystemExit("Содержимое архива отличается от исходников")
            dest = Path(tmp) / "devflow"
            package.extractall(dest)
        validate("--plugin", str(dest))
        probe_plan(dest)
        archive.replace(output)
    print(f"{output} — файлов {len(files)}")


if __name__ == "__main__":
    main()
