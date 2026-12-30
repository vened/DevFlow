"""Read Gherkin specifications and fingerprint the context of each scenario."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import sys


def _features(directory):
    from gherkin.errors import ParserError
    from gherkin.parser import Parser
    from gherkin.token_scanner import TokenScanner

    class TextScanner(TokenScanner):
        def __init__(self, source):
            # TokenScanner(str) treats input matching an existing path as a filename.
            self.io = io.StringIO(source)
            self.line_number = 0

    for path in sorted(directory.iterdir()):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"{path} — ссылки в каталоге поведения запрещены.")
        if stat.S_ISDIR(info.st_mode):
            yield from _features(path)
        elif path.suffix == ".feature":
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"{path} — нужен обычный файл.")
            flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            with open(path, encoding="utf-8-sig", opener=lambda name, mode: os.open(name, mode | flags)) as f:
                if not os.path.samestat(info, os.fstat(f.fileno())):
                    raise ValueError(f"{path} — файл заменён при чтении.")
                try:
                    source = f.read()
                    feature = Parser().parse(TextScanner(source)).get("feature")
                except (ParserError, UnicodeError) as exc:
                    raise ValueError(f"{path} — ошибка чтения Gherkin в UTF-8. {exc}") from exc
            yield path, feature, source


def _canonical(value):
    if isinstance(value, dict):
        return {key: _canonical(v) for key, v in value.items() if key not in ("id", "location")}
    if isinstance(value, list):
        return [_canonical(v) for v in value]
    return value


def _scenario_id(node, path, *, scenario=False):
    ids = []
    for tag in node["tags"]:
        name = tag["name"]
        if re.fullmatch(r"@S\d+", name):
            where = f"{path}:{tag['location']['line']}"
            if not scenario:
                raise ValueError(f"{where} — {name} допустим только у сценария.")
            if not re.fullmatch(r"@S[1-9][0-9]*", name):
                raise ValueError(f"{where} — неверный ID {name}, нужен @S1, @S2 и т. д.")
            ids.append(name[1:])
    if scenario:
        if len(ids) != 1:
            raise ValueError(f"{path}:{node['location']['line']} — нужен ровно один тег вида @S1.")
        return ids[0]


def _check_steps(node, path):
    if not node["steps"] or any(not step["text"].strip() for step in node["steps"]):
        raise ValueError(f"{path}:{node['location']['line']} — нужны непустые шаги.")


def _check_examples(scenario, path, language):
    from gherkin.dialect import DIALECTS

    if scenario["keyword"] in DIALECTS[language]["scenarioOutline"] and not scenario["examples"]:
        raise ValueError(f"{path}:{scenario['location']['line']} — шаблону нужны примеры.")
    texts = [scenario["name"]]
    for step in scenario["steps"]:
        texts.append(step["text"])
        if "docString" in step:
            texts.append(step["docString"]["content"])
        if "dataTable" in step:
            texts.extend(cell["value"] for row in step["dataTable"]["rows"] for cell in row["cells"])
    params = set(re.findall(r"<([^<>\n]+)>", "\n".join(texts)))
    for examples in scenario["examples"]:
        _scenario_id(examples, path)
        where = f"{path}:{examples['location']['line']}"
        if not examples["tableBody"]:
            raise ValueError(f"{where} — нужна хотя бы одна строка данных.")
        headers = [cell["value"] for cell in examples["tableHeader"]["cells"]]
        if not headers or not all(headers) or len(headers) != len(set(headers)):
            raise ValueError(f"{where} — нужны непустые уникальные имена столбцов.")
        missing = params.difference(headers)
        if missing:
            raise ValueError(f"{where} — в таблице нет столбцов для {', '.join(sorted(missing))}.")


def _scenarios(node, path, language, parents=()):
    _scenario_id(node, path)
    header = {k: v for k, v in node.items() if k != "children"}
    for child in node["children"]:
        if "background" in child:
            _check_steps(child["background"], path)
            header["background"] = child["background"]
        elif "rule" in child:
            yield from _scenarios(child["rule"], path, language, (*parents, header))
        else:
            scenario = child["scenario"]
            sid = _scenario_id(scenario, path, scenario=True)
            line = scenario["location"]["line"]
            if not scenario["name"].strip():
                raise ValueError(f"{path}:{line} — нужно название сценария.")
            _check_steps(scenario, path)
            _check_examples(scenario, path, language)
            content = _canonical([*parents, header, scenario])
            data = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            rows = [row["location"]["line"] for group in scenario["examples"] for row in group["tableBody"]]
            background = sum(len(part.get("background", {}).get("steps", [])) for part in (*parents, header))
            yield sid, {"file": path.as_posix(), "line": line, "name": scenario["name"],
                        "lines": rows or [line], "steps": background + len(scenario["steps"]),
                        "outcome": any(step.get("keywordType") == "Outcome" for step in scenario["steps"]),
                        "hash": hashlib.sha256(data.encode("utf-8")).hexdigest()}


def catalog(root: Path, *, sources=None) -> dict:
    if root.parent.is_symlink() or root.is_symlink():
        raise ValueError(f"{root} — нужен каталог без ссылок.")
    result = {}
    for path, feature, source in _features(root):
        if sources is not None:
            sources[path.relative_to(root).as_posix()] = source
        if not feature or not feature["name"].strip():
            raise ValueError(f"{path} — нужна функциональность с названием.")
        if feature["language"] not in ("ru", "en"):
            raise ValueError(f"{path} — поддерживаются языки ru и en.")
        count = len(result)
        for sid, item in _scenarios(feature, path.relative_to(root), feature["language"]):
            if sid in result:
                other = result[sid]
                raise ValueError(f"{path}:{item['line']} — @{sid} уже есть в {other['file']}:{other['line']}.")
            result[sid] = item
        if len(result) == count:
            raise ValueError(f"{path} — нет сценариев.")
    if not result:
        raise ValueError(f"{root} — нет файлов .feature.")
    return result


def main():
    parser = argparse.ArgumentParser(description="Проверить синтаксис Gherkin и ID сценариев без запуска шагов.")
    parser.add_argument("root", type=Path, help="каталог .feature, например docs/behavior")
    parser.add_argument("--json", action="store_true", help="показать каталог и контрольные суммы")
    args = parser.parse_args()
    scenarios = {}
    try:
        scenarios = catalog(args.root)
        code, message = 0, f"{args.root} — проверено сценариев {len(scenarios)}. Шаги не запускались."
    except ValueError as exc:
        code, message = 1, str(exc)
    except OSError as exc:
        code, message = 2, str(exc)
    except ImportError:
        code, message = 2, "Установите парсер командой python3 -m pip install gherkin-official==33.1.0"
    if args.json:
        print(json.dumps({"result": ("valid", "invalid", "error")[code], "scenarios": scenarios,
                          "message": message}, ensure_ascii=False))
    else:
        print(message, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
