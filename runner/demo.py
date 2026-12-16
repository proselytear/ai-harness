"""Калибровка внешних проверок на трёх известных вариантах F01."""

import subprocess
import tempfile
import uuid
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from xml.etree.ElementTree import ParseError

from graders.filter import evaluate

from .application import running
from .contracts import ROOT, validate, write
from .source import digest

# Манифест не зависит от того, какие проверки решил выполнить grader.
REQUIRED = (
    "clean", "create", "list", "filter", "order", "open", "empty",
    "unknown", "blank", "duplicate", "extra", "mixed", "unchanged",
    "read", "update", "in_progress", "openapi",
)
FAILURES = {
    "baseline": ["filter", "order", "open", "empty", "in_progress", "openapi"],
    "correct": [],
    "wrong-order": ["order"],
}
PATCHES = {"baseline": None, "correct": ROOT / "fixtures/F01/correct.patch",
           "wrong-order": ROOT / "fixtures/F01/wrong-order.patch"}


def verdict(run_id, candidate, checks, error=None, required=REQUIRED):
    failures = [row["id"] for row in checks if not row["passed"]]
    if error:
        status, reason = "ERROR", error
    elif tuple(row["id"] for row in checks) != required:
        status, reason = "ERROR", "incomplete"
    elif failures:
        status, reason = "FAIL", failures[0]
    else:
        status, reason = "PASS", "ok"
    return validate("verdict", dict(schema_version=1, run_id=run_id, candidate=candidate,
                                    status=status, reason=reason, checks=checks))


def calibrated(results):
    if [v["candidate"] for v in results] != list(FAILURES):
        return False
    if len({v["run_id"] for v in results}) != 1:
        return False
    for result in results:
        name = result["candidate"]
        checks = result["checks"]
        if result != verdict(result["run_id"], name, checks) or result["status"] == "ERROR":
            return False
        if [row["id"] for row in checks if not row["passed"]] != FAILURES[name]:
            return False
        if name == "baseline" and any(row["actual"] != "HTTP 400" for row in checks
                                      if row["id"] in {"filter", "open", "empty", "in_progress"}):
            return False
    return True


def run_info(run_id, task, spec):
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    return validate("run", {
        "schema_version": 1, "run_id": run_id, "task_id": task["id"],
        "task_version": task["version"], "grader_version": task["grader_version"],
        "app_commit": spec["commit"], "archive_sha256": spec["sha256"],
        "harness_commit": sha.stdout.strip() if sha.returncode == 0 else "unversioned",
        "mode": "fixtures",
        "candidates": [{"name": name, "patch_sha256": digest(path) if path else "none"}
                       for name, path in PATCHES.items()],
    })


def report(info, results, passed):
    lines = ["# F01. Фильтр задач", "",
             "Прогон подготовленных вариантов без обращения к модели.", "",
             f"Приложение `{info['app_commit']}`. Проверки {info['grader_version']}.", "",
             "| Вариант | Ожидалось | Получено | Пройдено |",
             "| --- | --- | --- | ---: |"]
    for row in results:
        expected = FAILURES[row["candidate"]]
        expected = "FAIL / " + expected[0] if expected else "PASS / ok"
        count = sum(item["passed"] for item in row["checks"])
        lines.append(f"| {row['candidate']} | {expected} | {row['status']} / {row['reason']} "
                     f"| {count} из {len(REQUIRED)} |")
    lines.extend(["", "Все исходы совпали." if passed else "Калибровка не прошла.", "",
                  "Строка `filter` сравнивает состав выборки. В `order` виден порядок ответа сервера.", ""])
    for row in results:
        lines.extend([f"## {row['candidate']}", ""])
        if row["status"] == "ERROR":
            lines.extend(["Неполный прогон. Проверьте локальные журналы сборки и запуска.", ""])
        lines.extend(["| Проверка | Итог | Ожидалось | Получено |", "| --- | --- | --- | --- |"])
        for check in row["checks"]:
            status = "PASS" if check["passed"] else "**FAIL**"
            lines.append(f"| {check['id']} | {status} | {check['expected']} | {check['actual']} |")
        lines.append("")
    return "\n".join(lines)


def demo(task, spec, archive, destination):
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:8]
    directory = destination / run_id
    directory.mkdir(parents=True)
    info = run_info(run_id, task, spec)
    write(directory / "run.json", info)
    print(f"F01 · {run_id} · три подготовленных варианта, без модели", flush=True)
    results = []
    for name, patch in PATCHES.items():
        out = directory / name
        out.mkdir()
        print(f"{name}: сборка и проверка", flush=True)
        try:
            with tempfile.TemporaryDirectory(prefix="f01-") as tmp:
                workspace = Path(tmp)
                with running(archive, patch, workspace, out, task["limits"]) as url:
                    result = verdict(run_id, name, evaluate(url, workspace / "openapi.yaml"))
        except (OSError, RuntimeError, HTTPException, subprocess.SubprocessError, ParseError) as exc:
            print(f"{name}: {exc}", flush=True)
            result = verdict(run_id, name, [], error="environment")
        results.append(result)
        write(out / "verdict.json", result)
        print(f"{name}: {result['status']} / {result['reason']}", flush=True)

    passed = calibrated(results)
    write(directory / "summary.json", {"calibrated": passed, "results": results})
    (directory / "report.md").write_text(report(info, results, passed), encoding="utf-8")
    print(f"Отчёт: {directory / 'report.md'}")
    return passed
