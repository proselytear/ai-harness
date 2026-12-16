"""Воспроизведение отказа, правка стартового решения и независимая приёмка."""

import difflib
import hashlib
import json
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from adapters.codex import patch_from_edits, sources
from graders.repair import IDS
from . import isolation, regression
from .contracts import ROOT, REQUIRED_CHECKS, load_repair, load_task, read, write
from .feedback import feedback
from .policy import Rejected, apply_patch, check_bytes
from .source import digest, unpack

MAIN = "src/main/java/org/example/taskboard/"
TEST = "src/test/java/org/example/taskboard/"
HOLDOUT = {"D01": "title_roundtrip", "B01": "retry", "R01": "ordered", "F01": "filtered"}
TREES = ("wrong", "correct", "candidate")


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def fixture(task, name):
    return ROOT / "fixtures" / task / load_repair(task)[name]


def test_path(task):
    return TEST + load_repair(task)["test"]


def allowed(task):
    files = {"D01": ["TaskController"], "B01": ["TaskBoard", "TaskController"],
             "R01": ["TaskOrder", "TaskBoard"], "F01": ["TaskController", "TaskBoard"]}
    paths = [MAIN + f + ".java" for f in files[task]]
    if task in ("B01", "F01"):
        paths.append("openapi.yaml")
    spec = load_repair(task)
    if spec["allowed_paths"] != [*paths, TEST + spec["test"]]:
        raise ValueError("Разрешённые пути задания расходятся с правилами стенда")
    return spec["allowed_paths"]


def assignment(task):
    spec = load_repair(task)
    extra = (" Приёмка не пройдена. Работайте с приложенным решением. "
             "Напишите один новый тестовый класс в пакете org.example.taskboard в файле "
             + spec["test"] + ". Унаследуйте TaskApiTestSupport. "
             "Проверьте поведение через HTTP. Не изменяйте существующие тесты. "
             "Правьте только файлы из allowed_paths.")
    return dict(id=task, version=spec["version"], brief=spec["brief"] + extra, allowed_paths=allowed(task))


def start_tree(archive, dest, task, name="wrong"):
    unpack(archive, dest)
    apply_patch(dest, fixture(task, name).read_bytes())
    return sources(dest)


def failures(task, suites):
    expected = {"original": REQUIRED_CHECKS[task], **IDS[task]}
    if set(expected) != set(suites):
        raise isolation.Incomplete("Отсутствует набор проверок")
    result = {}
    for key, ids in expected.items():
        rows = suites[key]
        if (tuple(r["id"] for r in rows) != ids
                or any(type(r["passed"]) is not bool for r in rows)):
            raise isolation.Incomplete("Неполный набор проверок " + key)
        result[key] = [r["id"] for r in rows if not r["passed"]]
    return result


def confirm(task, results):
    reason = load_repair(task)["reason"]
    expected = dict(original=[reason], diagnostic=["diagnostic"], holdout=[HOLDOUT[task]])
    if (failures(task, results["wrong"]) != expected
            or any(failures(task, results["correct"]).values())):
        raise ValueError(f"{task} не воспроизводит ожидаемые исходы. Запуск остановлен.")
    return feedback(task, results["wrong"]["diagnostic"])


def calibrate(folder, plan, archive, task):
    path = folder / "calibration"
    path.mkdir(exist_ok=True)
    file = path / (task + ".json")
    if not file.exists():
        print(f"{task} · проверка стартового и эталонного решений", flush=True)
        started = time.monotonic()
        results = {}
        for name in ("wrong", "correct"):
            with tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp)
                state = start_tree(archive, project, task, name)
                if name == "wrong":
                    initial_hash = fingerprint(state)
                results[name] = isolation.evaluate_repair(
                    plan["image"], project, path / task / name, load_task(task)["limits"], task)
        confirm(task, results)
        write(file, dict(task=task, plan=fingerprint(plan), start_sha256=initial_hash,
                         results=results, duration_ms=round((time.monotonic() - started) * 1000)))
    item = read(file)
    if item["plan"] != fingerprint(plan) or item["task"] != task:
        raise ValueError("Калибровка относится к другому плану")
    return item["start_sha256"], confirm(task, item["results"])


def full_diff(original, final):
    # Каждый файл сравниваем с исходным приложением, в том числе добавленный TaskOrder.
    lines = []
    for key, value in sorted(final.items()):
        if original.get(key) == value:
            continue
        if not value.endswith("\n"):
            raise Rejected("invalid_patch", "Сохраните перевод строки в конце файла")
        lines.extend(difflib.unified_diff(
            original.get(key, "").splitlines(keepends=True), value.splitlines(keepends=True),
            fromfile=("a/" + key if key in original else "/dev/null"), tofile="b/" + key))
    diff = "".join(lines).encode()
    check_bytes(diff)
    return diff


def validate_tree(task, start, final):
    changed = {key for key in start.keys() | final.keys() if start.get(key) != final.get(key)}
    if changed - set(allowed(task)) or start.keys() - final.keys():
        raise Rejected("policy", "Изменены защищённые файлы или тесты стартового решения")
    if not changed:
        raise Rejected("empty", "Не найдено изменений относительно стартового решения")
    return sorted(changed)


def materialize(archive, task, base, output, answer=None, complete=None):
    """Проверить изменения относительно старта и применение полного патча с нуля."""
    wrong, candidate = base / "wrong", base / "candidate"
    start = start_tree(archive, wrong, task)
    unpack(archive, candidate)
    original = sources(candidate)
    if complete is None:
        delta = patch_from_edits(start, answer)
        draft = base / "draft"
        shutil.copytree(wrong, draft)
        apply_patch(draft, delta)
        final = sources(draft)
        validate_tree(task, start, final)
        complete = full_diff(original, final)
    apply_patch(candidate, complete)
    replayed = sources(candidate)
    paths = validate_tree(task, start, replayed)
    if answer is not None and replayed != final:
        raise ValueError("Повторное применение не совпало с ответом")
    delta = full_diff(start, replayed)
    (output / "change.diff").write_bytes(delta)
    (output / "patch.diff").write_bytes(complete)
    return dict(files=paths, start_sha256=fingerprint(start), final_sha256=fingerprint(replayed),
                patch_sha256=digest(output / "patch.diff"), change_sha256=digest(output / "change.diff"))


def evidence(probes):
    if not probes:
        return "missing"
    if set(probes) != set(TREES):
        raise ValueError("Нужны три результата теста")
    outcomes = [probes[k]["outcome"] for k in TREES]
    if set(outcomes) & {"timeout", "error"}:
        return "error"
    tests = [probes[k]["tests"] for k in TREES]
    if not tests[0] or not tests[0] == tests[1] == tests[2]:
        return "invalid"
    if outcomes == ["pass", "pass", "pass"]:
        return "weak"
    if outcomes == ["assertion", "pass", "pass"] and probes["wrong"].get("failed"):
        return "verified"
    return "invalid"


def decision(task, results, probes):
    failed = failures(task, results)
    behavior = "FAIL" if any(failed.values()) else "PASS"
    grade = evidence(probes)
    if grade == "error":
        reason = "timeout" if any(p["outcome"] == "timeout" for p in probes.values()) else "environment"
        return dict(status="ERROR", reason=reason, behavior=behavior, regression=grade)
    if behavior == "FAIL":
        reason = next(key for key in ("diagnostic", "holdout", "original") if failed[key])
    else:
        reason = "ok" if grade == "verified" else grade
    return dict(behavior=behavior, regression=grade, reason=reason,
                status="PASS" if reason == "ok" else "FAIL")


def evaluate(archive, plan, record, output, answer=None, complete=None):
    task = record["task_id"]
    limits = load_task(task)["limits"]
    image = plan["image"]
    with tempfile.TemporaryDirectory(prefix="repair-") as directory:
        base = Path(directory)
        record.update(materialize(archive, task, base, output, answer, complete))
        try:
            suites = isolation.evaluate_repair(image, base / "candidate", output / "api", limits, task)
        except isolation.CandidateError:
            record.update(behavior="FAIL", status="FAIL", reason="build")
            return
        failures(task, suites)
        probes = {}
        test = test_path(task)
        if (base / "candidate" / test).is_file():
            start_tree(archive, base / "correct", task, "correct")
            for name in ("wrong", "correct"):
                shutil.copyfile(base / "candidate" / test, base / name / test)

            def check(name):
                return regression.probe(image, base / name, output / "tests" / name, limits, task)

            with ThreadPoolExecutor(max_workers=2) as pool:
                probes = dict(zip(TREES, pool.map(check, TREES)))
        record.update(suites=suites, probes=probes, **decision(task, suites, probes))
