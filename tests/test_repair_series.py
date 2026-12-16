"""Проверка парного запуска через настоящий интерфейс команд и локальную замену CLI."""

import io
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from adapters.codex import CodexAdapter, patch_from_edits
from runner import repair, series
from runner.__main__ import main
from runner.contracts import REQUIRED_CHECKS, read, write
from runner.source import digest


MODEL = "model-test"
FILES = {"src/main/java/org/example/taskboard/TaskController.java": "broken\n"}
EXAMPLE = {"requests": [{"method": "GET", "path": "/api/tasks"}],
           "expected": "HTTP 200", "actual": "HTTP 400"}

# Считаем вызовы по журналу исполнителя, независимо от записей стенда.
FAKE_CLI = r'''#!/usr/bin/env python3
import json
import sys
from pathlib import Path

root = Path(__file__).parent
if sys.argv[1:] == ["--version"]:
    print("test-cli 1")
    sys.exit(0)
if sys.argv[1:] == ["login", "status"]:
    sys.exit(0)
assert sys.argv[1] == "exec" and sys.argv[sys.argv.index("--model") + 1] == "model-test"
assert not Path("graders").exists()
request = json.load(sys.stdin)
with (root / "calls.jsonl").open("a", encoding="utf-8") as file:
    print(json.dumps(request), file=file)
print(json.dumps({"type":"turn.started", "model":"model-test"}))
print(json.dumps({"type":"turn.completed", "usage":{"input_tokens":27, "output_tokens":9}}))
if (root / "stop").exists():
    sys.exit(1)
reply = {"status":"patch", "edits":[
    {"path":next(iter(request["files"])), "before":"broken", "after":"fixed"}]}
if (root / "refuse").exists():
    reply = {"status":"refused", "edits":[]}
Path(sys.argv[sys.argv.index("--output-last-message") + 1]).write_text(json.dumps(reply))
'''


class RepairSeriesTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.folder = self.root / "trials"
        self.attempts = self.folder / "attempts"
        cli = self.root / "codex"
        cli.write_text(FAKE_CLI, encoding="utf-8")
        cli.chmod(0o700)
        self.start = ("series --experiment repair --codex --model model-test --name trials "
                      "--tasks D01 --repeat 1 --max-calls 2")
        self.resume = "resume trials --codex --max-calls 2"
        self.local = "resume trials --checks-only"
        stack.enter_context(redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(series, "SERIES", self.root))
        stack.enter_context(patch("adapters.codex.shutil.which", return_value=str(cli)))
        stack.enter_context(patch("runner.series.subprocess.check_output",
                                  side_effect=lambda args, **kw: "a" * 40 if "rev-parse" in args else b""))
        for module in ("series", "repair_series"):
            stack.enter_context(patch(f"runner.{module}.snapshot", return_value=self.root / "unused"))
        stack.enter_context(patch("runner.isolation._docker", side_effect=AssertionError("Вызван Docker")))
        self.prepare = stack.enter_context(patch("runner.isolation.prepare", return_value="image"))
        self.board = stack.enter_context(patch("runner.isolation.evaluate_repair", return_value={}))
        stack.enter_context(patch.object(repair, "confirm", return_value=EXAMPLE))
        stack.enter_context(patch.object(repair, "start_tree", return_value=FILES))
        self.grade = stack.enter_context(patch.object(repair, "evaluate", side_effect=self.evaluate))

    @staticmethod
    def cli(command):
        with patch.object(sys, "argv", ["runner", *command.split()]):
            return main()

    def calls(self):
        log = self.root / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]

    def summary(self):
        return read(self.folder / "public/comparison.json")

    def evaluate(self, archive, plan, run, path, answer=None, complete=None):
        if answer is not None:
            # В момент первой отложенной проверки обе позиции уже заняты.
            slot = int(run["run_id"].split("-")[0])
            first = (slot - 1) // 2 * 2 + 1
            for number in (first, first + 1):
                other, = self.attempts.glob(f"{number:03d}-*")
                self.assertTrue((other / "answer.json").is_file())
            complete = patch_from_edits(FILES, answer)
        for file in ("patch.diff", "change.diff"):
            (path / file).write_bytes(complete)
        task = run["task_id"]
        keys = {"original": REQUIRED_CHECKS[task], **repair.IDS[task]}
        suites = {name: [dict(id=key, passed=True) for key in ids] for name, ids in keys.items()}
        probes = {name: dict(outcome="pass", tests=["method"]) for name in repair.TREES}
        probes["wrong"].update(outcome="assertion", failed=["method"])
        sha = digest(path / "patch.diff")
        run.update(patch_sha256=sha, change_sha256=sha, final_sha256=sha, suites=suites,
                   probes=probes, **repair.decision(task, suites, probes))

    def test_limit_preview_and_explicit_model(self):
        request = self.start.replace("D01", "D01 B01").replace("--repeat 1", "--repeat 2")
        for cmd in (request.replace("calls 2", "calls 7"),
                    self.start.replace("--model model-test", ""),
                    self.start + " --profiles guided", self.start.replace("--max-calls 2", "")):
            with self.subTest(cmd=cmd), self.assertRaises(ValueError):
                self.cli(cmd)
        self.assertEqual(self.cli(request + " --dry-run"), 0)
        self.assertFalse(self.folder.exists())
        self.prepare.assert_not_called()
        self.assertFalse(self.calls())

    def test_failed_calibration_prevents_all_calls(self):
        self.board.side_effect = [{}, {}, ValueError("B01")]
        with self.assertRaisesRegex(ValueError, "B01"):
            self.cli(self.start.replace("D01", "D01 B01").replace("calls 2", "calls 4"))
        self.assertFalse(self.calls())
        self.grade.assert_not_called()

    def test_two_submissions_then_grading_and_local_replay(self):
        self.assertEqual(self.cli(self.start), 0)
        a, b = self.calls()
        self.assertEqual(b.pop("example"), EXAMPLE)
        self.assertEqual(a, b)
        self.assertEqual(a["files"], FILES)
        self.assertEqual(self.grade.call_count, 2)
        for path in self.attempts.iterdir():
            item = read(path / "run.json")
            self.assertEqual(item["invocations"], 1)
            self.assertEqual(item["actual_model"], MODEL)
            self.assertEqual(item["start_sha256"], repair.fingerprint(FILES))
        self.assertEqual(self.summary()["pairs"][0]["both_pass"], 1)
        for group in self.summary()["groups"]:
            self.assertEqual(group["input_tokens"], {"sum": 27, "n": 1})
            self.assertEqual(group["output_tokens"], {"sum": 9, "n": 1})
        with patch.object(CodexAdapter, "preflight", side_effect=AssertionError("Вызван CLI")):
            for cmd in ("compare trials", "replay trials --slot 1", self.local, self.resume):
                self.assertEqual(self.cli(cmd), 0)
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.board.call_count, 2)
        for key in ("input_tokens", "cli_version"):
            with self.subTest(key=key):
                write(path / "run.json", dict(item, **{key: 999}))
                with self.assertRaises(ValueError):
                    self.cli("compare trials")
                write(path / "run.json", item)

    def test_refusal_is_kept_and_not_retried(self):
        (self.root / "refuse").touch()
        self.assertEqual(self.cli(self.start), 0)
        for path in self.attempts.iterdir():
            run = read(path / "run.json")
            self.assertEqual((run["status"], run["reason"]), ("FAIL", "refused"))
        self.assertEqual(self.cli(self.resume), 0)
        self.assertEqual(len(self.calls()), 2)

    def test_interrupt_before_reservation_can_resume(self):
        with patch("runner.repair_series.submit", side_effect=KeyboardInterrupt):
            self.assertEqual(self.cli(self.start), 2)
        self.assertEqual(self.cli(self.local), 2)
        self.assertFalse(self.calls())
        self.assertEqual(self.cli(self.resume), 0)
        self.assertEqual(len(self.calls()), 2)

    def test_interrupted_after_third_call_no_double_spend(self):
        invoke = CodexAdapter.submit

        def stop_after_answer(adapter, *args):
            result = invoke(adapter, *args)
            if len(self.calls()) == 3:
                raise KeyboardInterrupt
            return result

        request = self.start.replace("D01", "D01 B01").replace("--repeat 1", "--repeat 2")
        with patch.object(CodexAdapter, "submit", stop_after_answer):
            self.assertEqual(self.cli(request.replace("calls 2", "calls 8")), 2)
        self.assertEqual((len(self.calls()), self.grade.call_count), (3, 2))
        self.assertEqual(self.cli(self.local), 2)
        self.assertEqual(self.grade.call_count, 2)
        with self.assertRaises(ValueError):
            self.cli(self.resume.replace("calls 2", "calls 7"))
        self.assertEqual(len(self.calls()), 3)
        self.assertEqual(self.cli(self.resume.replace("calls 2", "calls 8")), 0)
        self.assertEqual(len(self.calls()), 8)
        self.assertEqual(["example" in call for call in self.calls()], [False, True] * 2 + [True, False] * 2)
        self.assertEqual(self.grade.call_count, 8)

    def test_hard_stop_after_answer_then_grade_without_cli(self):
        self.grade.side_effect = KeyboardInterrupt
        self.assertEqual(self.cli(self.start), 2)
        self.grade.side_effect = self.evaluate
        # После SIGKILL возможна запись ответа без финального журнала вызова.
        path = self.attempts / "002-D01-example"
        (path / "submitted.json").unlink()
        with patch.object(CodexAdapter, "preflight", side_effect=AssertionError("Вызван CLI")):
            self.assertEqual(self.cli(self.local), 0)
        item = read(path / "run.json")
        self.assertIsNone(item["duration_ms"])
        self.assertEqual((item["input_tokens"], item["invocations"]), (27, 1))
        self.assertEqual(self.cli(self.resume), 0)
        self.assertEqual(len(self.calls()), 2)

    def test_interruption_after_dispatch_keeps_usage_without_fabricating_answer(self):
        (self.root / "stop").touch()
        with patch("runner.repair_series.grade", side_effect=KeyboardInterrupt):
            self.assertEqual(self.cli(self.start), 2)
        path = self.attempts / "002-D01-example"
        (path / "submitted.json").unlink()
        self.assertFalse((path / "answer.json").exists())
        self.assertEqual(self.cli(self.local), 2)
        item = read(path / "run.json")
        self.assertEqual((item["status"], item["reason"]), ("ERROR", "cancelled"))
        self.assertEqual((item["invocations"], item["output_tokens"]), (1, 9))
        self.assertEqual(self.summary()["pairs"][0]["incomplete"], 1)
        self.assertEqual(self.cli(self.resume), 2)
        self.grade.assert_not_called()
        self.assertEqual(len(self.calls()), 2)

    def test_check_interruption_tampering_and_incompatible_flags(self):
        self.grade.side_effect = KeyboardInterrupt
        self.assertEqual(self.cli(self.start), 2)
        self.grade.side_effect = self.evaluate
        (self.attempts / "001-D01-signal/answer.json").write_text("{}")
        for cmd in (self.local + " --codex", self.local + " --max-calls 2", self.local):
            with self.assertRaises(ValueError):
                self.cli(cmd)
        self.assertEqual(len(self.calls()), 2)
