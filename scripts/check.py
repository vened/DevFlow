#!/usr/bin/env python3
"""Офлайн-проверка DevFlow в репозитории или распакованном архиве."""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

from probe_plan import EXAMPLE, SCRIPTS, SKILLS

try:
    import yaml
except ImportError:
    sys.exit("Для проверки нужен Python 3.9+ с PyYAML.")

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
SECRET = re.compile(
    r"^\.(?:env(?:\..*)?|netrc|npmrc|pypirc|ssh|aws|git)$|^id_(?:rsa|dsa|ecdsa|ed25519)$"
    r"|(?:^|[-_.])(?:credentials?|secrets?|tokens?|passwords?)(?:$|[-_.])|\.(?:key|pem|p8|p12|pfx|kdbx)$",
    re.I,
)
LINK = re.compile(r'(?:\]\(\s*|^\s*\[[^]]+\]:\s*)(<[^>]+>|[^\s)]+)')


def require(ok, path, message):
    if not ok:
        raise ValueError(f"{path} — {message}")


def read(path):
    require(path.is_file() and not path.is_symlink(), path, "нужен обычный файл")
    return path.read_text(encoding="utf-8-sig")


def metadata(path, source=None):
    if source is None:
        source = read(path)
    try:
        data = json.loads(source) if path.suffix == ".json" else yaml.safe_load(source)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}:{exc.lineno} — {exc.msg}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"{path} — некорректный YAML") from exc
    require(isinstance(data, dict), path, "ожидается объект с полями")
    return data


def fields(data, path, *names):
    for name in names:
        value = data.get(name) if isinstance(data, dict) else None
        require(isinstance(value, str) and value.strip(), path, f"нужна непустая строка {name}")


def check_target(plugin, base, link, where):
    target = (base / link).resolve()
    require(not Path(link).is_absolute() and target.is_relative_to(plugin) and target.is_file(),
            where, f"ссылка не ведёт на файл плагина — {link}")


def check_manifest(plugin):
    path = plugin / "plugin.json"
    data = metadata(path)
    require(data.get("$schema") == SCHEMA, path, "неверный $schema")
    require(data.get("name") == "devflow", path, "ожидается name devflow")
    fields(data, path, "version", "description")
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", data["version"]), path, "ожидается версия X.Y.Z")
    interface = data
    for name in ("extensions", "com.openai", "interface"):
        interface = interface.get(name)
        require(isinstance(interface, dict), path, f"отсутствует объект {name}")
    fields(interface, path, "displayName", "shortDescription")
    for key in ("logo", "composerIcon"):
        if key in interface:
            fields(interface, path, key)
            check_target(plugin, plugin, interface[key], f"{path} ({key})")

    legacy = plugin / ".codex-plugin/plugin.json"
    if legacy.exists():
        other = metadata(legacy)
        for key in ("name", "version", "description"):
            require(other.get(key) == data[key], legacy, f"{key} отличается от plugin.json")
        require(other.get("interface") == interface, legacy, "interface отличается от plugin.json")
    return data["version"], interface.get("category")


def check_marketplace(category):
    path = ROOT / ".agents/plugins/marketplace.json"
    catalog = metadata(path)
    require(catalog.get("name") == "devflow-local", path, "ожидается name devflow-local")
    entries = catalog.get("plugins")
    require(isinstance(entries, list) and len(entries) == 1, path, "ожидается один плагин")
    entry = entries[0]
    require(isinstance(entry, dict) and entry.get("name") == "devflow", path, "нет плагина devflow")
    source = {"source": "local", "path": "./plugins/devflow"}
    require(entry.get("source") == source, path, "ожидается локальный источник ./plugins/devflow")
    require(entry.get("category") == category, path, "category отличается от plugin.json")


def check_links(path, plugin):
    for line_no, line in enumerate(read(path).splitlines(), 1):
        for link in LINK.findall(line):
            url = urlsplit(link.strip("<>"))
            if url.scheme in ("http", "https", "mailto") or not url.path:
                continue
            check_target(plugin, path.parent, unquote(url.path), f"{path}:{line_no}")


def check_skill(folder, plugin):
    path = folder / "SKILL.md"
    match = re.fullmatch(r"---\n(.*?)\n---\n(.*)", read(path), re.S)
    require(match and match[2].strip(), path, "нужны YAML-заголовок и текст инструкции")
    data = metadata(path, match[1])
    require(data.get("name") == folder.name, path, f"ожидается name {folder.name}")
    fields(data, path, "description")

    agent = folder / "agents/openai.yaml"
    interface = metadata(agent).get("interface")
    fields(interface, agent, "display_name", "short_description", "default_prompt")
    expected = f"$devflow:{folder.name}"
    require(re.search(re.escape(expected) + r"(?![\w-])", interface["default_prompt"]),
            agent, f"default_prompt должен содержать {expected}")
    check_links(path, plugin)
    for reference in sorted((folder / "references").rglob("*.md")):
        check_links(reference, plugin)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plugin", type=Path, help="каталог плагина без проверки маркетплейса")
    args = parser.parse_args()
    plugin = args.plugin or ROOT / "plugins/devflow"
    try:
        require(not plugin.is_symlink() and plugin.is_dir(), plugin, "нужен каталог без симлинка")
        plugin = plugin.resolve()
        for path in sorted(plugin.rglob("*")):
            require(not path.is_symlink(), path, "симлинки запрещены")
            require(not SECRET.search(path.name), path, "возможны секреты в поставке")
            rel = path.relative_to(plugin)
            if path.is_file() and ("scripts" in rel.parts or rel.suffix == ".py"):
                require(rel in SCRIPTS, path, "лишний скрипт в поставке")
        version, category = check_manifest(plugin)
        if args.plugin is None:
            check_marketplace(category)
        skills = plugin / "skills"
        found = {p.name for p in skills.iterdir() if p.is_dir()}
        require(found == SKILLS, skills, f"расхождение в списке навыков — {', '.join(sorted(found ^ SKILLS))}")
        for name in sorted(SKILLS):
            check_skill(skills / name, plugin)
        for resource in (*SCRIPTS, EXAMPLE):
            require(read(plugin / resource).strip(), plugin / resource, "пустой файл")
    except (OSError, ValueError) as exc:
        sys.exit(f"Ошибка проверки DevFlow — {exc}")
    print(f"DevFlow {version} — проверено навыков {len(SKILLS)}")


if __name__ == "__main__":
    main()
