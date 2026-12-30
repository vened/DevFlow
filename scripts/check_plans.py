"""Check released tasks against their pinned sources with today's validator."""
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = ROOT / "plugins/devflow/skills/planning/scripts/validate-plan.py"
# Only tasks whose acceptance depends on source files from a previous release.
ARCHIVED = {
    "5-check-runs": ("v0.5.0", "068a670b9b2f71358456e4d3079463c15c13e77c"),
    "6-behavior": ("v0.6.0", "d426cd5ac1d94743db55bf1ed7ff31b0c4b318ba"),
    "7-backlog": ("v0.7.0", "45595d3d6f1d12ab654c06d3786762ebe8413c4c"),
    "8-required-scenarios": ("v0.8.0", "127b12578fd208b130f2ccbb662c6953bfc8fac9"),
    "10-cucumber": ("v0.9.0", "512516ac88f138ee655bc3ba08cdb1556729595e"),
}


def check(plan, *options):
    return subprocess.call([sys.executable, "-B", VALIDATOR, "--brief", *options, plan])


def archived(plan, version, commit):
    print(f"{plan} — сверка с {version} ({commit[:7]})", flush=True)
    data = subprocess.check_output(["git", "archive", "--format=zip", commit], cwd=ROOT)
    with tempfile.TemporaryDirectory() as tmp, ZipFile(BytesIO(data)) as archive:
        archive.extractall(tmp)
        for member in archive.infolist():
            if not member.is_dir() and (member.external_attr >> 16) & 0o111:
                (Path(tmp) / member.filename).chmod(0o755)
        for name in ("plan.md", "what_done.md", "scope.jsonl"):
            path = plan.with_name(name)
            if path.is_symlink() or path.read_bytes() != (Path(tmp) / path).read_bytes():
                raise SystemExit(f"{path} отличается от {version}. Проверьте изменения истории.")
        return check(Path(tmp) / plan, "--complete", "--require-scope")


def main():
    plans = sorted(Path("docs/tasks").glob("*/plan.md"))
    for name in ARCHIVED:
        if Path("docs/tasks", name, "plan.md") not in plans:
            raise SystemExit(f"Пропал архивный план {name}.")
    for plan in plans:
        pin = ARCHIVED.get(plan.parent.name)
        code = archived(plan, *pin) if pin else check(plan)
        if code:
            return code
    return 0


if __name__ == "__main__":
    sys.exit(main())
