from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from reports.summary import summary
from runner.application import build_problem
from runner.contracts import write


class SummaryTest(unittest.TestCase):
    def test_denominator_includes_failures_and_errors(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for i, status in enumerate(("PASS", "FAIL", "ERROR", "PASS")):
                folder = root / str(i)
                folder.mkdir()
                write(folder / "run.json", dict(task_id="F01", run_id=str(i), status=status,
                                                 adapter="codex" if i < 3 else "patch"))
            (root / "interrupted").mkdir()
            result = summary(root)
            self.assertIn("codex: PASS 1/3 (33.3%), FAIL 1, ERROR 1", result)
            self.assertIn("patch: PASS 1/1", result)
            self.assertIn("записи: 1", result)

    def test_diagnostics_do_not_repeat_maven_log(self):
        with TemporaryDirectory() as tmp:
            log = Path(tmp) / "build.log"
            log.write_text("Could not transfer private-marker")
            self.assertIn("Maven Central", build_problem(log))
            self.assertNotIn("private-marker", build_problem(log))
            log.write_text("COMPILATION ERROR")
            self.assertIn("скомпилировать", build_problem(log))
