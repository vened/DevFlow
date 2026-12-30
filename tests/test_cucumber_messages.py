"""Cucumber.js message contract, without requiring Node in the Python suite."""

import io
import json
import runpy
import unittest

from test_plan import SCRIPT


report = runpy.run_path(str(SCRIPT.with_name("cucumber.py")))["report"]


def ndjson(events):
    return b"".join(json.dumps(event, ensure_ascii=False).encode("utf-8") + b"\n" for event in events)


def messages(expected, statuses=None):
    """Keep the execution links from Cucumber.js 13, omit timings and display fields."""
    events = [{"meta": {"implementation": {"name": "cucumber-js"}, "protocolVersion": "34.2.1"}}]
    sources = {spec["uri"]: spec["source"] for spec in expected.values()}
    events.extend({"source": {"uri": uri, "data": text}} for uri, text in sources.items())
    cases, runs = [], []
    success = True
    for sid, spec in expected.items():
        results = (statuses or {}).get(sid, "PASSED")
        if isinstance(results, str):
            results = [results] * len(spec["lines"])
        for line, result in zip(spec["lines"], results):
            key = f"{sid}-{line}"
            steps = [{"id": f"p-{key}-{i}"} for i in range(spec["steps"])]
            events.append({"pickle": {"id": key, "uri": spec["uri"], "location": {"line": line},
                                      "tags": [{"name": "@" + sid}], "steps": steps}})
            if result.upper() == "MISSING":
                continue  # Filtered out after compilation.
            tests = []
            cases.append({"testCase": {"testRunStartedId": "run", "id": "c-" + key,
                                       "pickleId": key, "testSteps": tests}})
            runs.append({"testCaseStarted": {"id": "a-" + key, "testCaseId": "c-" + key, "attempt": 0}})
            for step in steps:
                status = result.upper() if step is steps[-1] else "PASSED"
                success &= status in ("PASSED", "SKIPPED")
                definitions = {"UNDEFINED": [], "AMBIGUOUS": ["d", "e"]}.get(status, ["d"])
                test = {"id": "t-" + step["id"], "pickleStepId": step["id"], "stepDefinitionIds": definitions}
                tests.append(test)
                ref = {"testStepId": test["id"], "testCaseStartedId": "a-" + key}
                runs.extend([{"testStepStarted": ref},
                             {"testStepFinished": {**ref, "testStepResult": {"status": status}}}])
            runs.append({"testCaseFinished": {"testCaseStartedId": "a-" + key, "willBeRetried": False}})
    events.extend([{"stepDefinition": {"id": "d"}}, {"stepDefinition": {"id": "e"}},
                   {"testRunStarted": {"id": "run"}}])
    return events + cases + runs + [{"testRunFinished": {"testRunStartedId": "run", "success": success}}]


SOURCE = """Feature: Approval
  Background:
    Given init
  @S1
  Scenario: Test
    Then yes
  @S2
  Scenario Outline: Test <answer>
    Then <answer>
    Examples:
      | answer |
      | yes    |
      | no     |
"""
SPEC = {"uri": "docs/behavior/x.feature", "source": SOURCE, "steps": 2}
ONE = {"S1": {**SPEC, "lines": [5]}}
BOTH = {**ONE, "S2": {**SPEC, "lines": [12, 13]}}


def first(events, kind):
    return next(event[kind] for event in events if kind in event)


def read(events, expected=ONE, *, with_run=False):
    stream = io.BytesIO()
    stream.write(ndjson(events))
    result = report(stream, expected)
    return result if with_run else result[0]


class CucumberMessages(unittest.TestCase):
    def test_selected_rows_and_filtered_pickles(self):
        events = messages(BOTH)
        first(events, "source")["data"] = "\ufeff" + SOURCE.replace("\n", "\r\n")
        first(events, "pickle")["tags"].insert(0, {"name": "@smoke"})
        self.assertEqual(read(events), {"S1": "passed"})
        self.assertEqual(read(events, BOTH), {"S1": "passed", "S2": "passed"})
        self.assertEqual(read(messages(BOTH, {"S1": "missing"})), {"S1": "missing"})
        for row in (0, 1):
            for status in ("missing", "skipped", "undefined", "pending", "ambiguous", "failed"):
                with self.subTest(row=row, status=status):
                    rows = ["passed", "passed"]
                    rows[row] = status
                    result = read(messages(BOTH, {"S2": rows}), BOTH)
                    self.assertEqual(result["S2"], status)

    def test_failed_background_is_not_hidden_by_skipped_steps_or_global_failure(self):
        events = messages(BOTH, {"S1": "skipped", "S2": ["failed", "undefined"]})
        first(events, "testStepFinished")["testStepResult"] = {"status": "FAILED", "message": "secret"}
        self.assertEqual(read(events, BOTH), {"S1": "failed", "S2": "failed"})
        self.assertEqual(read(messages(BOTH, {"S2": "undefined"}), BOTH, with_run=True),
                         ({"S1": "passed", "S2": "undefined"}, False))
        events = messages(ONE)
        first(events, "testRunFinished")["success"] = False
        self.assertEqual(read(events, with_run=True), ({"S1": "passed"}, False))

    def test_interleaved_cases_keep_their_own_results_and_step_ids(self):
        events = messages(BOTH, {"S1": "skipped"})
        starts = [i for i, event in enumerate(events) if "testCaseStarted" in event]
        a, b, c = starts
        events[a:c] = [event for pair in zip(events[a:b], events[b:c]) for event in pair]
        self.assertEqual(read(events, BOTH), {"S1": "skipped", "S2": "passed"})
        first(events, "testStepFinished")["testCaseStartedId"] = events[a + 1]["testCaseStarted"]["id"]
        with self.assertRaises(ValueError):
            read(events, BOTH)

    def test_undefined_parameter_keeps_the_affected_step_status(self):
        events = messages(BOTH, {"S1": "undefined"})
        events.insert(1, {"undefinedParameterType": {"name": "unknown"}})
        self.assertEqual(read(events, BOTH, with_run=True), ({"S1": "undefined", "S2": "passed"}, False))

    def test_missing_repeated_or_mixed_events_cannot_pass(self):
        events = messages(ONE)
        for i, event in enumerate(events):
            if "stepDefinition" in event:  # An unused definition need not be present.
                continue
            with self.subTest(kind=next(iter(event))):
                with self.assertRaises(ValueError):
                    read(events[:i] + events[i + 1:])
                with self.assertRaises(ValueError):
                    read(events[:i] + [event] + events[i:])
        with self.assertRaises(ValueError):
            read(events + events)

    def test_mismatched_execution_links_and_retries(self):
        for kind, field, value in (
            ("source", "data", SOURCE.replace("yes", "no")), ("pickle", "uri", "x.feature"),
            ("pickle", "location", {"line": 8}), ("pickle", "steps", []),
            ("pickle", "tags", [{"name": "@S1"}, {"name": "@S2"}]),
            ("testCase", "testRunStartedId", "other"), ("testCase", "pickleId", "other"),
            ("testCaseStarted", "testCaseId", "other"), ("testCaseStarted", "attempt", 1),
            ("testStepStarted", "testStepId", "other"), ("testStepFinished", "testCaseStartedId", "other"),
            ("testStepFinished", "testStepId", "other"), ("testStepFinished", "testStepResult", {"status": "OK"}),
            ("testCaseFinished", "willBeRetried", True), ("testRunFinished", "testRunStartedId", "other"),
        ):
            with self.subTest(kind=kind, field=field):
                events = messages(ONE)
                first(events, kind)[field] = value
                with self.assertRaises(ValueError):
                    read(events)

    def test_pass_requires_exact_steps_and_one_definition_per_step(self):
        for ids in ([], ["d", "e"], ["unknown"]):
            events = messages(ONE)
            first(events, "testCase")["testSteps"][0]["stepDefinitionIds"] = ids
            with self.assertRaises(ValueError):
                read(events)
        events = messages(ONE)
        tests = first(events, "testCase")["testSteps"]
        tests[0]["pickleStepId"] = tests[1]["pickleStepId"]
        with self.assertRaises(ValueError):
            read(events)
        with self.assertRaises(ValueError):
            read(messages({"S1": {**ONE["S1"], "steps": 1}}))

    def test_failed_case_hook_and_failed_run_hook(self):
        events = messages(ONE)
        events.insert(1, {"hook": {"id": "after", "type": "AFTER_TEST_CASE"}})
        with self.assertRaises(ValueError):
            read(events)
        first(events, "testCase")["testSteps"].append({"hookId": "after", "id": "h"})
        ref = {"testStepId": "h", "testCaseStartedId": first(events, "testCaseStarted")["id"]}
        events[-2:-2] = [{"testStepStarted": ref},
                         {"testStepFinished": {**ref, "testStepResult": {"status": "FAILED"}}}]
        self.assertEqual(read(events), {"S1": "failed"})
        events = messages(ONE)
        events.insert(1, {"hook": {"id": "after", "type": "AFTER_TEST_RUN"}})
        events.insert(-1, {"testRunHookStarted": {"id": "a", "hookId": "after", "testRunStartedId": "run"}})
        with self.assertRaises(ValueError):
            read(events)
        events.insert(-1, {"testRunHookFinished": {"testRunHookStartedId": "a", "result": {"status": "FAILED"}}})
        self.assertEqual(read(events, with_run=True), ({"S1": "passed"}, False))

    def test_invalid_or_noisy_stream_never_echoes_contents(self):
        for noise in (b"", b"secret", b"\xff", b"[]", b'{"a":{},"b":{}}', b'{"attachment":{"a":1,"a":2}}',
                      b'{"attachment":{"a":NaN}}',
                      b'{"parseError":{"message":"secret"}}', b'{"testCaseStarted":{"testCaseId":"secret"}}'):
            with self.subTest(noise=noise):
                events = messages(ONE)
                data = ndjson(events[:-1]) + noise + b"\n" + ndjson(events[-1:]) if noise else b""
                with self.assertRaises(ValueError) as error:
                    report(io.BytesIO(data), ONE)
                self.assertNotIn("secret", str(error.exception))
