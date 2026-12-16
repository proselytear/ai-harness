import io
import tarfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from runner import demo
from runner.contracts import assignment, load_task, read, validate
from runner.source import lock, snapshot, unpack


def controls():
    return [
        demo.verdict("trial", name, [
            dict(id=key, passed=key not in failures, expected="HTTP 200",
                 actual="HTTP 400" if key in failures else "HTTP 200")
            for key in demo.REQUIRED
        ]) for name, failures in demo.FAILURES.items()
    ]


class ContractTest(unittest.TestCase):
    def test_assignment_excludes_control_data(self):
        task = load_task()
        self.assertEqual(set(assignment(task)), {"id", "version", "brief", "allowed_paths"})

    def test_bad_version_and_missing_fields(self):
        for version in (2, True, "1"):
            with self.assertRaises(ValueError):
                validate("task", dict(load_task(), schema_version=version))
        info = demo.run_info("trial", load_task(), lock())
        del info["app_commit"]
        with self.assertRaisesRegex(ValueError, "app_commit"):
            validate("run", info)

    def test_non_boolean_verdict(self):
        record = controls()[0]
        record["checks"][0]["passed"] = 1
        with self.assertRaises(ValueError):
            validate("verdict", record)

    def test_reject_modified_cache(self):
        with TemporaryDirectory() as tmp:
            spec = lock()
            path = Path(tmp) / (spec["sha256"] + ".tar")
            path.write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "архив"):
                snapshot(spec, Path(tmp))

    def test_reject_unsafe_archive_member(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "source.tar"
            with tarfile.open(path, "w") as archive:
                archive.addfile(tarfile.TarInfo("../outside"))
            with self.assertRaises(ValueError):
                unpack(path, Path(tmp) / "copy")


class CalibrationTest(unittest.TestCase):
    def test_known_results(self):
        self.assertTrue(demo.calibrated(controls()))

    def test_skipped_check_never_counts_as_success(self):
        for index in range(3):
            results = controls()
            results[index]["checks"].pop(demo.REQUIRED.index("order"))
            self.assertFalse(demo.calibrated(results))

    def test_passing_everything_is_a_failure(self):
        results = controls()
        results[2] = demo.verdict("trial", "wrong-order", results[1]["checks"])
        self.assertFalse(demo.calibrated(results))

    def test_baseline_server_error_is_not_an_expected_rejection(self):
        results = controls()
        results[0]["checks"][3]["actual"] = "HTTP 500"
        self.assertFalse(demo.calibrated(results))

    def test_mixed_runs_and_missing_candidates(self):
        results = controls()
        self.assertFalse(demo.calibrated(results[:2]))
        results[-1]["run_id"] = "other"
        self.assertFalse(demo.calibrated(results))

    def test_environment_error_keeps_evidence_and_removes_workspaces(self):
        workspaces = []

        def fail(archive, patch_file, directory, output, limits):
            workspaces.append(directory)
            raise TimeoutError()

        with TemporaryDirectory() as tmp, patch.object(demo, "running", fail), redirect_stdout(io.StringIO()):
            target = Path(tmp)
            for _ in range(2):
                self.assertFalse(demo.demo(load_task(), lock(), None, target))
            self.assertEqual(len(list(target.iterdir())), 2)
            for directory in target.iterdir():
                self.assertTrue((directory / "report.md").is_file())
                results = read(directory / "summary.json")["results"]
                self.assertEqual([row["status"] for row in results], ["ERROR"] * 3)
        self.assertEqual(len(set(workspaces)), 6)
        self.assertTrue(all(not path.exists() for path in workspaces))
