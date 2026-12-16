"""Проверка калибровки на той же версии, что будет у участника."""

import os
import tempfile
import unittest
from pathlib import Path

from adapters.base import FixtureAdapter
from reports.text import BY_TASK
from runner import isolation, source
from runner.attempts import run
from runner.contracts import ROOT, TITLES, REQUIRED_CHECKS, load_task, read

FAILURES = {"D01": "edges", "R01": "tie_ids", "B01": "repeat_done"}


class ManifestTest(unittest.TestCase):
    def test_metadata(self):
        for task in TITLES:
            self.assertEqual(task, load_task(task)["id"])
            self.assertEqual(tuple(BY_TASK[task]), REQUIRED_CHECKS[task])
            for variant in ("correct", "wrong"):
                self.assertTrue(FixtureAdapter(variant, task).path.is_file())


@unittest.skipUnless(os.environ.get("F01_DOCKER_TESTS") == "1", "Нужен Docker")
class AcceptanceTest(unittest.TestCase):
    def test_controls(self):
        for task, reason in FAILURES.items():
            for variant in ("correct", "wrong"):
                with self.subTest(task=task, variant=variant), tempfile.TemporaryDirectory() as tmp:
                    code = run(FixtureAdapter(variant, task), load_task(task), Path(tmp))
                    output, = Path(tmp).iterdir()
                    record = read(output / "run.json")
                    failures = [r["id"] for r in record["checks"] if not r["passed"]]
                    self.assertEqual(tuple(r["id"] for r in record["checks"]), REQUIRED_CHECKS[task])
                    self.assertEqual(failures, [] if variant == "correct" else [reason])
                    self.assertEqual(code, 0 if variant == "correct" else 1)
                    self.assertEqual(read(output / "public/run.json")["reason"], record["reason"])
                    self.assertIn(TITLES[task], (output / "report.html").read_text(encoding="utf-8"))

    def test_source_without_refactoring(self):
        archive = source.snapshot(source.lock(), ROOT / ".cache")
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "app"
            source.unpack(archive, workspace)
            checks = isolation.evaluate(isolation.prepare(archive), workspace, Path(tmp),
                                        load_task("R01")["limits"], "R01")
            self.assertEqual([x["id"] for x in checks if not x["passed"]], ["structure"])
