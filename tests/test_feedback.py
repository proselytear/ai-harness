"""Калибровка диагностики, непересечение запросов и дополнительные случаи."""

import json
import unittest
from unittest.mock import patch

from graders.repair import IDS, evaluate
from runner.contracts import ROOT, load_repair, read, validate
from runner.feedback import feedback
from tests.test_tasks import API


class RepairBoard(API):
    """Каждый вариант отвечает на те же HTTP-запросы к исходно пустой доске."""

    def __init__(self, task_id, variant):
        super().__init__()
        self.task_id, self.variant = task_id, variant
        self.requests = []

    def request(self, base_url, method="GET", suffix="", payload=None):
        task, variant = self.task_id, self.variant
        request = dict(method=method, path="/api/tasks" + suffix)
        if payload is not None:
            request["body"] = payload
        self.requests.append(request)

        if task == "D01" and method == "POST":
            title = payload["title"]
            if variant == "start":
                payload = dict(payload, title=title.strip())
            if variant == "partial":
                payload = dict(payload, title=title.replace("\n", " "))
        if task == "B01" and method == "PATCH":
            current = self.tasks[int(suffix.split("/")[1])]
            if current["status"] == payload["status"] == "DONE":
                if variant == "start":
                    return 409, {"error": "RAW_RESPONSE_MARKER"}
                if variant == "partial":
                    return 200, dict(current, title=current["title"].strip())
        if task == "F01" and suffix.startswith("?status="):
            _, rows = super().reply(base_url, "GET", "", None)
            state = suffix.split("=")[1]
            rows = [t for t in rows if t["status"] == state]
            if variant == "start" or (variant == "partial" and state != "DONE"):
                rows.sort(key=lambda t: t["id"])
            return 200, rows
        status, body = super().reply(base_url, method, suffix, payload)
        if task == "R01" and method == "GET":
            if variant == "start":
                body.sort(key=lambda t: (t["position"], str(t["id"])))
            if variant == "partial":
                body.sort(key=lambda t: (t["position"], str(t["id"]) if t["position"] == 0 else t["id"]))
        return status, body


class FeedbackTest(unittest.TestCase):
    def run_checks(self, task, variant, suite):
        api = RepairBoard(task, variant)
        with patch("graders.repair._request", api.request), patch("graders.board._request", api.request):
            checks = evaluate("http://127.0.0.1", task, suite)
        self.assertEqual(tuple(row["id"] for row in checks), IDS[task][suite])
        return checks, api.requests

    def test_exact_synthetic_steps_and_confirmed_outcome(self):
        for task in IDS:
            with self.subTest(task=task):
                checks, requests = self.run_checks(task, "start", "diagnostic")
                data = feedback(task, checks)
                self.assertEqual(data["requests"], requests)
                self.assertEqual(requests[0], {"method": "GET", "path": "/api/tasks"})
                self.assertNotEqual(data["expected"], data["actual"])
                self.assertEqual(set(data), {"requests", "expected", "actual"})
                self.assertNotIn("RAW_RESPONSE_MARKER", json.dumps(data))
                if task == "D01":
                    self.assertIn('" Книги "', data["expected"])
                    self.assertIn('"Книги"', data["actual"])
                checks, _ = self.run_checks(task, "correct", "diagnostic")
                self.assertTrue(checks[0]["passed"])
                with self.assertRaises(ValueError):
                    feedback(task, checks)

    def test_unexpected_and_tampered_results_are_rejected(self):
        checks, _ = self.run_checks("D01", "start", "diagnostic")
        for key, value in (("actual", "RAW_RESPONSE_MARKER"), ("id", "other"), ("passed", 0),
                           ("message", "untrusted"), ("expected", "extra")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                feedback("D01", [dict(checks[0], **{key: value})])
        for rows in ([], checks + checks, None):
            with self.assertRaises(ValueError):
                feedback("D01", rows)
        with self.assertRaises(ValueError):
            feedback("F01", checks)

    def test_no_raw_output_or_accidental_acceptance(self):
        for body in ({"title": "RAW_RESPONSE_MARKER"}, dict(id=True, title="Книги", position=5, status="OPEN")):
            with patch("graders.repair._request", side_effect=[(200, []), (201, body)]):
                checks = evaluate("http://127.0.0.1", "D01", "diagnostic")
            self.assertNotIn("RAW_RESPONSE_MARKER", json.dumps(checks))
            with self.assertRaises(ValueError):
                feedback("D01", checks)

    def test_dirty_board_stops_before_writes(self):
        with patch("graders.repair._request", return_value=(200, [{}])) as request:
            with self.assertRaises(ValueError):
                feedback("B01", evaluate("http://127.0.0.1", "B01", "diagnostic"))
            request.assert_called_once()
            with self.assertRaises(ValueError):
                evaluate("http://127.0.0.1", "B01", "holdout")
            self.assertEqual(request.call_count, 2)

    def test_passing_diagnostic_is_not_enough(self):
        for task, refusal in (("D01", "title_roundtrip"), ("B01", "retry"),
                              ("F01", "filtered"), ("R01", "ordered")):
            with self.subTest(task=task):
                initial, _ = self.run_checks(task, "start", "holdout")
                self.assertEqual([r["id"] for r in initial if not r["passed"]], [refusal])
                shown, _ = self.run_checks(task, "partial", "diagnostic")
                self.assertTrue(shown[0]["passed"])
                checks, hidden = self.run_checks(task, "partial", "holdout")
                self.assertEqual([r["id"] for r in checks if not r["passed"]], [refusal])
                checks, _ = self.run_checks(task, "correct", "holdout")
                self.assertTrue(all(c["passed"] for c in checks))
                example = feedback(task, self.run_checks(task, "start", "diagnostic")[0])
                brief = load_repair(task)["brief"]
                marker = hidden[1]["body"]["title"]
                for prompt in ({"brief": brief}, {"brief": brief, "example": example}):
                    self.assertNotIn(json.dumps(marker), json.dumps(prompt))

    def test_control_responses_target_one_new_class_per_task(self):
        for task in IDS:
            spec = load_repair(task)
            tests = []
            for name in ("correct", "partial"):
                item = read(ROOT / "fixtures" / task / "repair" / (name + ".json"))
                answer = validate("edits", item)
                self.assertEqual(answer["status"], "patch")
                test, = [e for e in answer["edits"] if e["path"].startswith("src/test/")]
                self.assertEqual(test["before"], "")
                self.assertEqual(test["path"], "src/test/java/org/example/taskboard/" + spec["test"])
                tests.append(test["after"])
            self.assertEqual(tests[0], tests[1])
