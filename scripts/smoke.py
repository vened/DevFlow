#!/usr/bin/env python3
"""Временный профиль Codex CLI. Установка, чтение через app-server и сверка файлов."""
import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import tempfile
from threading import Thread

from probe_plan import probe_plan

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/devflow"
PLUGIN_ID = "devflow@devflow-local"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def inspect_server(exe, env, cwd, version):
    # Не открываем чат и не запускаем модель. Нужны только метаданные.
    proc = subprocess.Popen([exe, "app-server", "--listen", "stdio://"],
                            cwd=cwd, env=env, text=True, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, encoding="utf-8")
    lines = Queue()

    def read():
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    def send(number, method, params):
        request = {"method": method, "params": params}
        if number is not None:
            request["id"] = number
        print(json.dumps(request), file=proc.stdin, flush=True)
        if number is None:
            return
        while True:
            try:
                line = lines.get(timeout=20)
            except Empty:
                raise SystemExit(f"Нет ответа от Codex на {method}")
            require(line, f"Codex завершился до ответа на {method}")
            message = json.loads(line)
            if message.get("id") != number:
                continue
            require("result" in message, f"{method}: {message.get('error')}")
            return message["result"]

    thread = Thread(target=read, daemon=True)
    thread.start()
    try:
        send(1, "initialize", {"clientInfo": {"name": "devflow_test", "version": version}})
        send(None, "initialized", {})
        listing = send(2, "skills/list", {"cwds": [str(cwd)], "forceReload": True})
        detail = send(3, "plugin/read", {
            "marketplacePath": str(ROOT / ".agents/plugins/marketplace.json"),
            "pluginName": "devflow",
        })
        return listing["data"][0], detail["plugin"]
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        thread.join(timeout=2)
        proc.stdout.close()


def files(directory):
    return {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}


def test(work):
    exe = shutil.which("codex")
    require(exe, "Нужен Codex CLI с командами plugin и app-server")
    for child in ("home", "codex", "other", "tmp"):
        (work / child).mkdir()
    cwd = work / "other"
    env = {"HOME": str(work / "home"), "CODEX_HOME": str(work / "codex"),
           "XDG_CONFIG_HOME": str(work / "home/.config"), "TMPDIR": str(work / "tmp"),
           "PATH": os.environ["PATH"], "LANG": "en_US.UTF-8"}

    def plugin(*args):
        return json.loads(subprocess.check_output([exe, "plugin", *args, "--json"],
                                                  cwd=cwd, env=env, timeout=40))

    plugin("marketplace", "add", str(ROOT))
    result = plugin("add", PLUGIN_ID)
    cache = Path(result["installedPath"]).resolve()
    require(cache.is_relative_to(work / "codex"), "Кеш вне временного профиля")
    require(files(cache) == files(PLUGIN), "Состав установленного плагина отличается")
    version = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))["version"]
    require(result["version"] == version, "Установлена другая версия")
    probe_plan(cache)
    listing, detail = inspect_server(exe, env, cwd, version)
    summary = detail["summary"]
    require(summary["id"] == PLUGIN_ID and summary["enabled"] and summary["installed"],
            "Плагин не активен")
    require(not listing["errors"], str(listing["errors"]))
    expected = {"devflow:" + p.parent.name for p in (PLUGIN / "skills").glob("*/SKILL.md")}
    active = [s for s in listing["skills"] if s.get("pluginId") == PLUGIN_ID]
    for group in (detail["skills"], active):
        require(len(group) == len(expected) == 6 and {s["name"] for s in group} == expected,
                "В Codex видны не все шесть скиллов или есть дубликаты")
        for skill in group:
            name = skill["name"]
            require(skill["enabled"] and "$" + name in skill["interface"]["defaultPrompt"],
                    f"Проверьте доступность и подсказку {name}")
    for skill in active:
        expected_path = cache / "skills" / skill["name"].split(":")[1] / "SKILL.md"
        require(Path(skill["path"]).resolve() == expected_path, "Загружена посторонняя копия")
    print(f"{PLUGIN_ID} {version} — установка и чтение подтверждены")
    print(" ".join(sorted(expected)))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="devflow-test-") as tmp:
        test(Path(tmp).resolve())
