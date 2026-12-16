"""Внешняя приёмка и запуск нового класса на трёх реализациях, без CLI."""

import os
import tempfile
import unittest
from pathlib import Path

from runner import isolation, repair
from runner.contracts import ROOT, TITLES, read
from runner.source import lock, snapshot


@unittest.skipUnless(os.environ.get("REPAIR_DOCKER") == "1", "Включите REPAIR_DOCKER=1")
class RepairDockerTest(unittest.TestCase):
    def test_controls(self):
        archive = snapshot(lock(), ROOT / ".cache")
        plan = dict(image=isolation.prepare(archive))
        tasks = os.environ.get("REPAIR_TASKS", "D01 B01 F01 R01").split()
        for task in tasks:
            self.assertIn(task, TITLES)
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                start, example = repair.calibrate(folder, plan, archive, task)
                self.assertIn("actual", example)
                for case in ("correct", "partial"):
                    with self.subTest(task=task, case=case):
                        print(f"{task} · {case}", flush=True)
                        out = folder / case
                        out.mkdir()
                        row = dict(task_id=task)
                        answer = read(ROOT / "fixtures" / task / "repair" / (case + ".json"))
                        repair.evaluate(archive, plan, row, out, answer=answer)
                        self.assertEqual(row["start_sha256"], start)
                        self.assertEqual(row["regression"], "verified", row.get("probes"))
                        self.assertEqual(row["reason"], "ok" if case == "correct" else "holdout")
                        failed = repair.failures(task, row["suites"])
                        self.assertFalse(failed["diagnostic"])
                        self.assertFalse(failed["original"], failed)
                        self.assertEqual(failed["holdout"], [] if case == "correct" else [repair.HOLDOUT[task]])
