import io
import json
import tarfile
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from adapters.codex import CodexAdapter, context_files
from runner import series
from runner.contracts import REQUIRED_CHECKS, load_task, read, write
from runner.review import review

A = b'--- a/openapi.yaml\n+++ b/openapi.yaml\n@@ -1 +1 @@\n-{}\n+{"value":1}\n'
B = A.replace(b"1}", b"2}")


class ProfileTest(unittest.TestCase):
    def test_only_one_variable_changes(self):
        full, reduced, guided = [CodexAdapter(profile=p).profile for p in ("developer", "focused", "guided")]
        self.assertEqual(full, dict(reduced, context="all"))
        self.assertEqual(full, dict(guided, instructions=full["instructions"]))
        self.assertNotEqual(full["instructions"], guided["instructions"])
        source = {"src/main/java/App.java": "", "openapi.yaml": "", "src/test/java/Test.java": ""}
        self.assertEqual(len(context_files(source, reduced["context"])), 2)
        self.assertEqual(context_files(source, guided["context"]), source)
        with self.assertRaises(ValueError):
            CodexAdapter(profile="../../example")

    def test_prompt_has_only_selected_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "openapi.yaml").write_text("{}")
            (root / "src/test/java").mkdir(parents=True)
            (root / "src/test/java/T.java").write_text("TEST_ONLY")
            (root / "private.txt").write_text("LOCAL_ONLY")
            agent = CodexAdapter(profile="focused")
            data = dict(invocations=0)
            with patch.object(agent, "_invoke", return_value=A) as invoke:
                agent.produce(root, load_task("D01"), root, data)
            prompt = invoke.call_args.args[2]
            self.assertEqual(json.loads(prompt)["files"], {"openapi.yaml": "{}"})
            self.assertNotIn(b"TEST_ONLY", prompt)
            self.assertNotIn(b"LOCAL_ONLY", prompt)
            self.assertEqual(len(prompt), data["prompt_bytes"])
            self.assertEqual(len(data["prompt_sha256"]), 64)


class SeriesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "example"
        self.args = Namespace(name="example", tasks=["D01"], repeat=2, codex=True,
                              profiles=["developer", "focused"], model="test-model",
                              max_calls=4, dry_run=False)
        self.tar = self.root / "app.tar"
        with tarfile.open(self.tar, "w") as archive:
            spec = tarfile.TarInfo("openapi.yaml")
            spec.size = 3
            archive.addfile(spec, io.BytesIO(b"{}\n"))

        def mock_cli(agent, record):
            record.update(profile_id=agent.profile_id, profile_sha256=agent.profile_digest,
                          profile_version="2.0", model=agent.model, invocations=0, cli_version="test")

        def evaluate(image, workspace, output, limits, task_id):
            return [dict(id=k, expected="yes", actual="yes", passed=True) for k in REQUIRED_CHECKS[task_id]]

        self.env = patch("runner.series._environment", return_value=dict(image="fake", cli_version="test"))
        self.cli = patch.object(CodexAdapter, "produce", return_value=A)
        for ctx in (self.env, self.cli, patch("runner.series.SERIES", self.root),
                    patch.object(CodexAdapter, "preflight", mock_cli),
                    patch("runner.attempts.snapshot", return_value=self.tar),
                    patch("runner.review.snapshot", return_value=self.tar),
                    patch("runner.isolation.evaluate", evaluate),
                    patch("runner.series.subprocess.check_output", side_effect=self.git),
                    patch("runner.attempts.subprocess.run", side_effect=self.command()),
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
            value = ctx.__enter__()
            self.addCleanup(ctx.__exit__, None, None, None)
            if ctx is self.env:
                self.environment = value
            if ctx is self.cli:
                self.produce = value

    def git(self, args, **kwargs):
        return "a" * 40 if "rev-parse" in args else b""

    def command(self):
        import subprocess
        original = subprocess.run

        def run(args, **kwargs):
            if args[:2] == ["git", "rev-parse"]:
                return subprocess.CompletedProcess(args, 0, stdout="a" * 40)
            if args[:2] == ["git", "status"]:
                return subprocess.CompletedProcess(args, 0, stdout=b"")
            return original(args, **kwargs)
        return run

    def test_plan_rotation_and_duplicate_inputs(self):
        plan = series.make_plan(["F01", "B01"], 2, "codex", ["developer", "guided"])
        rows = series.schedule(plan)
        self.assertEqual([r["variant"] for r in rows[::2]], ["developer", "developer", "guided", "guided"])
        for tasks, count, variants in [(["F01"] * 2, 1, None), (["D01"], 0, None),
                                       (["R01"], 2, ["focused"] * 2)]:
            with self.assertRaises(ValueError):
                series.make_plan(tasks, count, "codex", variants)
        with self.assertRaises(ValueError):
            series.folder_for("../other")

    def test_preflight_budget_and_preview_never_invoke_model(self):
        self.args.max_calls = 3
        with self.assertRaises(ValueError):
            series.start(self.args)
        self.args.dry_run = True
        self.assertEqual(series.start(self.args), 0)
        self.assertFalse(self.folder.exists())
        self.produce.assert_not_called()
        self.environment.assert_not_called()

    def test_cancel_resume_and_budget_bound(self):
        self.produce.side_effect = [A, KeyboardInterrupt(), A, A]
        self.assertEqual(series.start(self.args), 2)
        self.assertEqual(self.produce.call_count, 2)
        for args in [(False, None), (True, 3)]:
            with self.assertRaises(ValueError):
                series.execute(self.folder, *args)
        self.assertEqual(series.execute(self.folder, True, 4), 2)
        self.assertEqual(series.execute(self.folder, True, 4), 2)
        self.assertEqual(self.produce.call_count, 4)
        data = read(self.folder / "public/comparison.json")
        self.assertEqual(data["groups"][1]["errors"], 1)
        self.assertEqual(data["pairs"][0]["unresolved"], 1)
        self.assertEqual(data["pairs"][0]["both_pass"], 1)
        self.assertNotIn("test-model", str(data))

    def test_interrupted_slot_without_record_not_retried(self):
        self.produce.side_effect = [KeyboardInterrupt(), A, A, A]
        series.start(self.args)
        path, = (self.folder / "attempts").iterdir()
        (path / "run.json").rename(self.root / "incomplete.json")
        self.environment.return_value = {"image": "different", "cli_version": "test"}
        with self.assertRaises(ValueError):
            series.execute(self.folder, True, 4)
        self.assertEqual(self.produce.call_count, 1)
        self.environment.return_value["image"] = "fake"
        self.assertEqual(series.execute(self.folder, True, 4), 2)
        self.assertEqual(self.produce.call_count, 4)
        self.assertEqual(read(self.folder / "public/comparison.json")["groups"][0]["missing"], 1)

    def test_plan_change_and_concurrent_resume_rejected(self):
        self.assertEqual(series.start(self.args), 0)
        with series.locked(self.folder) as plan:
            with self.assertRaises(ValueError):
                series.execute(self.folder, True, 4)
        plan["variants"].reverse()
        write(self.folder / "plan.json", plan)
        with self.assertRaises(ValueError):
            series.execute(self.folder, True, 4)
        self.assertEqual(self.produce.call_count, 4)

    def test_no_pass_without_patch(self):
        series.start(self.args)
        path = self.folder / "attempts/001-D01-developer/run.json"
        write(path, dict(read(path), patch_sha256=None))
        with self.assertRaises(ValueError):
            series.load_rows(self.folder, read(self.folder / "plan.json"))

    def test_manual_delta_measured_between_results(self):
        self.assertEqual(series.start(self.args), 0)
        plan = read(self.folder / "plan.json")
        rows = series.load_rows(self.folder, plan)
        self.assertEqual(review(self.folder, rows[0], 0, None)["kind"], "accepted")
        with self.assertRaises(ValueError):
            review(self.folder, rows[0], 0, None)
        fixed = self.root / "fix.patch"
        fixed.write_bytes(A)
        with self.assertRaises(ValueError):
            review(self.folder, rows[1], 3, fixed)
        fixed.write_bytes(B)
        info = review(self.folder, rows[1], 3, fixed)
        self.assertEqual((info["added"], info["removed"], info["minutes"]), (1, 1, 3))
        self.assertEqual(series.load_rows(self.folder, plan)[1]["review"], info)
        path = self.folder / "attempts/002-D01-focused/review.json"
        write(path, dict(info, added=100))
        with self.assertRaises(ValueError):
            series.load_rows(self.folder, plan)

    def test_failed_patch_cannot_be_accepted(self):
        self.assertEqual(series.start(self.args), 0)
        row = series.load_rows(self.folder, read(self.folder / "plan.json"))[0]
        row["run"]["status"] = "FAIL"
        with self.assertRaises(ValueError):
            review(self.folder, row, 0, None)
        with self.assertRaises(ValueError):
            review(self.folder, row, -1, None)
