"""Приёмка одного патча через оба бесплатных входа с настоящим Docker."""

import os
import tempfile
import unittest
from pathlib import Path

from adapters.base import FixtureAdapter, PatchAdapter
from runner.attempts import run
from runner.contracts import load_task, read, validate


@unittest.skipUnless(os.environ.get("F01_DOCKER_TESTS") == "1", "Включите F01_DOCKER_TESTS=1")
class RealAttemptsTest(unittest.TestCase):
    def test_patch_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            task = load_task()
            self.assertEqual(run(FixtureAdapter("correct"), task, directory), 0)
            first, = directory.iterdir()
            self.assertEqual(run(PatchAdapter(first / "patch.diff"), task, directory), 0)
            second, = set(directory.iterdir()) - {first}
            a, b = [read(folder / "run.json") for folder in (first, second)]
            self.assertEqual((a["adapter"], b["adapter"]), ("fixture", "patch"))
            for key in ("app_commit", "patch_sha256", "files", "status", "reason", "checks"):
                self.assertEqual(a[key], b[key], key)
            for folder in (first, second):
                public = validate("public-run", read(folder / "public/run.json"))
                self.assertEqual(len(public["checks"]), 17)
                self.assertEqual(public["status"], "PASS")
                self.assertTrue((folder / "report.html").is_file())
                self.assertTrue((folder / "public/report.md").is_file())
