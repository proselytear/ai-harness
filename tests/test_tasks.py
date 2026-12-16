import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from graders import b01, d01, r01


class API:
    """Модель ответов доски. Для каждого теста меняется ровно одно поведение."""

    def __init__(self):
        self.tasks = {}

    def reply(self, base_url, method, suffix, payload):
        if method == "POST":
            title = payload.get("title")
            if not isinstance(title, str) or not title.strip():
                return 400, None
            number = len(self.tasks) + 1
            self.tasks[number] = dict(payload, id=number)
            return 201, self.tasks[number]
        if suffix.startswith("?"):
            return 400, None
        if not suffix:
            return 200, sorted(self.tasks.values(), key=lambda row: (row["position"], row["id"]))
        if not suffix.split("/")[1].isdigit():
            return 400, None
        task = self.tasks.get(int(suffix.split("/")[1]))
        if method == "GET":
            return (200, task) if task else (404, None)
        status = payload.get("status")
        if status not in ("OPEN", "IN_PROGRESS", "DONE"):
            return 400, None
        if not task:
            return 404, None
        if task["status"] == "DONE" and status != "DONE":
            return 409, None
        task["status"] = status
        return 200, task


class TaskTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "openapi.yaml"
        self.responses = {code: {"description": code} for code in ("200", "400", "404", "409")}
        self.spec = {"paths": {"/api/tasks/{id}/status": {"patch": {"responses": self.responses}}}}

    def failures(self, grader, adjust=None):
        self.path.write_text(json.dumps(self.spec), encoding="utf-8")
        api = API()

        def request(url, method, suffix, payload):
            status, body = api.reply(url, method, suffix, payload)
            if adjust:
                return adjust(method, suffix, status, body, api.tasks)
            return status, body

        with patch("graders.board._request", side_effect=request):
            checks = grader.evaluate("http://127.0.0.1", self.path)
        self.assertEqual(tuple(row["id"] for row in checks), grader.CHECK_IDS)
        self.assertTrue(all(type(row["passed"]) is bool for row in checks))
        return {row["id"]: row for row in checks if not row["passed"]}

    def test_correct_contract(self):
        for grader in (d01, b01, r01):
            with self.subTest(grader=grader):
                self.assertEqual(self.failures(grader), {})

    def test_whitespace_is_checked_on_read_as_well_as_creation(self):
        def strip_on_read(method, suffix, status, body, tasks):
            if method == "GET" and suffix == "/2":
                return 200, dict(body, title=body["title"].strip())
            return status, body

        result = self.failures(d01, strip_on_read)
        self.assertEqual(list(result), ["edges"])
        self.assertIn("GET", result["edges"]["actual"])

    def test_error_response_cannot_hide_a_write(self):
        def hidden_write(method, suffix, status, body, tasks):
            if method == "POST" and status == 400:
                tasks[100] = dict(id=100, title="TEST_MARKER", position=3, status="DONE")
            return status, body

        failed = self.failures(d01, hidden_write)
        self.assertIn("no_write", failed)
        self.assertNotIn("TEST_MARKER", json.dumps(failed))

    def test_conflict_on_idempotent_request(self):
        finished = set()

        def no_repeats(method, suffix, status, body, tasks):
            if method == "PATCH" and status == 200 and body["status"] == "DONE":
                if body["id"] in finished:
                    return 409, None
                finished.add(body["id"])
            return status, body

        self.assertEqual(list(self.failures(b01, no_repeats)), ["repeat_done"])

    def test_conflict_must_not_mutate_task(self):
        def write_before_conflict(method, suffix, status, body, tasks):
            if status == 409:
                tasks[1]["status"] = "OPEN"
            return status, body

        self.assertEqual(list(self.failures(b01, write_before_conflict)), ["after_conflict"])

    def test_openapi_description_or_local_reference(self):
        self.responses["409"] = {"$ref": "#/components/responses/Conflict"}
        self.assertEqual(list(self.failures(b01)), ["conflict_doc"])
        self.spec["components"] = {"responses": {"Conflict": {"description": "Конфликт"}}}
        self.assertEqual(self.failures(b01), {})
        self.responses["409"] = {"description": " "}
        self.assertEqual(list(self.failures(b01)), ["conflict_doc"])
        self.responses["409"] = {"description": "Конфликт"}
        del self.responses["404"]
        self.assertEqual(list(self.failures(b01)), ["conflict_doc"])

    def test_id_must_be_sorted_as_number(self):
        def as_text(method, suffix, status, body, tasks):
            if isinstance(body, list):
                body.sort(key=lambda task: (task["position"], str(task["id"])))
            return status, body

        result = self.failures(r01, as_text)
        self.assertEqual(list(result), ["tie_ids"])
        self.assertIn("[3, 10, 2", result["tie_ids"]["actual"])

    def test_different_fields_with_identical_order(self):
        def numeric_boolean(method, suffix, status, body, tasks):
            if isinstance(body, list) and body:
                body[0] = dict(body[0], position=False)
            return status, body

        self.assertEqual(list(self.failures(r01, numeric_boolean)), ["bounds", "after_change", "tie_ids"])

    def test_dirty_board_stops_mutations(self):
        for grader in (d01, b01, r01):
            with patch("graders.board._request", return_value=(200, [{}])) as request:
                checks = grader.evaluate("http://127.0.0.1", self.path)
                self.assertFalse(checks[0]["passed"])
                request.assert_called_once()
