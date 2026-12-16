"""План и журнал парных попыток. Одна позиция плана допускает один запуск."""

import fcntl
import json
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path

from adapters.base import FixtureAdapter
from adapters.codex import CodexAdapter, PROFILES, profile_path
from reports.comparison import compare
from .attempts import run
from . import isolation
from .contracts import ROOT, TITLES, REQUIRED_CHECKS, load_task, read, write
from .demo import verdict
from .source import digest, lock, snapshot
from .review import checked_review

CONTROLS = {"D01": "edges", "R01": "tie_ids", "B01": "repeat_done", "F01": "order"}
SERIES = Path("runs/series")


def folder_for(name):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", name):
        raise ValueError("Для имени серии используйте латиницу, цифры, дефис или подчёркивание")
    return SERIES / name


def make_plan(tasks, repeat, mode, profiles=None, model=None):
    if not tasks or len(set(tasks)) != len(tasks) or any(t not in TITLES for t in tasks):
        raise ValueError("Выберите неповторяющиеся задания")
    if type(repeat) is not int or not 1 <= repeat <= 30:
        raise ValueError("Число повторов от 1 до 30")
    if mode == "codex":
        variants = list(PROFILES) if profiles is None else profiles
        if not variants or any(v not in PROFILES for v in variants) or len(set(variants)) != len(variants):
            raise ValueError("Проверьте список профилей")
        if model is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}", model):
            raise ValueError("Проверьте идентификатор модели")
    elif mode == "fixtures" and profiles is None and model is None:
        variants = ["correct", "wrong"]
    else:
        raise ValueError("Профили и модель применимы только к --codex")
    spec = lock()
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    versions = {}
    for task_id in tasks:
        task = load_task(task_id)
        versions[task_id] = {key: task[key] for key in ("version", "grader_version")}
    hashes = {v: digest(profile_path(v)) for v in variants} if mode == "codex" else {}
    return dict(schema_version=1, mode=mode, tasks=tasks, variants=variants, repeat=repeat,
                model=model, app_commit=spec["commit"], archive_sha256=spec["sha256"],
                harness_commit=commit, profile_hashes=hashes, versions=versions)


def schedule(plan):
    # Каждый профиль по очереди идёт первым. Ни одна попытка не получает предыдущий ответ.
    rows = []
    variants = plan["variants"]
    for i in range(plan["repeat"]):
        offset = i % len(variants)
        for task in plan["tasks"]:
            for variant in variants[offset:] + variants[:offset]:
                rows.append(dict(slot=len(rows) + 1, task=task, variant=variant, round=i + 1))
    return rows


def run_id(row):
    return f"{row['slot']:03d}-{row['task']}-{row['variant']}"


def _check_version(plan):
    if plan.get("experiment") == "repair":
        from .repair_series import repair_plan
        current = repair_plan(plan["tasks"], plan["repeat"], plan["mode"], plan["model"])
    else:
        current = make_plan(plan["tasks"], plan["repeat"], plan["mode"],
                            plan["variants"] if plan["mode"] == "codex" else None, plan["model"])
    current["image"] = plan["image"]
    if plan["mode"] == "codex":
        current["cli_version"] = plan["cli_version"]
    if plan != current:
        raise ValueError("Версии изменились. Вернитесь к исходному коммиту или начните новую серию.")
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        raise ValueError("Для серии нужна чистая копия стенда. Сохраните изменения отдельно.")


def _environment(plan):
    # Загрузка зависимостей и сборка базового образа не входят во время первого варианта.
    env = {"image": isolation.prepare(snapshot(lock(), ROOT / ".cache"))}
    if plan["mode"] == "codex":
        info = {}
        profile = "developer" if plan.get("experiment") == "repair" else plan["variants"][0]
        CodexAdapter(plan["model"], profile).preflight(info)
        env["cli_version"] = info["cli_version"]
    return env


def _check_run(plan, row, run, path):
    task, variant = row["task"], row["variant"]
    expected = dict(task_id=task, run_id=run_id(row), harness_dirty=False,
                    adapter="fixture" if plan["mode"] == "fixtures" else "codex",
                    task_version=plan["versions"][task]["version"],
                    grader_version=plan["versions"][task]["grader_version"])
    for key in ("app_commit", "archive_sha256", "harness_commit"):
        expected[key] = plan[key]
    if plan["mode"] == "codex":
        expected.update(profile_sha256=plan["profile_hashes"][variant],
                        profile_id=variant, model=plan["model"] or "cli-default")
    elif run.get("patch_sha256") is not None:
        expected["patch_sha256"] = digest(FixtureAdapter(variant, task).path)
    if any(run.get(key) != value for key, value in expected.items()):
        raise ValueError(f"Попытка {row['slot']} не соответствует плану")
    if run["status"] in ("PASS", "FAIL") and not run.get("patch_sha256"):
        raise ValueError("Нет проверенного патча")
    for key in ("image", "cli_version"):
        if (key in run and run[key] != plan.get(key)) or (run["status"] != "ERROR" and key in plan and key not in run):
            raise ValueError("Другая версия CLI или образа")
    if run.get("patch_sha256") is not None and digest(path / "patch.diff") != run["patch_sha256"]:
        raise ValueError("После проверки изменён патч")
    if run["status"] in ("PASS", "FAIL") and run["reason"] != "build":
        actual = verdict(run["run_id"], run["adapter"], run["checks"], required=REQUIRED_CHECKS[task])
        if (run["status"], run["reason"]) != (actual["status"], actual["reason"]):
            raise ValueError("Итог не совпадает с проверками")
    elif (run["status"], run["reason"]) != ("FAIL", "build") and run["status"] != "ERROR":
        raise ValueError("Неверный исход попытки")


def load_rows(folder, plan):
    if plan.get("experiment") == "repair":
        from .repair_series import load_repair_rows
        return load_repair_rows(folder, plan)
    rows = schedule(plan)
    actual = {p.name for p in (folder / "attempts").glob("*") if p.is_dir()}
    if actual - {run_id(row) for row in rows}:
        raise ValueError("В серии есть попытки вне плана")
    for row in rows:
        path = folder / "attempts" / run_id(row)
        row.update(run=None, review=None)
        if (path / "run.json").is_file():
            record = read(path / "run.json")
            _check_run(plan, row, record, path)
            row["run"] = record
            if (path / "review.json").is_file():
                row["review"] = checked_review(path, record)
    return rows


@contextmanager
def locked(folder):
    with (folder / "plan.json").open("rb") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Эта серия уже выполняется") from exc
        if digest(folder / "plan.json") != read(folder / "plan.sha256.json")["sha256"]:
            raise ValueError("После начала серии изменён план")
        plan = json.load(stream)
        _check_version(plan)
        yield plan


def budget(plan, codex, max_calls, dry_run=False):
    paid = plan["mode"] == "codex"
    count = len(schedule(plan))
    if paid != codex or (not paid and max_calls is not None):
        raise ValueError("Для обращения к модели требуются --codex и --max-calls")
    print(f"Попыток по плану {count}. Вызовов модели не более {count if paid else 0}.")
    if paid and not dry_run and (max_calls is None or max_calls < count):
        raise ValueError(f"План требует лимита --max-calls не меньше {count}. Вызовов не было.")


def start(args):
    folder = folder_for(args.name)
    mode = "codex" if args.codex else "fixtures"
    if getattr(args, "experiment", None) == "repair":
        from .repair_series import repair_plan
        if args.profiles:
            raise ValueError("В опыте repair обе группы используют профиль developer")
        plan = repair_plan(args.tasks, args.repeat, mode, args.model)
    else:
        plan = make_plan(args.tasks, args.repeat, mode, args.profiles, args.model)
    budget(plan, args.codex, args.max_calls, args.dry_run)
    if args.dry_run:
        for row in schedule(plan):
            print(f"{run_id(row)} · повтор {row['round']}")
        return 0
    if folder.exists():
        raise ValueError("Имя занято. Используйте resume или укажите другое имя серии.")
    plan.update(_environment(plan))
    _check_version(plan)
    folder.mkdir(mode=0o700, parents=True)
    write(folder / "plan.json", plan)
    write(folder / "plan.sha256.json", {"sha256": digest(folder / "plan.json")})
    return execute(folder, args.codex, args.max_calls, new=True)


def execute(folder, codex=False, max_calls=None, new=False, checks_only=False):
    with locked(folder) as plan:
        if plan.get("experiment") == "repair":
            from .repair_series import execute_repair
            if checks_only:
                if codex or max_calls is not None:
                    raise ValueError("Локальная проверка не допускает вызовов модели")
            elif not new:
                budget(plan, codex, max_calls)
            return execute_repair(folder, plan, new, checks_only)
        if checks_only:
            raise ValueError("--checks-only относится к эксперименту repair")
        if not new:
            budget(plan, codex, max_calls)
        rows = load_rows(folder, plan)
        compare(folder, plan, rows)
        pending = [row for row in rows if not (folder / "attempts" / run_id(row)).exists()]
        if pending and not new and any(plan[k] != v for k, v in _environment(plan).items()):
            raise ValueError("Версия CLI или образ изменились. Начните новую серию.")
        for row in pending:
            key = run_id(row)
            path = folder / "attempts" / key
            # Даже после аварийного завершения не расходуем бюджет одной позиции повторно.
            if path.exists():
                continue
            _check_version(plan)
            task, variant = row["task"], row["variant"]
            adapter = CodexAdapter(plan["model"], variant) if codex else FixtureAdapter(variant, task)
            run(adapter, load_task(task), folder / "attempts", run_id=key, environment=plan)
            record = read(path / "run.json")
            _check_run(plan, row, record, path)
            row["run"] = record
            compare(folder, plan, rows)
            if record["reason"] in ("cancelled", "environment", "auth", "adapter"):
                break
        rows = load_rows(folder, plan)
        compare(folder, plan, rows)
        print(f"Отчёт: {folder / 'report.md'}")
        if any(not r["run"] or r["run"]["status"] == "ERROR" for r in rows):
            return 2
        if not codex:
            for r in rows:
                failures = [c["id"] for c in r["run"]["checks"] if not c["passed"]]
                correct = r["variant"] == "correct"
                if (r["run"]["status"] != ("PASS" if correct else "FAIL")
                        or failures != ([] if correct else [CONTROLS[r["task"]]])):
                    return 1
        return 0
