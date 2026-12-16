import tempfile
import unittest
from pathlib import Path

from graders.filter import CHECK_IDS
from reports.export import public_record, write_reports
from reports.text import LABELS, REASONS, markdown
from runner.contracts import ROOT, read, validate


def sample():
    record = read(ROOT / "examples/F01/wrong-order.json")
    record.update(
        schema_version=2, task_id="F01", task_version="1.0", grader_version="1.0",
        app_commit="a" * 40, harness_commit="b" * 40, adapter="codex",
        profile_version="1.0", profile_sha256="c" * 64, patch_sha256="d" * 64,
        files=["openapi.yaml"], duration_ms=2300, agent_ms=1190, checks_ms=880,
        input_tokens=93, output_tokens=42, cost_usd=None,
    )
    return record


class ExportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)

    def test_public_files_use_allowlist_including_nested_fields(self):
        markers = ("reviewer@example.invalid", "/tmp/local-only", "TEST_SECRET_625")
        secret = " ".join(markers)
        record = sample()
        record.update(run_id=secret, app_commit=secret, logs=secret, files=[secret])
        record["checks"][0].update(expected=secret, actual=secret, debug=secret)
        write_reports(self.directory, record, secret.encode())
        public = self.directory / "public"
        self.assertEqual({p.name for p in public.iterdir()}, {"run.json", "report.md"})
        for path in public.iterdir():
            for marker in markers:
                self.assertNotIn(marker, path.read_text(encoding="utf-8"))
        data = validate("public-run", read(public / "run.json"))
        self.assertEqual(data["files_changed"], 1)
        self.assertEqual(data["checks"][0], {"id": "clean", "passed": True})
        self.assertNotIn("cost_usd", data)
        self.assertNotIn("patch_sha256", data)
        self.assertNotIn("files", data)
        self.assertIn("order", markdown(data))

    def test_reject_untrusted_field_content_before_writing(self):
        for key in ("task_id", "task_version", "grader_version", "adapter", "profile_version",
                    "status", "reason", "duration_ms", "input_tokens"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                write_reports(self.directory, dict(sample(), **{key: "DO_NOT_EXPORT"}), b"")
        for key in ("id", "passed"):
            record = sample()
            record["checks"][0][key] = "DO_NOT_EXPORT"
            with self.assertRaises(ValueError):
                write_reports(self.directory, record, b"")
        self.assertFalse((self.directory / "public").exists())

    def test_schema_rejects_extra_fields_and_invalid_numbers(self):
        public = public_record(sample())
        for fields in ({"diff": "code"}, {"cost_usd": "unknown"}, {"agent_ms": -1},
                       {"duration_ms": True}, {"cost_usd": "NaN"}):
            with self.assertRaises(ValueError):
                validate("public-run", dict(public, **fields))
        public["checks"][1]["actual"] = "human input"
        with self.assertRaises(ValueError):
            validate("public-run", public)

    def test_local_html_contains_inert_diff_and_local_warning(self):
        record = sample()
        record["checks"][0]["actual"] = '<img src="local">'
        record["run_id"] = "</dd><script>alert(1)</script>"
        write_reports(self.directory, record, b"+<script>alert(2)</script>\n-code\n+\xff")
        html = (self.directory / "report.html").read_text(encoding="utf-8")
        self.assertIn("Локальный отчёт", html)
        self.assertIn("default-src 'none'", html)
        self.assertIn("+&lt;script&gt;alert(2)&lt;/script&gt;", html)
        self.assertIn("&lt;img", html)
        self.assertNotIn("<script", html)
        self.assertNotIn("<img", html)
        self.assertIn("HTTP 200, ID [3, 4, 1]", html)

    def test_missing_price_and_usage_are_not_zero(self):
        self.assertEqual(public_record(dict(sample(), profile_version="1.1"))["profile_version"], "1.1")
        record = dict(sample(), input_tokens=0, output_tokens=None, agent_ms=None)
        result = public_record(record)
        self.assertNotIn("agent_ms", result)
        self.assertNotIn("output_tokens", result)
        self.assertEqual(result["input_tokens"], 0)
        self.assertIn("нет данных", markdown(result))
        self.assertEqual(public_record(dict(record, cost_usd=0))["cost_usd"], "0")
        self.assertEqual(public_record(dict(record, cost_usd=1e-7))["cost_usd"], "0.0000001")

    def test_all_outcomes_and_sources(self):
        self.assertEqual(set(CHECK_IDS), set(LABELS))
        for adapter in ("fixture", "patch", "codex"):
            for reason in sorted(set(CHECK_IDS) | set(REASONS)):
                with self.subTest(adapter=adapter, reason=reason):
                    record = dict(sample(), adapter=adapter, reason=reason)
                    if reason == "ok":
                        record["status"] = "PASS"
                    elif reason not in CHECK_IDS:
                        record.update(status="ERROR", checks=[])
                    for row in record["checks"]:
                        row["passed"] = row["id"] != reason
                    folder = self.directory / f"{adapter}-{reason}"
                    folder.mkdir()
                    write_reports(folder, record, b"")
                    self.assertEqual(read(folder / "public/run.json")["reason"], reason)

    def test_distinguishes_empty_patch_and_empty_query_result(self):
        record = dict(sample(), reason="empty")
        self.assertIn("Пустая выборка", markdown(public_record(record)))
        record.update(status="ERROR", checks=[], files=[])
        self.assertIn("не вернул изменений", markdown(public_record(record)))
