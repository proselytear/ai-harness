import tempfile
import unittest
from itertools import product
from pathlib import Path

from reports.comparison import compare
from runner.contracts import read


def series(tasks=("D01",), variants=("developer", "guided"), repeat=1):
    fixtures = variants[0] == "correct"
    plan = dict(mode="fixtures" if fixtures else "codex", tasks=list(tasks), variants=list(variants),
                repeat=repeat, model=None, app_commit="a" * 40, harness_commit="b" * 40,
                profile_hashes={} if fixtures else {v: "c" * 64 for v in variants})
    rows = []
    for task, i, variant in product(tasks, range(1, repeat + 1), variants):
        rows.append(dict(slot=len(rows) + 1, task=task, variant=variant, round=i, run=None, review=None))
    return plan, rows


class ComparisonTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.public = self.folder / "public"

    def render(self, plan, rows):
        compare(self.folder, plan, rows)
        self.report = (self.public / "report.md").read_text(encoding="utf-8")
        return read(self.public / "comparison.json")

    def test_rounds_match_by_number_even_when_execution_order_changes(self):
        plan, rows = series(repeat=6)
        for row, status in zip(rows, ("PASS", "PASS", "FAIL", "PASS", "PASS", "FAIL",
                                      "FAIL", "FAIL", "PASS", "ERROR", "PASS", None)):
            if status:
                row["run"] = dict(status=status)
        data = self.render(plan, rows[1::2] + rows[::2][::-1])
        self.assertEqual(data["pairs"], [dict(task="D01", left="developer", right="guided",
                                               both_pass=1, left_only=1, right_only=1,
                                               both_fail=1, unresolved=2)])
        group = data["groups"][1]
        self.assertEqual([group[k] for k in ("planned", "passed", "failed", "errors", "missing")],
                         [6, 2, 2, 1, 1])
        self.assertIn("| D01 | guided | 2/6 | 2 | 1 | 1 |", self.report)

    def test_no_aggregation_across_tasks_or_profiles(self):
        plan, rows = series(tasks=("F01", "B01"), variants=("developer", "guided", "focused"))
        for i, row in enumerate(rows):
            row["run"] = dict(status="PASS", input_tokens=i)
        data = self.render(plan, rows)
        self.assertEqual([g["input_tokens"]["sum"] for g in data["groups"]], list(range(6)))
        self.assertEqual(len(data["pairs"]), 6)
        self.assertEqual({(p["task"], p["right"]) for p in data["pairs"]},
                         set(product(plan["tasks"], ["guided", "focused"])))

    def test_medians_and_totals_have_independent_denominators(self):
        plan, rows = series(variants=("guided",), repeat=4)
        rows[0]["run"] = dict(status="FAIL", duration_ms=4, agent_ms=1,
                              cost_usd=0.1, input_tokens=100, output_tokens=0)
        rows[1]["run"] = dict(status="PASS", duration_ms=5, agent_ms=2, cost_usd=0.2, input_tokens=15)
        rows[2]["run"] = dict(status="ERROR", duration_ms=300, cost_usd=None)
        result = self.render(plan, rows)
        self.assertEqual(result["pairs"], [])
        group = result["groups"][0]
        self.assertEqual(group["duration_ms"], dict(median=5, n=3))
        self.assertEqual(group["agent_ms"], dict(median=1.5, n=2))
        self.assertEqual(group["cost_usd"], dict(sum="0.3", n=2))
        self.assertEqual(group["input_tokens"], dict(sum=115, n=2))
        self.assertEqual(group["output_tokens"], dict(sum=0, n=1))
        self.assertIn("| 1,5 (2/4) | 115 (2/4) | 0 (1/4) | 0.3 (2/4) |", self.report)

    def test_revisions_do_not_change_first_verdict_or_invent_zero_effort(self):
        plan, rows = series(tasks=("R01",), variants=("correct", "wrong"), repeat=2)
        rows[0]["run"] = dict(status="PASS")
        rows[1]["run"] = dict(status="FAIL")
        initial = self.render(plan, rows)
        self.assertIsNone(initial["groups"][0]["review"]["added"])
        self.assertNotIn("Работа агента", self.report)
        rows[0]["review"] = dict(kind="accepted", added=0, removed=0, minutes=0)
        rows[1]["review"] = dict(kind="revised", added=2, removed=3, minutes=5)
        reviewed = self.render(plan, rows)
        good, bad = reviewed["groups"]
        self.assertEqual(reviewed["pairs"], initial["pairs"])
        self.assertEqual(bad["failed"], 1)
        self.assertEqual(good["review"], dict(reviewed=1, accepted=1, revised=0, added=0, removed=0, minutes=0))
        self.assertEqual(bad["review"], dict(reviewed=1, accepted=0, revised=1, added=2, removed=3, minutes=5))
        self.assertIn("| R01 | wrong | 1/2 | 0 | 1 | 2 | 3 | 5 |", self.report)
        local = (self.folder / "report.md").read_text(encoding="utf-8")
        self.assertIn("| 2 | R01 | wrong | 1 | FAIL | +2 / -3, 5 мин |", local)

    def test_local_drilldown_only_and_public_allowlist(self):
        plan, rows = series()
        secret = "PRIVATE-MARKER"
        plan.update(model=secret, notes=secret)
        plan["profile_hashes"][secret] = secret
        rows[0]["run"] = dict(status="PASS", run_id=secret, checks=[dict(actual=secret)], cost_usd=0)
        rows[0]["review"] = dict(kind="accepted", added=0, removed=0, minutes=1, patch=secret)
        rows[1]["run"] = dict(status="ERROR", run_id="../../private", reason=secret)
        first, second = self.render(plan, rows)["groups"]
        self.assertEqual(first["cost_usd"], dict(sum="0", n=1))
        self.assertEqual(second["cost_usd"], dict(sum=None, n=0))
        self.assertIn("нет данных (0/1)", self.report)
        self.assertEqual({p.name for p in self.public.iterdir()}, {"comparison.json", "report.md"})
        for p in self.public.iterdir():
            self.assertNotIn(secret, p.read_text(encoding="utf-8"))
        local = (self.folder / "report.md").read_text(encoding="utf-8")
        self.assertIn("[PASS](attempts/PRIVATE-MARKER/report.html)", local)
        self.assertNotIn("../../", local)

    def test_invalid_export_fields_are_rejected_before_publication(self):
        plan, rows = series()
        for key, value in (("cost_usd", float("nan")), ("cost_usd", float("inf")), ("input_tokens", True),
                           ("output_tokens", -1), ("agent_ms", "x"), ("cost_usd", -1), ("status", "x")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                rows[0]["run"] = {"status": "PASS", key: value}
                self.render(plan, rows)
        rows[0]["run"] = dict(status="PASS")
        rows[0]["review"] = dict(kind="accepted", added=0, removed=0, minutes="x")
        with self.assertRaises(ValueError):
            self.render(plan, rows)
        rows[0]["review"] = None
        for change in (dict(tasks=["x"]), dict(variants=["x"]), dict(app_commit="x"), dict(repeat=True),
                       dict(profile_hashes={"developer": "x", "guided": "a" * 64})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.render(dict(plan, **change), rows)
        for incomplete in (rows[:1], rows + rows, [dict(rows[0], round=2), rows[1]]):
            with self.assertRaises(ValueError):
                self.render(plan, incomplete)
        self.assertFalse(self.public.exists())
