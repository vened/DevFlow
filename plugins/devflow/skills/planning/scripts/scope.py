"""Plan-v3 scope snapshots. Standard library only, independent of the working directory."""

from bisect import bisect_left
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Повторное поле в JSON.")
    return fields


def connect_cucumber(plan, entries, writing):
    """Only opt in on an explicit scope write. A saved requirement survives config removal."""
    connected = any(k.startswith("C") and "cucumber" in v
                    for entry in entries for k, v in entry["items"].items())
    if not connected and not (writing and plan.scenarios):
        return
    if plan.path.absolute().parts[-4:-2] != ("docs", "tasks"):
        plan.issue(1, "cucumber_config", "Подключённый план должен оставаться в docs/tasks/N-slug.")
        return
    config = plan.path.absolute().parents[2] / "behavior/cucumber.json"
    try:
        if config.parent.is_symlink() or config.parent.parent.is_symlink():
            raise ValueError("Каталог поведения не должен быть ссылкой.")
        try:
            info = config.lstat()
        except FileNotFoundError:
            if connected:
                raise ValueError("Восстановите файл подключения Cucumber.")
            return
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Для подключения Cucumber нужен обычный файл без ссылок.")
        data = json.loads(config.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)
        if (not isinstance(data, dict) or set(data) != {"inputs"} or not isinstance(data["inputs"], list)
                or not data["inputs"] or any(not isinstance(p, str) or not p.strip() or "\0" in p
                                             or Path(p).anchor or ".." in Path(p).parts for p in data["inputs"])):
            raise ValueError('Укажите входы Cucumber от корня проекта, например {"inputs":["steps"]}.')
    except (OSError, ValueError, RecursionError) as exc:
        plan.issue(1, "cucumber_config", f"Ошибка подключения Cucumber. {exc}", path=config)
        return
    plan.cucumber_inputs = sorted(set(data["inputs"]))
    for cid, link in plan.criteria.items():
        if link.get("scenarios"):
            link["cucumber"] = True
            plan.required_runs.add(cid)


def snapshot(plan):
    """Use parsed values only. Locations, progress, notes and Markdown examples are not scope."""
    items = {"goal": "\n".join(text for _, text in plan.sections.get("Цель и границы", (1, []))[1])}
    items.update(plan.requirement_text)
    for rid, decision in plan.behavior.items():
        items[rid] = {"text": plan.requirement_text[rid], "behavior": decision}
    for fid, phase in plan.phases.items():
        items[fid] = {"dependencies": sorted(phase.dependencies), **phase.conditions}
    for cid, link in plan.criteria.items():
        items[cid] = {"requirement": link["requirement"], "phase": link["phase"],
                      "text": plan.criterion_text[cid], "final": plan.final_text.get(cid)}
        if "scenarios" in link:
            items[cid]["scenarios"] = {sid: plan.scenarios[sid]["hash"] for sid in link["scenarios"]}
            if link.get("cucumber"):
                items[cid]["cucumber"] = plan.cucumber_inputs
    return items


def ids(items):
    return sorted(key for key in items if key.startswith(("R", "C")))


def changes(before, after):
    return [{"id": key, "kind": "removed" if key not in after else "added" if key not in before else "changed",
             "before": before.get(key), "after": after.get(key)}
            for key in sorted(before.keys() | after.keys()) if before.get(key) != after.get(key)]


def affected(before, after):
    """Scope of one check includes its own condition, its R and the conditions of its F."""
    changed = {item["id"] for item in changes(before, after)}
    return {cid for cid, item in after.items() if cid.startswith("C")
            and changed.intersection(("goal", cid, item["requirement"], item["phase"]))}


def decisions(args, before, after):
    removed = set(ids(before)) - set(ids(after))
    retired = {}
    for status, values in (("cancelled", args.cancel), ("superseded", args.supersede), ("deferred", args.defer)):
        for spec in values:
            key, sep, target = spec.partition("=")
            if key not in removed or key in retired:
                raise ValueError(f"{key} — требуется один исход для каждого удалённого R или C.")
            if status == "cancelled" and sep:
                raise ValueError(f"{key} — при снятии укажите только ID.")
            if status != "cancelled" and not target.strip():
                raise ValueError(f"{key} — укажите цель после знака =.")
            if status == "superseded" and (target in before or target not in after or target[0] != key[0]):
                raise ValueError(f"{key} — укажите новый ID того же типа из этой поправки.")
            if status == "deferred" and (not any(c.isalnum() for c in target)
                                         or target.strip() in before or target.strip() in after
                                         or re.fullmatch(r"(?i)(?:todo|tbd|<.*>)\.?", target.strip())):
                raise ValueError(f"{key} — укажите задачу, в которую переносите пункт.")
            retired[key] = {"status": status, "target": target.strip() or None}
    # A removed requirement also retires its children. The target of an inherited
    # decision names the replacement requirement, not a fictional replacement C.
    for cid in sorted(removed - retired.keys()):
        if cid.startswith("C"):
            parent = before[cid]["requirement"]
            if parent in retired:
                retired[cid] = {**retired[parent], "inherited_from": parent}
                continue
        raise ValueError(f"{cid} удалён без решения. Укажите --cancel, --supersede или --defer.")
    return retired


def check_items(items):
    if not isinstance(items, dict) or not isinstance(items.get("goal"), str) or not items["goal"]:
        raise ValueError("Отсутствует исходная цель.")
    for key, value in items.items():
        if key == "goal":
            continue
        if not re.fullmatch(r"[RFC][1-9][0-9]*", key):
            raise ValueError(f"Неизвестный ID {key}.")
        if key.startswith("R"):
            valid = (isinstance(value, str) and value or
                     isinstance(value, dict) and isinstance(value.get("text"), str) and value["text"]
                     and isinstance(value.get("behavior"), dict)
                     and value["behavior"].get("kind") in ("technical", "behavior"))
        elif key.startswith("C"):
            valid = (isinstance(value, dict) and isinstance(value.get("text"), str)
                     and value["requirement"].startswith("R") and value["requirement"] in items
                     and value["phase"].startswith("F") and value["phase"] in items
                     and (value["final"] is None or isinstance(value["final"], str)))
            if valid and "cucumber" in value:
                valid = (isinstance(value["cucumber"], list) and value["cucumber"]
                         and all(isinstance(p, str) and p for p in value["cucumber"])
                         and isinstance(value.get("scenarios"), dict) and value["scenarios"])
        else:
            valid = (isinstance(value, dict) and isinstance(value.get("dependencies"), list)
                     and all(isinstance(value.get(field), str) for field in ("ready", "check")))
        if not valid:
            raise ValueError(f"Повреждены данные {key}.")


class History:
    """Replay the approved revisions, retaining journal boundaries for each C."""

    def __init__(self, path, records):
        self.path = path
        self.records = records
        self.entries = []
        self.boundaries = []
        self.original = b""
        self.latest = {}
        self.retired = {}
        self.pairs = {}
        self.created = {}
        self.required_revision = {}
        self.unregistered = set()
        self.closed = {}
        self.stale = set()
        self.pending = []
        self.head = None

    def apply(self, entry):
        old = self.latest
        new = entry["items"]
        if (entry["revision"] != len(self.entries) + 1 or entry["previous"] != self.head
                or entry["hash"] != digest({k: v for k, v in entry.items() if k != "hash"})):
            raise ValueError("Нарушена последовательность или контрольная сумма версий.")
        if not entry["source"].strip() or not entry["reason"].strip():
            raise ValueError("Не заполнены источник или причина.")
        datetime.fromisoformat(entry["date"])
        check_items(new)
        boundary = entry["journal_lines"]
        previous = self.boundaries[-1] if self.boundaries else 0
        if (type(boundary) is not int or not previous <= boundary <= len(self.records)
                or digest(self.records[:boundary]) != entry["journal_hash"]):
            raise ValueError("Изменена или удалена зафиксированная часть what_done.md.")
        if old == new:
            raise ValueError("Состав задачи не изменился.")
        removed = set(ids(old)) - set(ids(new))
        if not isinstance(entry["retired"], dict) or removed != entry["retired"].keys():
            raise ValueError("Не совпадают снятые ID и решения.")
        for key in removed:
            decision = entry["retired"][key]
            status, target = decision["status"], decision["target"]
            if (status not in ("cancelled", "superseded", "deferred")
                    or (status == "cancelled" and target is not None)
                    or (status != "cancelled" and not (isinstance(target, str) and target.strip()))):
                raise ValueError(f"Недопустимое решение для {key}.")
            self.retired[key] = {**decision, "revision": entry["revision"]}
            self.closed[key] = boundary
        for key in ids(new):
            if key in self.retired:
                raise ValueError(f"{key} уже выведен из задачи. Используйте новый ID.")
            if key.startswith("C"):
                pair = (new[key]["requirement"], new[key]["phase"])
                if self.pairs.setdefault(key, pair) != pair:
                    raise ValueError(f"{key} нельзя переносить к другой паре R и F. Создайте новый C.")
                self.created.setdefault(key, boundary)
        for cid in affected(old, new):
            self.required_revision[cid] = entry["revision"]
        self.entries.append(entry)
        self.boundaries.append(boundary)
        self.head = entry["hash"]
        self.latest = new

    def read(self, plan):
        self.original = self.path.read_bytes()
        line = 1
        try:
            if not self.original:
                raise ValueError("История пуста.")
            for line, raw in enumerate(self.original.splitlines(), 1):
                self.apply(json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields))
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError) as exc:
            plan.issue(line, "scope_history", f"Ошибка истории объёма задачи — {exc}", path=self.path)
            return False
        return True

    def propose(self, plan, args, current):
        if args.init_scope:
            if plan.status != "ready" or any(p.checked for p in plan.phases.values()) or any(
                    item["checked"] for item in plan.links + plan.final_checks):
                raise ValueError("Исходный снимок требует ready до отметок и доказательств.")
        retired = decisions(args, self.latest, current)
        entry = {"revision": len(self.entries) + 1, "date": datetime.now(timezone.utc).isoformat(),
                 "source": args.source.strip(), "reason": args.reason.strip() if args.record_change else "Исходная постановка",
                 "items": current, "retired": retired, "previous": self.head,
                 "journal_lines": len(self.records), "journal_hash": digest(self.records)}
        entry["hash"] = digest(entry)
        self.apply(entry)

    def save(self, plan_path, plan_lines):
        # Stage a complete file next to the destination. A short write or failed
        # flush must not leave a partial baseline or damage the previous revision.
        temp = tempfile.NamedTemporaryFile(dir=self.path.parent, prefix=".scope-", delete=False)
        staged = Path(temp.name)
        try:
            with temp:
                temp.write(self.original)
                if self.original and not self.original.endswith(b"\n"):
                    temp.write(b"\n")
                temp.write(encode(self.entries[-1]) + b"\n")
                temp.flush()
                os.fsync(temp.fileno())
            with (self.path if self.original else plan_path).open("rb") as stream:
                if os.name == "posix":
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX)
                # Another writer may already have replaced the inode we locked.
                if self.original and (self.path.is_symlink() or self.path.read_bytes() != self.original):
                    raise OSError("История изменилась во время проверки. Прочитайте её заново.")
                journal = plan_path.with_name("what_done.md")
                if (plan_path.read_text(encoding="utf-8-sig").splitlines() != plan_lines or
                        journal.read_text(encoding="utf-8-sig").splitlines() != self.records):
                    raise OSError("План или журнал изменился во время проверки. Повторите сверку.")
                if self.original:
                    os.replace(staged, self.path)
                else:
                    os.link(staged, self.path)  # Exclusive, including a concurrent initialization.
        finally:
            staged.unlink(missing_ok=True)

    def historical(self, plan, journal, number, cid, rid, fid, revision, status):
        """Return True if this attempt should not enter the current coverage."""
        if cid not in self.pairs:
            return False
        # A revision seals all lines up to and including its boundary. Only
        # boundaries strictly before this line were in effect when it arrived.
        received_in = bisect_left(self.boundaries, number)
        if revision > received_in:
            plan.issue(number, "scope_evidence", f"{cid} — при записи результата версия v{revision} ещё не действовала.",
                       path=journal)
            return True
        if (number <= self.created[cid] or number > self.closed.get(cid, len(self.records))
                or (rid, fid) != self.pairs[cid]):
            plan.issue(number, "scope_evidence", f"{cid} — запись вне срока действия критерия или чужая пара.",
                       path=journal)
            return True
        if cid in self.closed:
            return True
        # After a negative report require a retry on at least the revision
        # in force on receipt, even when only a different C changed.
        minimum = self.required_revision[cid]
        if status != "pass":
            self.required_revision[cid] = max(minimum, received_in)
        if cid in self.unregistered or revision < minimum:
            # A late success cannot replace a newer result, including a failure.
            # A negative report still calls for a new check, even without a tag.
            link = plan.criteria.get(cid)
            if status == "pass" and link and link["evidence"]:
                return True
            self.stale.add(cid)
            if link:
                link["evidence"] = None
            return True
        self.stale.discard(cid)
        return False

    def report(self):
        initial = self.entries[0]["items"]
        history = []
        changed, added = set(), set()
        previous = {}
        for entry in self.entries:
            delta = changes(previous, entry["items"]) if previous else []
            changed.update(d["id"] for d in delta if d["kind"] == "changed")
            added.update(d["id"] for d in delta if d["kind"] == "added")
            history.append({**{k: entry[k] for k in ("revision", "date", "source", "reason")}, "changes": delta})
            previous = entry["items"]
        required = {cid: rev for cid, rev in self.required_revision.items() if cid in self.latest}
        return {"revision": len(history), "head": self.head, "initial": ids(initial), "active": ids(self.latest),
                "required_revision": required,
                "added": ids(added), "changed": ids(changed), "retired": self.retired, "pending": self.pending,
                "stale": sorted(self.stale), "history": history}


def prepare(plan, records, args):
    """Stage an explicit change in memory. Persist it only after evidence validation."""
    path = plan.path.with_name("scope.jsonl")
    if path.is_symlink() or (path.exists() and not path.is_file()):
        plan.issue(1, "scope_file", "Нужен обычный файл истории.", path=path)
        return None
    h = History(path, records)
    if path.exists():
        if args.init_scope:
            plan.issue(1, "scope_exists", "Исходный снимок уже существует.", path=path)
            return None
        if not h.read(plan):
            return None
    elif not args.init_scope:
        if plan.status != "draft" or args.require_scope or args.scope_head or args.record_change or args.complete:
            plan.issue(1, "scope_missing", "Нет истории. Для нового плана ready выполните --init-scope.", path=path)
        return None
    if args.scope_head is not None and args.scope_head != h.head:
        plan.issue(1, "scope_head", "Текущая версия не совпадает с заданной контрольной суммой.", path=path)
        return None
    # Older v3 snapshots contain bare requirement strings. Existing tasks can
    # adopt decisions explicitly, but cannot drop them in a later revision.
    classified = any(key.startswith("R") and isinstance(value, dict) for key, value in h.latest.items())
    # A legacy section with the same name can contain ordinary notes about R1.
    proposed = any(re.match(r"-\s+R[0-9]+\b", row)
                   and re.match(r"\s*(?:основной\s+S[0-9]|техническое\s*·)", row.partition("·")[2])
                   for _, row in plan.sections.get("Поведение", (None, []))[1])
    if args.init_scope or classified or proposed:
        plan.check_behavior()
    connect_cucumber(plan, h.entries, args.init_scope or args.record_change)
    current = snapshot(plan)
    if args.record_change or args.init_scope:
        if plan.issues:
            return h if h.entries else None
        try:
            h.propose(plan, args, current)
        except ValueError as exc:
            plan.issue(1, "scope_change", str(exc))
            return None
    else:
        h.pending = changes(h.latest, current)
        for change in h.pending:
            key = change["id"]
            line = (plan.requirements.get(key) or plan.criteria.get(key, {}).get("line")
                    or (plan.phases[key].line if key in plan.phases else None)
                    or plan.sections.get("Цель и границы", (1,))[0])
            verb = {"added": "добавлен", "changed": "изменён", "removed": "удалён"}[change["kind"]]
            plan.issue(line, "scope_drift", f"{key} {verb} без записи изменения. Сверьте с исходной постановкой.")
        h.unregistered = affected(h.latest, current)
    return h
