import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runner import isolation, source
from runner.contracts import ROOT, load_task


def done(status=0, data=b""):
    return subprocess.CompletedProcess([], status, stdout=data, stderr=b"")


def tar_entries(payload):
    with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
        return archive.getnames()


def simulated_cid(args):
    if args[0] == "run":
        cid = ("b" if "-i" in args else "a") * 64
        Path(args[args.index("--cidfile") + 1]).write_text(cid)


class DockerCommandTest(unittest.TestCase):
    def test_no_docker(self):
        with patch("subprocess.run", side_effect=FileNotFoundError), self.assertRaises(RuntimeError):
            isolation._docker("info")


class ContainerBoundaryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.workspace = self.root / "app"
        (self.workspace / "src").mkdir(parents=True)
        for path in ["src/Main.java", "openapi.yaml", "pom.xml", ".env", "answer.patch"]:
            (self.workspace / path).write_text("{}", encoding="utf-8")
        self.output = self.root / "logs"
        mock = patch.object(isolation, "_docker", return_value=done())
        self.addCleanup(mock.stop)
        self.docker = mock.start()

    def run_candidate(self):
        return isolation.evaluate("image-id", self.workspace, self.output, load_task()["limits"])

    def test_bad_archive_rejected_before_build(self):
        with self.assertRaises(RuntimeError):
            isolation.prepare(self.workspace / "pom.xml")
        self.docker.assert_not_called()

    def test_disjoint_filesystems_and_bounded_resources(self):
        def fake(*args, **kwargs):
            simulated_cid(args)
            if args[0] == "run" and "-i" in args:
                return done(data=json.dumps([{"id": "test"}]).encode())
            return done()

        self.docker.side_effect = fake
        self.assertEqual(self.run_candidate(), [{"id": "test"}])
        calls = self.docker.call_args_list
        app, checker = [c.args for c in calls if c.args[0] == "run"]
        self.assertEqual(app[app.index("--network") + 1], "none")
        self.assertEqual(checker[checker.index("--network") + 1], "container:" + app[2])
        for container in (app, checker):
            self.assertIn("--read-only", container)
            self.assertIn("--user=10001:10001", container)
            self.assertIn("--cap-drop=ALL", container)
            self.assertIn("--security-opt=no-new-privileges", container)
            self.assertFalse({"--mount", "--volume", "-v", "--privileged"}.intersection(container))
            for flag in ("--cpus=", "--memory=", "--pids-limit=", "--tmpfs="):
                self.assertTrue(any(x.startswith(flag) for x in container))
        sources, grader = [tar_entries(c.kwargs["data"]) for c in calls if "data" in c.kwargs]
        self.assertCountEqual(sources, ["src/Main.java", "openapi.yaml"])
        self.assertCountEqual(grader, ["openapi.yaml", "grade.py", "graders/filter.py",
                                       "graders/__init__.py"])
        removed = [c.args[-1] for c in calls if c.args[0] == "rm"]
        self.assertEqual(removed, ["b" * 64, "a" * 64])

    def test_failed_creation_does_not_remove_by_name(self):
        self.docker.side_effect = RuntimeError("could not create container")
        with self.assertRaises(RuntimeError):
            self.run_candidate()
        self.assertEqual(self.docker.call_count, 1)

    def test_interruption_removes_both_containers(self):
        def interrupt(*args, **kwargs):
            simulated_cid(args)
            if args[0] == "run" and "-i" in args:
                raise KeyboardInterrupt
            return done()

        self.docker.side_effect = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_candidate()
        names = [c.args[2] for c in self.docker.call_args_list if c.args[0] == "run"]
        removed = [c.args[-1] for c in self.docker.call_args_list if c.args[0] == "rm"]
        self.assertEqual(len(names), 2)
        self.assertEqual(removed, ["b" * 64, "a" * 64])

    def test_compile_failure_is_a_candidate_error(self):
        self.docker.side_effect = [done(), done(20), done(data=b"compile error"), done()]
        with self.assertRaises(isolation.CandidateError):
            self.run_candidate()
        self.assertEqual((self.output / "build.log").read_bytes(), b"compile error")


@unittest.skipUnless(os.environ.get("F01_DOCKER_TESTS") == "1", "Включите F01_DOCKER_TESTS=1")
class DockerIntegrationTest(unittest.TestCase):
    def test_timeout_and_fresh_attempts(self):
        archive = source.snapshot(source.lock(), ROOT / ".cache")
        image = isolation.prepare(archive)
        self.assertEqual(isolation.prepare(archive), image)
        limits = load_task()["limits"]
        # Смотрим только на собственный контейнер, даже при параллельных запусках.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "app"
            source.unpack(archive, project)
            with patch.object(isolation, "_docker", wraps=isolation._docker) as calls:
                with self.assertRaises(TimeoutError):
                    isolation.evaluate(image, project, Path(tmp) / "timeout",
                                       dict(limits, build_seconds=1))
                name = next(c.args[2] for c in calls.call_args_list if c.args[0] == "run")
            ids = subprocess.check_output(
                ["docker", "ps", "-aq", "--filter", "name=" + name], text=True)
            self.assertEqual(ids.strip(), "")

        for variant, failures in (("correct", []), ("wrong-order", ["order"])):
            with tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp) / "app"
                source.unpack(archive, project)
                patch_file = ROOT / "fixtures" / "F01" / (variant + ".patch")
                subprocess.run(["git", "apply", str(patch_file)], cwd=project, check=True)
                checks = isolation.evaluate(image, project, Path(tmp) / "logs", limits)
                self.assertEqual(len(checks), 17)
                self.assertEqual([row["id"] for row in checks if not row["passed"]], failures)
