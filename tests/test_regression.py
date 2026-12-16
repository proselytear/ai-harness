import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner import isolation, regression, source
from runner.contracts import ROOT, load_task
from runner.policy import apply_patch

SUITE = "org.example.taskboard.D01RegressionTest"


def report(failure="", skipped=0, errors=0, method="keepsTitle", count=1):
    return (f'<testsuite name="{SUITE}" tests="{count}" failures="{int(bool(failure))}" '
            f'skipped="{skipped}" errors="{errors}"><testcase name="{method}" classname="{SUITE}">'
            f'{failure}</testcase></testsuite>').encode()


def assertion(method="keepsTitle"):
    return (f'<failure type="java.lang.AssertionError">wrong title\n\t'
            f'at {SUITE}.{method}(D01RegressionTest.java:15)</failure>')


class ReportTest(unittest.TestCase):
    def test_only_assertions_in_executed_method_count(self):
        parsed = regression._read_report(report(assertion()), SUITE, False)
        self.assertEqual((parsed["outcome"], parsed["tests"], parsed["failed"]),
                         ("assertion", ["keepsTitle"], ["keepsTitle"]))
        data = report(assertion(), method="keepsTitle(String)[1]")
        self.assertEqual(regression._read_report(data, SUITE, False)["outcome"], "assertion")
        for data, reason in ((report(assertion("prepare")), "outside_test"),
                             (report(assertion("afterEach")), "outside_test"),
                             (report(assertion().replace("AssertionError", "RuntimeException")), "outside_test"),
                             (report(errors=1), "test_error"), (report(skipped=1), "skipped")):
            with self.subTest(reason=reason):
                self.assertEqual(regression._read_report(data, SUITE, False)["reason"], reason)

    def test_reject_incomplete_or_contradictory_evidence(self):
        for data, built in [(report(count=2), True), (report(), False), (report(assertion()), True),
                            (report().replace(b"RegressionTest", b"AnotherTest"), True),
                            (report(method=""), True), (b"<testsuite>", True),
                            (b"<!DOCTYPE testsuite>" + report(), True),
                            (b"x" * (regression.MAX_REPORT + 1), True)]:
            self.assertEqual(regression._read_report(data, SUITE, built)["outcome"], "invalid")
        self.assertEqual(regression._read_report(report(), SUITE, True)["outcome"], "pass")


def done(data=b"", code=0):
    return subprocess.CompletedProcess([], code, stdout=data, stderr=b"")


class IsolationTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.test = isolation.regression_path(self.root, "D01")
        self.test.parent.mkdir(parents=True)
        self.test.write_text("test")
        self.test.with_name("TaskApiTestSupport.java").write_text("support")
        (self.root / "openapi.yaml").write_text("{}")
        self.args = ("image", self.root, self.root / "logs", load_task()["limits"], "D01")

    @patch.object(isolation, "_docker")
    def test_separate_instances_without_new_test(self, docker):
        def fake(*args, **kwargs):
            if args[0] == "run" and "-i" in args:
                return done(json.dumps([{"suite": args[-2]}]).encode())
            return done()

        docker.side_effect = fake
        result = isolation.evaluate_repair(*self.args)
        self.assertEqual(set(result), {"original", "holdout", "diagnostic"})
        calls = docker.call_args_list
        checkers = [c.args for c in calls if c.args[0] == "run" and "-i" in c.args]
        self.assertEqual({cmd[-1] for cmd in checkers}, {"8080", "8081", "8082"})
        self.assertEqual(len(checkers), 3)
        self.assertEqual({cmd[-2] for cmd in checkers}, set(result))
        jobs = [c for c in calls if c.args[0] == "exec" and "-i" in c.args]
        self.assertEqual(len(jobs), 1)
        with tarfile.open(fileobj=io.BytesIO(jobs[0].kwargs["data"])) as bundle:
            self.assertCountEqual([Path(p).name for p in bundle.getnames()],
                                  ["TaskApiTestSupport.java", "openapi.yaml"])

    @patch.object(isolation, "_docker")
    def test_compile_error_timeout_and_missing_test(self, docker):
        docker.side_effect = [done(), done(code=20), done(b"COMPILATION ERROR"), done(code=24)]
        self.assertEqual(regression.probe(*self.args)["outcome"], "compile")
        start, run = [c.args for c in docker.call_args_list[:2]]
        self.assertEqual(start[start.index("--network") + 1], "none")
        self.assertEqual(run[-1], SUITE)
        docker.side_effect = TimeoutError()
        self.assertEqual(regression.probe(*self.args)["outcome"], "timeout")
        self.test.unlink()
        self.assertEqual(regression.probe(*self.args)["reason"], "missing")


TEST = r'''
package org.example.taskboard;
import org.junit.jupiter.api.Test;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
class D01RegressionTest extends TaskApiTestSupport {
    @Test
    void keepsTitle() throws Exception {
        create("{\"title\":\" Книга \",\"position\":0,\"status\":\"OPEN\"}")
            .andExpect(jsonPath("$.title").value(" Книга "));
    }
}
'''


@unittest.skipUnless(os.environ.get("F01_DOCKER_TESTS") == "1", "Нужен Docker")
class DockerTest(unittest.TestCase):
    def test_original_api_runs_before_testing_the_regression(self):
        archive = source.snapshot(source.lock(), ROOT / ".cache")
        image = isolation.prepare(archive)
        limits = load_task("D01")["limits"]
        for choice, expected in (("wrong", "assertion"), ("correct", "pass")):
            with self.subTest(choice=choice), tempfile.TemporaryDirectory() as tmp:
                app, logs = Path(tmp) / "app", Path(tmp) / "logs"
                source.unpack(archive, app)
                apply_patch(app, (ROOT / f"fixtures/D01/{choice}.patch").read_bytes())
                test = isolation.regression_path(app, "D01")
                test.write_text("not Java", encoding="utf-8")
                result = isolation.evaluate_repair(image, app, logs, limits, "D01")
                for checks in result.values():
                    self.assertTrue(checks)
                    self.assertEqual(all(c["passed"] for c in checks), choice == "correct")
                test.write_text(TEST, encoding="utf-8")
                run = regression.probe(image, app, logs / "probe", limits, "D01")
                self.assertEqual((run["outcome"], run["tests"]), (expected, ["keepsTitle"]), run)
