"""Verify one Cucumber.js Messages stream against the selected Gherkin rows."""

from collections import deque
import json
import re


_STATUS = ("passed", "missing", "skipped", "pending", "undefined", "ambiguous", "failed")
_AUXILIARY = {"gherkinDocument", "parameterType", "attachment", "externalAttachment", "suggestion"}


def _require(condition):
    if not condition:
        raise ValueError


def _object(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _invalid_constant(value):
    raise ValueError


def _events(stream):
    stream.seek(0)
    for line in stream:
        envelope = json.loads(line.decode("utf-8"), object_pairs_hook=_object, parse_constant=_invalid_constant)
        _require(isinstance(envelope, dict) and len(envelope) == 1)
        kind, data = envelope.popitem()
        _require(isinstance(data, dict))
        yield kind, data


def _status(result):
    status = result["status"].lower()
    _require(status in _STATUS and status != "missing" and status.upper() == result["status"])
    _require(status != "passed" or "exception" not in result)
    return status


class _Case:
    """Steps are sequential within a case. Different cases may run concurrently."""

    def __init__(self, row, pickle_steps, tests, new_id, definitions, hooks):
        self.row = row
        self.status = "passed"
        self.pending = deque()
        self.started = None
        matched, used_hooks = [], set()
        for test in tests:
            if "hookId" in test:
                hook = test["hookId"]
                _require("pickleStepId" not in test and hook in hooks and hook not in used_hooks)
                used_hooks.add(hook)
                bound = True
            else:
                matched.append(test["pickleStepId"])
                ids = test["stepDefinitionIds"]
                _require(isinstance(ids, list) and definitions.issuperset(ids))
                bound = len(ids) == 1
            self.pending.append((new_id(test), bound))
        _require(matched == pickle_steps)
        _require(all(tagged or hook in used_hooks for hook, tagged in hooks.items()))

    def start(self, event):
        _require(self.started is None and self.pending and event["testStepId"] == self.pending[0][0])
        self.started = event["testStepId"]

    def finish(self, event):
        _require(self.started is not None and self.started == event["testStepId"])
        _, bound = self.pending.popleft()
        status = _status(event["testStepResult"])
        _require(status != "passed" or bound)
        self.status = max(self.status, status, key=_STATUS.index)
        self.started = None


def _read(events, expected):
    ids = set()

    def new_id(item):
        key = item["id"]
        _require(isinstance(key, str) and key.strip() and key not in ids)
        ids.add(key)
        return key

    sources = {spec["uri"]: spec["source"] for spec in expected.values()}
    positions = {(spec["uri"], line): sid for sid, spec in expected.items() for line in spec["lines"]}
    seen_sources, seen_rows, definitions = set(), set(), set()
    pickles, case_hooks = {}, {}
    run_hooks, started_hooks, active_hooks = set(), set(), set()
    cases, active, results = {}, {}, {}
    run = success = None
    valid = True
    kind, meta = next(events)
    _require(kind == "meta" and meta["implementation"]["name"] == "cucumber-js")
    for kind, data in events:
        _require(success is None)
        if kind in _AUXILIARY:
            continue
        if kind == "source":
            uri = data["uri"]
            _require(run is None and uri not in seen_sources)
            seen_sources.add(uri)
            if uri in sources:
                source = data["data"].removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
                _require(source == sources[uri])
        elif kind == "pickle":
            uri, line = data["uri"], data["location"]["line"]
            _require(run is None and uri in seen_sources and type(line) is int and line > 0)
            _require((uri, line) not in seen_rows)
            seen_rows.add((uri, line))
            tags = [t["name"][1:] for t in data["tags"] if re.fullmatch(r"@S\d+", t["name"])]
            steps = [new_id(step) for step in data["steps"]]
            _require(steps and len(tags) <= 1)
            sid = tags[0] if tags else None
            if sid in expected:
                _require(positions.get((uri, line)) == sid and len(steps) == expected[sid]["steps"])
            pickles[new_id(data)] = (sid, line), steps
        elif kind == "stepDefinition":
            _require(run is None)
            definitions.add(new_id(data))
        elif kind == "undefinedParameterType":
            valid = False
        elif kind == "hook":
            _require(run is None)
            if data["type"] in ("BEFORE_TEST_RUN", "AFTER_TEST_RUN"):
                run_hooks.add(new_id(data))
            else:
                _require(data["type"] in ("BEFORE_TEST_CASE", "AFTER_TEST_CASE"))
                case_hooks[new_id(data)] = bool(data.get("tagExpression"))
        elif kind == "testRunStarted":
            _require(run is None)
            run = new_id(data)
        elif kind == "testRunHookStarted":
            key = data["hookId"], data.get("workerId")
            _require(run and data["testRunStartedId"] == run and key[0] in run_hooks and key not in started_hooks)
            started_hooks.add(key)
            active_hooks.add(new_id(data))
        elif kind == "testRunHookFinished":
            active_hooks.remove(data["testRunHookStartedId"])
            valid &= _status(data["result"]) == "passed"
        elif kind == "testCase":
            _require(run and data["testRunStartedId"] == run)
            row, steps = pickles.pop(data["pickleId"])
            cases[new_id(data)] = _Case(row, steps, data["testSteps"], new_id, definitions, case_hooks)
        elif kind == "testCaseStarted":
            _require(type(data["attempt"]) is int and data["attempt"] == 0)
            active[new_id(data)] = cases.pop(data["testCaseId"])
        elif kind == "testStepStarted":
            active[data["testCaseStartedId"]].start(data)
        elif kind == "testStepFinished":
            active[data["testCaseStartedId"]].finish(data)
        elif kind == "testCaseFinished":
            case = active.pop(data["testCaseStartedId"])
            _require(not case.pending and data["willBeRetried"] is False)
            results[case.row] = case.status
        elif kind == "testRunFinished":
            _require(run and data["testRunStartedId"] == run and type(data["success"]) is bool)
            success = data["success"] and valid and "exception" not in data
        else:
            raise ValueError
    # A tag filter can leave pickles without cases. Every scheduled case must finish.
    _require(success is not None and not cases and not active and not active_hooks)
    _require(run_hooks == {hook for hook, _ in started_hooks})
    output = {}
    for sid, spec in expected.items():
        rows = (results.get((sid, line), "missing") for line in spec["lines"])
        output[sid] = max(rows, key=_STATUS.index)
    # A failed run must block acceptance without mislabelling unrelated steps.
    return output, success


def report(stream, expected):
    """Return per-scenario statuses and global success. Never copy raw output into evidence."""
    try:
        return _read(_events(stream), expected)
    except (ValueError, KeyError, TypeError, AttributeError, StopIteration, RecursionError):
        raise ValueError("Некорректный отчёт Cucumber Messages.") from None
