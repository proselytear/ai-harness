import tempfile
import unittest
from itertools import product
from pathlib import Path

from reports.repair import compare
from runner.contracts import read, write


def series(tasks=("D01",), repeat=1, mode="codex"):
    variants = ["signal", "example"]
    plan = dict(schema_version=2, experiment="repair", mode=mode, tasks=list(tasks),
                repeat=repeat, variants=variants, app_commit="a" * 40, harness_commit="b" * 40,
                profile_hashes={"developer": "c" * 64}, model="chosen" if mode == "codex" else None)
    rows = []
    for task, i, variant in product(tasks, range(1, repeat + 1), variants):
        rows.append(dict(slot=len(rows) + 1, task=task, round=i, variant=variant, run=None, review=None))
    return plan, rows


def attempt(status="PASS", **kwargs):
    run = dict(status=status, reason="ok", behavior="PASS", regression="verified", actual_model="chosen")
    if status == "FAIL":
        run.update(reason="weak", regression="weak")
    if status == "ERROR":
        run.update(reason="timeout", behavior="UNKNOWN", regression="unknown")
    run.update(kwargs)
    return run


class RepairReportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.public = self.folder / "public"

    def render(self, plan, rows):
        compare(self.folder, plan, rows)
        self.report = (self.public / "report.md").read_text(encoding="utf-8")
        return read(self.public / "comparison.json")

    def test_four_pairs_and_manual_revision_do_not_change_first_results(self):
        plan, rows = series(repeat=4)
        for row, outcome in zip(rows, ("PASS", "FAIL", "FAIL", "PASS", "PASS", "PASS", "PASS", "ERROR")):
            row["run"] = attempt(outcome)
        # Второй и четвёртый повторы выполняются в обратном порядке.
        before = self.render(plan, [rows[i] for i in [0, 1, 3, 2, 4, 5, 7, 6]])
        a, b = before["groups"]
        self.assertEqual((a["passed"], a["planned"], b["passed"], b["planned"]), (3, 4, 2, 4))
        self.assertEqual((b["completed"], b["errors"], b["timeouts"]), (3, 1, 1))
        pair, = before["pairs"]
        self.assertEqual([pair[k] for k in ("both_pass", "left_only", "right_only", "both_fail")], [1, 1, 1, 0])
        self.assertEqual((pair["comparable"], pair["unresolved"]), (3, 1))
        self.assertIsNone(b["review"]["minutes"])
        rows[0]["review"] = dict(kind="accepted", added=0, removed=0, minutes=0)
        rows[1]["review"] = dict(kind="revised", added=8, removed=2, minutes=3)
        rows[2]["review"] = dict(kind="returned", added=0, removed=0, minutes=4)
        after = self.render(plan, rows)
        self.assertEqual(after["pairs"], before["pairs"])
        self.assertEqual([g["passed"] for g in after["groups"]], [3, 2])
        self.assertEqual(after["groups"][1]["review"], dict(reviewed=1, accepted=0, returned=0, revised=1,
                                                             added=8, removed=2, minutes=3))
        self.assertEqual(after["groups"][0]["review"]["returned"], 1)

    def test_model_disagreement_even_if_both_return_same_unrequested_model(self):
        plan, rows = series(repeat=4)
        for row, actual in zip(rows, ("chosen", "other", "other", "other", None, "chosen", None, None)):
            row["run"] = attempt(actual_model=actual)
        result = self.render(plan, rows)
        pair, = result["pairs"]
        self.assertEqual((pair["mismatched"], pair["unresolved"], pair["incomplete"]), (2, 2, 0))
        self.assertEqual((pair["both_pass"], pair["comparable"], pair["unconfirmed"]), (2, 2, 2))
        self.assertEqual([g["passed"] for g in result["groups"]], [4, 4])
        self.assertIn("только запрошенная модель", self.report)

    def test_behavior_and_test_outcomes_independent(self):
        plan, rows = series(repeat=5, mode="fixtures")
        for row, outcome in zip(rows[::2], ("weak", "invalid", "verified", "missing", "error")):
            row["run"] = attempt("ERROR" if outcome == "error" else "FAIL", regression=outcome,
                                 behavior="FAIL" if outcome == "verified" else "PASS")
        rows[1]["run"] = attempt("ERROR", reason="cancelled")
        rows[3]["run"] = attempt("FAIL")
        result = self.render(plan, rows)
        a, b = result["groups"]
        self.assertEqual([a[k] for k in ("passed", "behavior_passed", "verified", "weak", "invalid",
                                        "test_missing", "test_errors")], [0, 4, 1, 1, 1, 1, 1])
        self.assertEqual((b["missing"], b["interrupted"], b["errors"]), (3, 1, 1))
        self.assertEqual((result["pairs"][0]["both_fail"], result["pairs"][0]["incomplete"]), (1, 4))

    def test_partial_fix_requires_success_on_diagnostic_example(self):
        plan, rows = series(repeat=3)
        for row, shown in zip(rows[::2], (True, False)):
            row["run"] = attempt("FAIL", behavior="FAIL", regression="verified", suites={
                "diagnostic": [dict(passed=shown, actual="PRIVATE-TEXT")],
                "holdout": [dict(passed=True), dict(passed=False)],
            })
        rows[4]["run"] = attempt("ERROR")
        result = self.render(plan, rows)
        group = result["groups"][0]
        self.assertEqual((group["diagnostic_passed"], group["holdout_failed"], group["partial"]), (1, 2, 1))
        self.assertEqual(result["calibration_ms"], dict(sum=None, n=0))
        self.assertNotIn("PRIVATE-TEXT", str(result) + self.report)

    def test_calibration_and_unknown_data_have_separate_denominators(self):
        plan, rows = series(tasks=("D01", "R01"), repeat=2)
        (self.folder / "calibration").mkdir()
        write(self.folder / "calibration/D01.json", dict(duration_ms=300))
        write(self.folder / "calibration/F01.json", dict(duration_ms=789))
        rows[0]["run"] = attempt(duration_ms=8, agent_ms=1, checks_ms=6, input_tokens=0, cost_usd=0.1)
        rows[2]["run"] = attempt(duration_ms=11, agent_ms=2, input_tokens=37, cost_usd=0.2)
        result = self.render(plan, rows)
        self.assertEqual(result["calibration_ms"], dict(sum=300, n=1))
        group = result["groups"][0]
        self.assertEqual(group["duration_ms"], dict(median=9.5, n=2))
        self.assertEqual(group["agent_ms"], dict(median=1.5, n=2))
        self.assertEqual(group["checks_ms"], dict(median=6, n=1))
        self.assertEqual(group["input_tokens"], dict(sum=37, n=2))
        self.assertEqual(group["cost_usd"], dict(sum="0.3", n=2))
        self.assertEqual(result["groups"][1]["cost_usd"], dict(sum=None, n=0))
        self.assertEqual(result["groups"][2]["duration_ms"], dict(median=None, n=0))
        self.assertIn("нет данных (0/2)", self.report)

    def test_public_allowlist_and_local_links(self):
        plan, rows = series()
        secret = "LOCAL-MARKER"
        plan.update(model=secret, notes=secret)
        plan["profile_hashes"][secret] = secret
        rows[0]["run"] = attempt(actual_model=secret, checks=[dict(actual=secret)], reason=secret,
                                 prompt=secret, run_id="001-D01-signal", files=[secret])
        rows[0]["review"] = dict(kind="accepted", minutes=0, added=0, removed=0, reason=secret)
        rows[1]["run"] = attempt(actual_model=secret, run_id="../../forbidden")
        self.render(plan, rows)
        self.assertEqual({p.name for p in self.public.iterdir()}, {"comparison.json", "report.md"})
        for path in self.public.iterdir():
            data = path.read_text(encoding="utf-8")
            self.assertNotIn(secret, data)
            self.assertNotIn("attempts/", data)
        local = (self.folder / "report.md").read_text(encoding="utf-8")
        self.assertIn("attempts/001-D01-signal/report.md", local)
        self.assertIn(secret, local)
        self.assertNotIn("../", local)

    def test_untrusted_fields_and_incomplete_schedule_are_rejected(self):
        plan, rows = series()
        for overrides in (dict(status="other"), dict(input_tokens=-1), dict(cost_usd=float("nan")),
                          dict(checks_ms=True), dict(behavior="FAIL"), dict(regression="weak")):
            rows[0]["run"] = attempt(**overrides)
            with self.assertRaises(ValueError):
                self.render(plan, rows)
        rows[0]["run"] = attempt()
        for change in (dict(tasks=["../unknown"]), dict(repeat=0), dict(variants=["signal", "other"]),
                       dict(app_commit="invalid"), dict(profile_hashes={"developer": "unknown"})):
            with self.assertRaises(ValueError):
                self.render(dict(plan, **change), rows)
        for broken in (rows[:1], rows + rows, [dict(rows[0], round=3), rows[1]]):
            with self.assertRaises(ValueError):
                self.render(plan, broken)
        self.assertFalse(self.public.exists())
