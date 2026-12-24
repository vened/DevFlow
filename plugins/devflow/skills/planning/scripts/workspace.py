"""Content snapshots are local reads. Only an explicit check asks Git for context."""
import hashlib
import os
from pathlib import Path
import stat
import subprocess


SKIP = {".git", "__pycache__", ".venv", ".pytest_cache", "node_modules"}


def root_for(plan: Path) -> Path:
    plan = Path(os.path.abspath(plan))
    if plan.name == "plan.md" and plan.parts[-4:-2] == ("docs", "tasks"):
        return plan.parents[3]
    return plan.parent


def _selection(plan, inputs):
    root = root_for(plan)
    task = Path(os.path.abspath(plan)).relative_to(root)
    documents = {name.lower(): task.with_name(name) for name in (task.name, "what_done.md", "scope.jsonl")}

    def excluded(path):
        # A case or Unicode spelling variant can name the very same file on macOS.
        name = path.name.lower()
        canonical = path.with_name(name) if name in SKIP else documents.get(name)
        if canonical is None:
            return False
        if canonical == path:
            return True
        try:
            return os.path.samestat((root / path).lstat(), (root / canonical).lstat())
        except FileNotFoundError:
            return False

    if not isinstance(inputs, list) or not inputs:
        raise ValueError("Нужен хотя бы один путь --input.")
    paths = []
    for name in inputs:
        if not isinstance(name, str) or not name or "\0" in name:
            raise ValueError("Путь --input должен быть непустой строкой.")
        path = Path(name)
        if path.anchor or ".." in path.parts:
            raise ValueError(f"Недопустимый путь --input {name!r}.")
        parent = Path()
        for part in (".", *path.parts):
            parent /= part
            if excluded(parent) or (root / parent).is_symlink():
                raise ValueError(f"Служебный путь или ссылка в --input {name!r}.")
        paths.append(path)
    return root, excluded, paths


def _digest(path, info):
    digest = hashlib.sha256(b"\x01" if info.st_mode & 0o111 else b"\x00")
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with open(path, "rb", opener=lambda name, mode: os.open(name, mode | flags)) as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError(f"Файл заменён при чтении {path}.")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def snapshot(plan: Path, inputs: list[str]) -> dict[str, str]:
    root, excluded, pending = _selection(plan, inputs)
    files = {}
    while pending:
        path = pending.pop()
        full = root / path
        info = full.lstat()
        if stat.S_ISDIR(info.st_mode):
            for entry in full.iterdir():
                child = entry.relative_to(root)
                if not excluded(child):
                    pending.append(child)
        elif stat.S_ISREG(info.st_mode):
            files[path.as_posix()] = _digest(full, info)
        else:
            raise ValueError(f"Ожидался обычный файл или каталог без ссылок {path}.")
    if not files:
        raise ValueError("По указанным путям нет входных файлов.")
    return dict(sorted(files.items()))


def git_info(plan: Path, inputs: list[str]) -> dict:
    root, excluded, paths = _selection(plan, inputs)
    command = ["git", "--no-optional-locks", "--literal-pathspecs", "-c", "core.fsmonitor=false",
               "-c", f"core.hooksPath={os.devnull}"]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="")

    def git(*args, unborn=False):
        proc = subprocess.run([*command, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=10)
        if proc.returncode and not (unborn and proc.returncode == 1):
            raise OSError("Не удалось получить состояние Git.")
        return os.fsdecode(proc.stdout)

    try:
        prefix = git("rev-parse", "--show-prefix").removesuffix("\n")
    except (OSError, subprocess.TimeoutExpired):
        return {"commit": None, "changed": []}
    try:
        # Even 'status' may run clean filters while comparing the index to disk.
        for key in git("config", "--null", "--name-only", "--list").split("\0"):
            if key.startswith("filter.") and key.endswith((".clean", ".process", ".required")):
                if "=" in key:
                    raise ValueError("Недопустимое имя фильтра Git.")
                command.extend(["-c", key + ("=false" if key.endswith(".required") else "=")])
        commit = git("rev-parse", "--verify", "--quiet", "HEAD", unborn=True).strip()
        status = git("status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
                     "--ignore-submodules=all", "--", *paths)
    except subprocess.TimeoutExpired as exc:
        raise OSError("Git не ответил за 10 секунд.") from exc
    changed = set()
    for row in status.split("\0"):
        if row and row[3:].startswith(prefix):
            path = Path(row[3 + len(prefix):])
            if not excluded(path) and not any(map(excluded, path.parents)):
                changed.add(path.as_posix())
    return {"commit": commit or None, "changed": sorted(changed)}
