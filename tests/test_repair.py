import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from adapters.codex import CodexAdapter
from graders.repair import IDS, diagnostic_case
from runner import repair, repair_series, review
from runner.contracts import REQUIRED_CHECKS, TITLES, load_repair, read, write
from runner.policy import Rejected


def suites(task="D01"):
    ids = dict(original=REQUIRED_CHECKS[task], **IDS[task])
    return {name: [dict(id=i, passed=True, expected="yes", actual="yes") for i in items]
            for name, items in ids.items()}


def probes():
    return dict(wrong=dict(outcome="assertion", tests=["method"], failed=["method"]),
                correct=dict(outcome="pass", tests=["method"], failed=[]),
                candidate=dict(outcome="pass", tests=["method"], failed=[]))


class DecisionTest(unittest.TestCase):
    def test_code_and_test_are_independent(self):
        full, test = suites(), probes()
        self.assertEqual(repair.decision("D01", full, test)["status"], "PASS")
        self.assertEqual(repair.decision("D01", full, {})["reason"], "missing")
        full["holdout"][0]["passed"] = False
        self.assertEqual(repair.decision("D01", full, test),
                         dict(status="FAIL", reason="holdout", behavior="FAIL", regression="verified"))
        full["holdout"].pop()
        with self.assertRaises(repair.isolation.Incomplete):
            repair.decision("D01", full, test)

    def test_bad_evidence_never_counts(self):
        for tree, outcome, expected in (("wrong", "pass", "weak"), ("wrong", "compile", "invalid"),
                ("wrong", "skipped", "invalid"), ("wrong", "invalid", "invalid"),
                ("correct", "assertion", "invalid"), ("candidate", "assertion", "invalid"),
                ("wrong", "timeout", "error"), ("correct", "error", "error")):
            with self.subTest(tree=tree, outcome=outcome):
                p = probes()
                p[tree]["outcome"] = outcome
                self.assertEqual(repair.evidence(p), expected)
                self.assertNotEqual(repair.decision("D01", suites(), p)["status"], "PASS")
        p = probes()
        p["correct"]["tests"] = ["different"]
        self.assertEqual(repair.evidence(p), "invalid")
        p = probes()
        p["wrong"]["failed"] = []
        self.assertEqual(repair.evidence(p), "invalid")

    def test_only_the_safe_example_varies(self):
        for task in TITLES:
            spec = load_repair(task)
            rejected = suites(task)
            rejected["original"][REQUIRED_CHECKS[task].index(spec["reason"])]["passed"] = False
            rejected["holdout"][IDS[task]["holdout"].index(repair.HOLDOUT[task])].update(
                passed=False, actual="UNSEEN_CASE")
            (_, expected, observed) = (task, *diagnostic_case(task)[1])
            rejected["diagnostic"][0].update(passed=False, expected=expected[2], actual=observed[2])
            example = repair.confirm(task, dict(wrong=rejected, correct=suites(task)))
            prompts = repair_series.prompts(CodexAdapter(), task, {"openapi.yaml": "{}"}, example)
            plain, detailed = [json.loads(prompts[k]) for k in ("signal", "example")]
            self.assertEqual(detailed.pop("example"), example)
            self.assertEqual(detailed, plain)
            self.assertNotIn(b"UNSEEN_CASE", prompts["example"])
            self.assertNotIn(b"wrong.patch", prompts["signal"])
            with self.assertRaises(ValueError):
                repair.confirm(task, dict(wrong=suites(task), correct=suites(task)))

    def test_scenario_rejects_unpinned_controls_or_extra_paths(self):
        spec = repair.load_repair("D01")
        for field in ("wrong_sha256", "correct_sha256"):
            broken = dict(spec, **{field: "0" * 64})
            with patch("runner.contracts.validate", return_value=broken), self.assertRaises(ValueError):
                repair.load_repair("D01")
        unsafe = dict(spec, allowed_paths=[*spec["allowed_paths"], "pom.xml"])
        with patch("runner.repair.load_repair", return_value=unsafe), self.assertRaises(ValueError):
            repair.allowed("D01")

    def test_control_rotation(self):
        plan = repair_series.repair_plan(["D01", "F01"], 2, "fixtures", None)
        rows = repair_series.series.schedule(plan)
        self.assertEqual([repair_series.control_case(r) for r in rows],
                         ["partial", "correct"] * 2 + ["weak", "correct"] * 2)
        with self.assertRaises(ValueError):
            repair_series.repair_plan(["D01"], 2, "codex", None)


class PatchTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name)
        self.archive = self.folder / "src.tar"
        self.path = repair.MAIN + "TaskController.java"
        self.existing = repair.TEST + "TaskControllerTest.java"
        files = {self.path: "initial\n", self.existing: "old\n", "openapi.yaml": "{}\n"}
        with tarfile.open(self.archive, "w") as archive:
            for name, content in files.items():
                entry = tarfile.TarInfo(name)
                entry.size = len(content)
                archive.addfile(entry, io.BytesIO(content.encode()))
        self.start = dict(files)
        self.start.update({self.path: "wrong\n", self.existing: "protected\n"})
        self.fixture = self.folder / "wrong.patch"
        self.fixture.write_bytes(repair.full_diff(files, self.start))
        self.answer = dict(status="patch", edits=[dict(path=self.path, before="wrong", after="fixed"),
                           dict(path=repair.test_path("D01"), before="", after="test\n")])
        self.plan = repair_series.repair_plan(["D01"], 1, "fixtures", None)
        mock = patch("runner.repair.fixture", return_value=self.fixture)
        mock.start()
        self.addCleanup(mock.stop)
        self.output = self.folder / "result"
        self.output.mkdir()

    def test_roundtrip_and_existing_tests(self):
        result = repair.materialize(self.archive, "D01", self.folder / "first", self.output,
                                    answer=self.answer)
        patch_bytes = (self.output / "patch.diff").read_bytes()
        self.assertIn(b"protected", patch_bytes)
        self.assertNotIn(b"protected", (self.output / "change.diff").read_bytes())
        replay = repair.materialize(self.archive, "D01", self.folder / "second", self.output,
                                    complete=patch_bytes)
        self.assertEqual(result, replay)
        with self.assertRaises(Rejected):
            repair.materialize(self.archive, "D01", self.folder / "third", self.output,
                               complete=patch_bytes.replace(b"+protected", b"+altered"))

    def test_cannot_modify_tests_or_untouched_openapi(self):
        for name, before in [(self.existing, "protected"), ("openapi.yaml", "{}"),
                             (repair.TEST + "Extra.java", "")]:
            edit = dict(path=name, before=before, after="modified")
            with self.assertRaises(Rejected):
                repair.materialize(self.archive, "D01", self.folder / Path(name).stem, self.output,
                                   answer=dict(status="patch", edits=[edit]))
        self.assertFalse((self.output / "patch.diff").exists())

    def test_return_and_verified_revision(self):
        row = dict(task="D01", round=1, slot=1, variant="signal", review=None)
        plan = self.plan
        plan.update(image="image")
        path = self.folder / "attempts" / "001-D01-signal"
        path.mkdir(parents=True)
        record = repair_series.identity(plan, row)
        record.update(repair.materialize(self.archive, "D01", self.folder / "before", path,
                                         answer=self.answer))
        record.update(status="FAIL", reason="holdout")
        row["run"] = record
        with self.assertRaises(ValueError):
            review.review_repair(self.folder, plan, row, 0, None, None)
        row["review"] = review.review_repair(self.folder, plan, row, 2, None, "preserve title")
        alternate = self.folder / "revised.patch"
        alternate.write_bytes((path / "patch.diff").read_bytes().replace(b"+fixed", b"+revised"))
        with patch("runner.review.snapshot", return_value=self.archive), \
                patch("runner.isolation.evaluate_repair", return_value=suites()), \
                patch("runner.regression.probe", side_effect=lambda image, source, output, limits, task:
                      probes()[source.name]):
            data = review.review_repair(self.folder, plan, row, 3, alternate, None)
            self.assertEqual((data["kind"], data["minutes"], data["added"], data["removed"]),
                             ("revised", 5, 1, 1))
            self.assertEqual(data["first_review"]["comment"], "preserve title")
            self.assertEqual(record["status"], "FAIL")
            write(path / "review.json", dict(data, added=500))
            with self.assertRaises(ValueError):
                review.checked_repair_review(path, record)
