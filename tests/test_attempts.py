import io
import json
import os
import tarfile
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from adapters.base import FixtureAdapter, PatchAdapter
from adapters.codex import CodexAdapter, patch_from_edits
from runner import attempts
from runner.contracts import load_task, read
from runner.demo import REQUIRED
from runner.policy import MAX_PATCH, Rejected, apply_patch

CHANGE = b"--- a/openapi.yaml\n+++ b/openapi.yaml\n@@ -1 +1 @@\n-{}\n+{\"example\": 1}\n"


class PolicyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "openapi.yaml").write_text("{}\n")
        (self.root / "pom.xml").write_text("{}\n")

    def test_patch_rejected_as_a_whole(self):
        with self.assertRaises(Rejected) as caught:
            apply_patch(self.root, CHANGE + CHANGE.replace(b"openapi.yaml", b"pom.xml"))
        self.assertEqual(caught.exception.reason, "policy")
        self.assertEqual((self.root / "openapi.yaml").read_text(), "{}\n")

    def test_regular_files_only(self):
        new = b"diff --git a/x b/x\nnew file mode 120000\n--- /dev/null\n+++ b/x\n@@ -0,0 +1 @@\n+link\n"
        with self.assertRaises(Rejected):
            apply_patch(self.root, new.replace(b"/x", b"/src/main/java/Test.java"))
        self.assertFalse((self.root / "src").exists())

    def test_only_java_and_spec(self):
        for name in (b"graders/filter.py", b".github/workflows/test.yml", b"src/main/java/x.sh",
                     b"src/test/resources/pom.xml", b"../outside.java"):
            with self.subTest(name=name), self.assertRaises(Rejected):
                diff = b"--- /dev/null\n+++ b/" + name + b"\n@@ -0,0 +1 @@\n+text\n"
                apply_patch(self.root, diff)

    def test_new_java_and_edits(self):
        answer = {"status": "patch", "edits": [
            {"path": "openapi.yaml", "before": "{}", "after": '{"paths":{}}'},
            {"path": "src/test/java/Test.java", "before": "", "after": "class Test {}"},
        ]}
        data = patch_from_edits({"openapi.yaml": "{}\n"}, answer)
        self.assertEqual(apply_patch(self.root, data), ["openapi.yaml", "src/test/java/Test.java"])
        self.assertEqual((self.root / "src/test/java/Test.java").read_text(), "class Test {}\n")

    def test_empty_invalid_or_too_large(self):
        for data, reason in [(b"", "empty"), (b"x" * (MAX_PATCH + 1), "budget"),
                             (b"x\0x", "policy"), (b"not a diff", "invalid_patch")]:
            with self.subTest(reason=reason), self.assertRaises(Rejected) as exc:
                apply_patch(self.root, data)
            self.assertEqual(exc.exception.reason, reason)


class AttemptsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / "source.tar"
        self.task = load_task()
        with tarfile.open(self.archive, "w") as archive:
            item = tarfile.TarInfo("openapi.yaml")
            item.size = 3
            archive.addfile(item, io.BytesIO(b"{}\n"))
        self.path = self.root / "solution.patch"
        self.path.write_bytes(CHANGE)
        for target, result in (("runner.attempts.snapshot", self.archive),
                               ("runner.isolation.prepare", "image")):
            mock = patch(target, return_value=result)
            mock.start()
            self.addCleanup(mock.stop)
        self.dirs = []

    def execute(self, adapter, error=None):
        target = self.root / "attempts"
        def evaluate(image, workspace, output, limits, task_id):
            self.assertEqual(task_id, "F01")
            self.dirs.append(workspace)
            self.assertEqual(set(x.name for x in workspace.iterdir()), {"openapi.yaml"})
            self.assertEqual(read(workspace / "openapi.yaml"), {"example": 1})
            if error:
                raise error
            return [dict(id=k, passed=True, expected="yes", actual="yes") for k in REQUIRED]

        before = set(target.glob("*"))
        with patch("runner.isolation.evaluate", evaluate), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            code = attempts.run(adapter, self.task, target)
        output, = set(target.glob("*")) - before
        for name in ("public/run.json", "public/report.md", "report.html"):
            self.assertTrue((output / name).is_file())
        return code, read(output / "run.json")

    def test_equivalent_input(self):
        fixture = FixtureAdapter("correct")
        fixture.path = self.path
        a, b = [self.execute(adapter)[1] for adapter in (fixture, PatchAdapter(self.path))]
        for key in ("patch_sha256", "status", "reason", "checks", "files"):
            self.assertEqual(a[key], b[key])
        self.assertEqual(a["status"], "PASS")
        self.assertNotEqual(a["run_id"], b["run_id"])

    def test_abort_cleanup_and_restart(self):
        for error, code, reason in [(TimeoutError(), 2, "timeout"), (KeyboardInterrupt(), 2, "cancelled"),
                                    (RuntimeError(), 2, "environment"),
                                    (attempts.isolation.Incomplete(), 2, "incomplete"),
                                    (attempts.isolation.CandidateError(), 1, "build"),
                                    (None, 0, "ok")]:
            actual, result = self.execute(PatchAdapter(self.path), error)
            self.assertEqual((actual, result["reason"]), (code, reason))
        self.assertTrue(all(not p.exists() for p in self.dirs))
        self.assertEqual(len(set(self.dirs)), 6)

    def test_no_checker_on_forbidden_patch(self):
        self.path.write_bytes(b"--- /dev/null\n+++ b/graders/filter.py\n@@ -0,0 +1 @@\n+text\n")
        code, result = self.execute(PatchAdapter(self.path))
        self.assertEqual((code, result["reason"], self.dirs), (2, "policy", []))

    def test_codex_preflight(self):
        with patch("adapters.codex.shutil.which", return_value=None):
            self.assertEqual(self.execute(CodexAdapter())[1]["reason"], "auth")

    def test_timeout_preserves_received_usage(self):
        cli = self.root / "codex"
        cli.write_text("""#!/usr/bin/env python3
import sys, time
if sys.argv[1] == "exec":
    print('{"type":"turn.completed","usage":{"input_tokens":37}}', flush=True)
    time.sleep(20)
""")
        cli.chmod(0o700)
        with patch.dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"]):
            adapter = CodexAdapter()
            adapter.profile["timeout_seconds"] = 1
            code, result = self.execute(adapter)
        self.assertEqual((code, result["reason"], result["input_tokens"]), (2, "timeout", 37))
        self.assertEqual(self.dirs, [])

    def test_real_process_fake_cli(self):
        cli = self.root / "codex"
        program = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
if sys.argv[1] == "--version":
    print("fake-cli")
    sys.exit(0)
if sys.argv[1] == "login":
    sys.exit(0)
req = json.load(sys.stdin)
assert req["files"] == {"openapi.yaml": "{}\n"}
assert not Path(".git").exists()
assert not Path("graders").exists()
assert "MOCK_SECRET" not in os.environ
assert "read-only" in sys.argv and "--ephemeral" in sys.argv
assert "shell_tool" in sys.argv and "--ignore-user-config" in sys.argv
assert "correct.patch" not in str(req)
print(json.dumps({"type":"turn.completed","usage":{"input_tokens":23,"output_tokens":5}}))
response = Path(sys.argv[sys.argv.index("--output-last-message")+1])
response.write_text(json.dumps({"status":"patch","edits":[
    {"path":"openapi.yaml","before":"{}","after":'{"example": 1}'}]}))
'''
        cli.write_text(program)
        cli.chmod(0o700)
        with patch.dict(os.environ, PATH=str(self.root) + os.pathsep + os.environ["PATH"], MOCK_SECRET="private"):
            code, result = self.execute(CodexAdapter())
        self.assertEqual((code, result["invocations"]), (0, 1))
        self.assertEqual((result["input_tokens"], result["output_tokens"]), (23, 5))
        self.assertIsNone(result["cost_usd"])

    def test_unusable_edits(self):
        for response, reason in [
            ({"status": "refused"}, "refused"),
            ({"status": "patch", "edits": []}, "empty"),
            ({"status": "patch", "edits": [{"path":"openapi.yaml","before":"a","after":"b"}]},
             "invalid_patch"),
            ({"status": "patch", "edits": [{"path":"pom.xml","before":"","after":"b"}]}, "policy"),
        ]:
            with self.subTest(reason=reason), self.assertRaises(Rejected) as exc:
                patch_from_edits({"openapi.yaml":"aa"}, response)
            self.assertEqual(exc.exception.reason, reason)
