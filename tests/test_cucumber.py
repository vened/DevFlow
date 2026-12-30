"""Public v3 acceptance contract. Actual Cucumber.js runs in tests/cucumber/steps.cjs."""
import json
import runpy
import subprocess
import sys
import unittest

import test_behavior
from test_catalog import FEATURE, RU
from test_cucumber_messages import messages, ndjson
from test_required_behavior import PLAN
from test_scope import INIT, LOG, RECORD, SCRIPT, V3, finish

RUN = SCRIPT.with_name("run-check.py")
RUNS = runpy.run_path(str(SCRIPT.with_name("runs.py")))
EN = "docs/behavior/en.feature"
EXPECTED = {
    "S1": dict(uri=EN, source=FEATURE, lines=[6], steps=2),
    "S2": dict(uri=EN, source=FEATURE, lines=[19], steps=4),
    "S3": dict(uri="docs/behavior/ru.feature", source=RU, lines=[8], steps=1),
}
EMIT = [sys.executable, "-B", "-I", "-S", "-c",
        "from pathlib import Path; import sys; Path('calls').open('a').write('+'); "
        "sys.stdout.buffer.write(Path('report').read_bytes())"]


class CucumberRun(unittest.TestCase):
    invoke = test_behavior.BehaviorPlan.invoke

    def setUp(self):
        test_behavior.BehaviorPlan.setUp(self)
        self.config = self.directory / "cucumber.json"
        self.steps = self.root / "steps.js"
        self.steps.write_text("test()", encoding="utf-8")
        self.config.write_text('{"inputs":["steps.js"]}', encoding="utf-8")
        self.calls = self.root / "calls"
        self.output = self.root / "report"
        self.output.write_bytes(ndjson(messages(EXPECTED)))

    def launch(self, *criteria, code=0, flags=("--tests", "cucumber"), command=EMIT):
        args = [arg for cid in criteria for arg in ("--criterion", cid)]
        before = self.journal.read_bytes()
        result = subprocess.run([sys.executable, "-I", "-B", RUN, self.path, "--json",
                                 *args, *flags, "--", *command], cwd=self.root.parent,
                                capture_output=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        if code == 2:
            self.assertEqual(self.journal.read_bytes(), before)
        return json.loads(result.stdout)

    def test_batch_is_one_process_with_anchored_per_criterion_results(self):
        self.invoke(PLAN, *INIT)
        data = self.launch("C2", "C1", "C3")
        self.assertEqual([r["criterion"] for r in data["runs"]], ["C2", "C1", "C3"])
        self.assertEqual(len({r["run_id"] for r in data["runs"]}), 3)
        self.assertEqual(len({r["stdout"]["sha256"] for r in data["runs"]}), 1)
        self.assertNotIn("Search for", self.journal.read_text(encoding="utf-8"))
        self.output.unlink()
        brief = self.invoke(finish(PLAN), "--complete", "--brief")
        self.assertTrue(brief["complete"])
        for n in (1, 2, 3):
            run = brief["runs"][f"C{n}"]
            self.assertEqual(run["tests"]["scenarios"], {f"S{n}": "passed"})
            self.assertEqual(set(run["inputs"]), {EN, "docs/behavior/ru.feature", "steps.js",
                                                  "docs/behavior/cucumber.json"})
        self.assertEqual(self.calls.read_text(), "+")
        self.steps.write_text("changed()")
        stale = self.invoke(finish(PLAN), "--complete", "--brief", code=1)
        self.assertEqual(stale["scope"]["stale"], ["C1", "C2", "C3"])

    def test_all_links_required_even_if_one_passes(self):
        plan = PLAN.replace("[S1]", "[run] [S1,S2]")
        self.invoke(plan, *INIT)
        self.launch("C1", "C2", "C3")
        self.invoke(finish(plan), "--complete")
        for status in ("missing", "skipped", "undefined", "failed", "pending", "ambiguous"):
            self.output.write_bytes(ndjson(messages(EXPECTED, {"S2": status})))
            run = self.launch("C1", code=1)
            self.assertEqual(run["exit_code"], 0)
            self.assertEqual(run["tests"]["scenarios"]["S2"], status)
            self.assertEqual(run["error"], "test_report")
            self.assertFalse(self.invoke(finish(plan), "--complete", code=1)["complete"])
        self.output.write_bytes(ndjson(messages(EXPECTED)))
        self.launch("C1")
        self.invoke(finish(plan), "--complete")

    def test_failed_batch_preserves_individual_results_even_with_zero_exit(self):
        self.invoke(PLAN, *INIT)
        self.output.write_bytes(ndjson(messages(EXPECTED, {"S2": "failed"})))
        first, second = self.launch("C1", "C2", code=1)["runs"]
        self.assertEqual(first["tests"]["scenarios"], {"S1": "passed"})
        self.assertEqual(second["tests"]["scenarios"], {"S2": "failed"})
        for item in (first, second):
            self.assertFalse(item["tests"]["run_passed"])
            self.assertEqual(item["result"], "blocked")
        self.invoke(PLAN.replace("[ ] C1", "[x] C1"), code=1)

    def test_invalid_output_and_nonzero_process_do_not_pass(self):
        self.invoke(PLAN, *INIT)
        self.launch("C1", "C2", "C3")
        data = self.launch("C1", code=1, command=[*EMIT[:-1], EMIT[-1] + "; sys.exit(7)"])
        self.assertEqual(data["result"], "fail")
        self.invoke(finish(PLAN), "--complete", code=1)
        self.output.write_bytes(b"not a report\n")
        self.assertEqual(self.launch("C1", code=1)["tests"]["scenarios"], {"S1": "invalid"})
        self.invoke(finish(PLAN), "--complete", code=1)
        data = self.launch("C1", code=1, command=[str(self.root / "no-such-exe")])
        self.assertEqual(data["error"], "spawn")
        self.invoke(finish(PLAN), "--complete", code=1)

    def test_manual_and_wrong_commands_cannot_bypass_connection(self):
        self.invoke(PLAN, *INIT)
        self.journal.write_text(LOG, encoding="utf-8")
        result = self.invoke(finish(PLAN), "--complete", code=1)
        self.assertEqual(result["coverage"]["confirmed"], 0)
        self.assertTrue(all(i["code"] == "run_required" for i in result["issues"]))
        for extra in ((), ("--tests", "unittest")):
            self.launch("C1", code=2, flags=("--input", "steps.js", *extra))
        self.launch("C1", "C1", code=2)
        self.launch("C1", "C99", code=2)
        self.assertFalse(self.calls.exists())

    def test_disconnected_scope_opts_in_explicitly_and_cannot_drop_inputs(self):
        body = self.config.read_bytes()
        self.config.unlink()
        self.invoke(PLAN, *INIT)
        self.journal.write_text(LOG, encoding="utf-8")
        self.config.write_bytes(body)
        self.invoke(finish(PLAN), "--complete")
        self.launch("C1", code=2)
        self.assertEqual(self.invoke(PLAN, *RECORD)["scope"]["revision"], 2)
        self.invoke(finish(PLAN), "--complete", code=1)
        self.launch("C1", "C2", "C3")
        self.invoke(finish(PLAN), "--complete")
        self.config.unlink()
        before = self.history.read_bytes()
        self.invoke(finish(PLAN), "--complete", code=1)
        self.invoke(PLAN, *RECORD, code=1)
        self.assertEqual(before, self.history.read_bytes())

    def test_connection_survives_temporary_removal_of_all_links(self):
        self.invoke(PLAN, *INIT)
        config = self.config.read_bytes()
        self.config.unlink()
        self.invoke(V3, *RECORD, code=1)
        self.config.write_bytes(config)
        self.invoke(V3, *RECORD)
        self.config.unlink()
        self.invoke(PLAN, *RECORD, code=1)
        self.config.write_bytes(config)
        self.assertTrue(self.invoke(PLAN, *RECORD)["links"][0]["cucumber"])

    def test_old_report_without_overall_outcome_requires_retry(self):
        self.invoke(PLAN, *INIT)
        data = self.launch("C1")
        del data["hash"], data["tests"]["run_passed"]
        self.journal.write_text(RUNS["seal"](data, []) + "\n", encoding="utf-8")
        result = self.invoke(PLAN.replace("[ ] C1", "[x] C1"), code=1)
        self.assertIn("run_required", {i["code"] for i in result["issues"]})
        self.launch("C1", "C2", "C3")
        self.invoke(finish(PLAN), "--complete")

    def test_configuration_is_data_and_technical_work_needs_no_runner(self):
        for text in ('{}', '{"inputs":[]}', '{"inputs":["../steps.js"]}', '{"inputs":["steps.js"],"cmd":"run"}',
                     '{"inputs":["steps.js"],"inputs":["more.js"]}', 'malformed'):
            self.config.write_text(text)
            result = self.invoke(PLAN, *INIT, code=1)
            self.assertIn("cucumber_config", {i["code"] for i in result["issues"]})
            self.assertFalse(self.history.exists())
        self.config.unlink()
        self.config.symlink_to(self.steps)
        self.invoke(PLAN, *INIT, code=1)
        self.config.unlink()
        self.config.write_text('{"inputs":["steps.js"]}')
        self.invoke(V3, *INIT, isolated=True)
        self.launch("C1", code=2)
        self.journal.write_text(LOG, encoding="utf-8")
        self.assertTrue(self.invoke(finish(V3), "--complete", isolated=True)["complete"])

    def test_resealed_wrong_scenario_or_mode_rejected_by_history(self):
        self.invoke(PLAN, *INIT)
        data = self.launch("C1")
        for update in ({"tests": RUNS["cucumber_counts"]({"S9": "passed"}, True)},
                       {"test_mode": None, "tests": None}, {"tests": RUNS["cucumber_counts"]({"S1": "skipped"}, True)}):
            changed = {**data, **update}
            del changed["hash"]
            self.journal.write_text(RUNS["seal"](changed, []) + "\n", encoding="utf-8")
            self.assertIn("invalid_run", {i["code"] for i in self.invoke(PLAN, code=1)["issues"]})
