import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from graders import filter as grader


class FilterTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "openapi.yaml"
        self.parameter = {
            "in": "query", "name": "status", "required": False,
            "schema": {"type": "string", "enum": ["OPEN", "IN_PROGRESS", "DONE"]},
        }
        self.operation = {"parameters": [self.parameter], "responses": {"200": {}, "400": {}}}
        self.write_spec()

        # Непоследовательные ID не дают проверке принять номер строки за ID.
        self.a, self.b, self.c, self.d = [
            {**fields, "id": number}
            for fields, number in zip(grader.SEED, [11, 24, 37, 45])
        ]
        self.board = [self.b, self.c, self.d, self.a]
        self.updated = {**self.b, "status": "IN_PROGRESS"}
        self.data = {
            "": (200, self.board),
            "?status=DONE": (200, [self.c, self.d, self.a]),
            "?status=OPEN": (200, [self.b]),
            "?status=IN_PROGRESS": (200, []),
            "/24": (200, self.b),
        }
        self.clean = True

    def write_spec(self):
        spec = {"paths": {"/api/tasks": {"get": self.operation}}}
        self.path.write_text(json.dumps(spec), encoding="utf-8")

    def reply(self, base_url, method="GET", suffix="", payload=None):
        if self.clean:
            self.clean = False
            return 200, []
        if method == "POST":
            return 201, next(row for row in self.board if row["title"] == payload["title"])
        if method == "PATCH":
            self.assertEqual((suffix, payload), ("/24/status", {"status": "IN_PROGRESS"}))
            if self.data["?status=IN_PROGRESS"][0] == 200:
                self.data["?status=IN_PROGRESS"] = (200, [self.updated])
            return 200, self.updated
        return self.data.get(suffix, (400, None))

    def run_checks(self):
        with patch.object(grader, "_request", side_effect=self.reply):
            checks = grader.evaluate("http://127.0.0.1", self.path)
        self.assertEqual(tuple(row["id"] for row in checks), grader.CHECK_IDS)
        self.assertTrue(all(type(row["passed"]) is bool for row in checks))
        return {row["id"]: row for row in checks if not row["passed"]}

    def test_passing_contract_with_shuffled_inserts(self):
        with patch.object(grader, "SEED", tuple(reversed(grader.SEED))):
            self.assertEqual(self.run_checks(), {})

    def test_original_app_rejects_all_parameters(self):
        for key in ("?status=DONE", "?status=OPEN", "?status=IN_PROGRESS"):
            self.data[key] = (400, None)
        self.operation.pop("parameters")
        self.write_spec()
        self.assertEqual(list(self.run_checks()),
                         ["filter", "order", "open", "empty", "in_progress", "openapi"])

    def test_correct_members_but_wrong_order(self):
        self.data["?status=DONE"] = (200, [self.a, self.c, self.d])
        failed = self.run_checks()
        self.assertEqual(list(failed), ["order"])
        self.assertIn("[37, 45, 11]", failed["order"]["expected"])
        self.assertIn("[11, 37, 45]", failed["order"]["actual"])

    def test_wrong_tie_breaker(self):
        self.data["?status=DONE"] = (200, [self.d, self.c, self.a])
        self.assertEqual(list(self.run_checks()), ["order"])

    def test_duplicate_record_fails_membership(self):
        self.data["?status=DONE"] = (200, [self.c, self.c, self.a])
        self.assertIn("filter", self.run_checks())

    def test_non_json_or_unexpected_body_is_not_copied_into_report(self):
        self.data["?status=DONE"] = (200, "TEST_MARKER")
        failed = self.run_checks()
        self.assertIn("filter", failed)
        self.assertNotIn("TEST_MARKER", json.dumps(failed))

    def test_empty_status_duplicate_and_extra_queries_are_separate(self):
        for query in ("?status=", "?status=DONE&status=OPEN", "?extra=1",
                      "?status=DONE&extra=1", "?status=ARCHIVED"):
            self.data[query] = (200, [])
        self.assertEqual(list(self.run_checks()), ["unknown", "blank", "duplicate", "extra", "mixed"])

    def test_openapi_cannot_require_status(self):
        self.parameter["required"] = True
        self.write_spec()
        self.assertEqual(list(self.run_checks()), ["openapi"])

    def test_documented_statuses_must_cover_all_three(self):
        self.parameter["schema"]["enum"].remove("IN_PROGRESS")
        self.write_spec()
        self.assertEqual(list(self.run_checks()), ["openapi"])

    def test_dirty_workspace_is_not_modified(self):
        with patch.object(grader, "_request", return_value=(200, self.board)) as request:
            checks = grader.evaluate("http://127.0.0.1", self.path)
        request.assert_called_once()
        self.assertEqual(checks[0]["id"], "clean")
        self.assertFalse(checks[0]["passed"])

    def test_timeout_remains_an_infrastructure_error(self):
        with patch.object(grader, "_request", side_effect=TimeoutError()):
            with self.assertRaises(TimeoutError):
                grader.evaluate("http://127.0.0.1", self.path)
