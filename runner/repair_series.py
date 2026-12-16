"""Парный опыт. Два сохранённых ответа предшествуют приёмке каждого повтора."""

import hashlib
import json
import signal
import subprocess
import tempfile
import uuid
from pathlib import Path

from adapters.codex import CodexAdapter, profile_path, usage
from reports.comparison import compare
from . import isolation, repair, series
from .attempts import _interrupt, measure
from .contracts import ROOT, load_repair, read, validate, write
from .policy import Rejected
from .source import digest, lock, snapshot

CASES = ("partial", "correct", "weak", "correct")
EXPECTED = {"partial": ("FAIL", "holdout", "verified"), "correct": ("PASS", "ok", "verified"),
            "weak": ("FAIL", "weak", "weak")}


def repair_plan(tasks, repeat, mode, model):
    if mode == "codex" and not model:
        raise ValueError("Для сравнения в repair укажите --model")
    plan = series.make_plan(tasks, repeat, mode, ["developer"] if mode == "codex" else None, model)
    plan.update(schema_version=2, experiment="repair", variants=["signal", "example"],
                profile_hashes={"developer": digest(profile_path("developer"))},
                protocol="1.0", order="alternate", calls_per_slot=int(mode == "codex"),
                call_limit=len(tasks) * repeat * 2 if mode == "codex" else 0,
                adapter_sha256=digest(ROOT / "adapters/codex.py"),
                checks_sha256=digest(ROOT / "graders/repair.py"))
    for task in tasks:
        repair.allowed(task)
        files = [ROOT / "tasks" / task / "repair.json", repair.fixture(task, "wrong"),
                 repair.fixture(task, "correct"), ROOT / "graders" / (
                     ("filter" if task == "F01" else task.lower()) + ".py")]
        if mode == "fixtures":
            files.extend(ROOT / "fixtures" / task / "repair" / (label + ".json")
                         for label in ("partial", "correct"))
        plan["versions"][task].update(repair=load_repair(task)["version"],
                                      hashes={str(f.relative_to(ROOT)): digest(f) for f in files})
    return plan


def control_case(row):
    # В каждом повторе позиции в паре уже переставлены функцией schedule.
    return CASES[2 * ((row["round"] - 1) % 2) + (row["slot"] - 1) % 2]


def control_answer(task, case):
    path = ROOT / "fixtures" / task / "repair"
    answer = read(path / ("partial.json" if case == "partial" else "correct.json"))
    if case == "weak":
        test, = [e for e in answer["edits"] if e["path"] == repair.test_path(task)]
        test["after"] = f"""package org.example.taskboard;

import org.junit.jupiter.api.Test;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

class {task}RegressionTest extends TaskApiTestSupport {{
    @Test
    void acceptsTitle() throws Exception {{
        create("{{\\\"title\\\":\\\" Книги \\\",\\\"position\\\":5,\\\"status\\\":\\\"OPEN\\\"}}")
                .andExpect(status().isCreated());
    }}
}}
"""
    return validate("edits", answer)


def prompts(adapter, task, files, example):
    brief = repair.assignment(task)
    plain = adapter.prompt(files, brief)
    detailed = adapter.prompt(files, brief, example)
    payload = json.loads(detailed)
    if payload.pop("example") != example or payload != json.loads(plain):
        raise ValueError("Изменились условия опыта")
    return {"signal": plain, "example": detailed}


def identity(plan, row):
    return dict(schema_version=2, experiment="repair", plan_sha256=repair.fingerprint(plan),
                run_id=series.run_id(row), task_id=row["task"], variant=row["variant"], round=row["round"],
                app_commit=plan["app_commit"], harness_commit=plan["harness_commit"], image=plan["image"],
                model=plan["model"], profile_sha256=plan["profile_hashes"]["developer"])


def submit(plan, row, archive, calibration, path):
    task = row["task"]
    start_hash, example = calibration
    adapter = CodexAdapter(plan["model"])
    with tempfile.TemporaryDirectory() as tmp:
        files = repair.start_tree(archive, Path(tmp), task)
    if repair.fingerprint(files) != start_hash:
        raise ValueError("Стартовая копия отличается от проверенной")
    prompt = prompts(adapter, task, files, example)[row["variant"]]
    record = dict(identity(plan, row), start_sha256=start_hash, adapter=plan["mode"],
                  status="ERROR", reason="interrupted", behavior="UNKNOWN", regression="unknown",
                  invocations=0, actual_model=None, agent_ms=None, checks_ms=None, duration_ms=0,
                  input_tokens=None, output_tokens=None, cost_usd=None, prompt_bytes=len(prompt),
                  prompt_sha256=hashlib.sha256(prompt).hexdigest())
    paid = plan["mode"] == "codex"
    if paid:
        adapter.preflight(record)
        if (record["cli_version"] != plan["cli_version"]
                or adapter.profile_digest != plan["profile_hashes"]["developer"]):
            raise ValueError("Изменились CLI или профиль")
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    (path / "start.diff").write_bytes(repair.fixture(task, "wrong").read_bytes())
    # Даже если процесс будет убит между вызовом и сохранением ответа, слот занят.
    write(path / "reserved.json", record)
    print(f"{record['run_id']} · получение ответа", flush=True)
    try:
        if paid:
            with measure(record, "agent_ms"):
                adapter.submit(files, prompt, path, record)
        else:
            record["case"] = control_case(row)
            write(path / "answer.json", control_answer(task, record["case"]))
        record["reason"] = "received"
    except Rejected as exc:
        record["reason"] = exc.reason
    except (TimeoutError, subprocess.TimeoutExpired):
        record["reason"] = "timeout"
    except (OSError, RuntimeError, subprocess.SubprocessError):
        record["reason"] = "environment"
    except KeyboardInterrupt:
        record["reason"] = "cancelled"
        raise
    finally:
        record["duration_ms"] = record["agent_ms"] or 0
        if (path / "answer.json").is_file():
            record["answer_sha256"] = digest(path / "answer.json")
        write(path / "submitted.json", record)


def submitted(plan, row, path):
    file = path / "submitted.json"
    if not file.exists():
        record = read(path / "reserved.json")
        if (path / "events.jsonl").exists():
            usage(path / "events.jsonl", record)
        if (path / "answer.json").is_file():
            record["answer_sha256"] = digest(path / "answer.json")
            record["reason"] = "received"
        else:
            record["reason"] = "cancelled"
        if plan["mode"] == "codex" and ("answer_sha256" in record
                or ((path / "events.jsonl").exists() and (path / "events.jsonl").stat().st_size)):
            record["invocations"] = 1
        write(file, record)
    record = read(file)
    verify_identity(record, plan, row, path)
    if "answer_sha256" in record and record["answer_sha256"] != digest(path / "answer.json"):
        raise ValueError("После вызова изменён сохранённый ответ")
    return record


def verify_identity(record, plan, row, path):
    if any(record.get(k) != v for k, v in identity(plan, row).items()):
        raise ValueError("Запись не соответствует плану")
    if digest(path / "start.diff") != digest(repair.fixture(row["task"], "wrong")):
        raise ValueError("Стартовый патч изменился")


def report_attempt(path, record):
    lines = [f"# {record['task_id']} · {record['variant']}", "",
             f"**{record['status']}** / `{record['reason']}`", "",
             f"Поведение API: {record['behavior']}. Регрессионный тест: {record['regression']}.", ""]
    if record.get("patch_sha256"):
        lines += ["[Старт](start.diff) · [Изменения](change.diff) · [Полный патч](patch.diff)", ""]
    if record.get("suites"):
        lines += ["| Набор | Пройдено | Отказы |", "| --- | ---: | --- |"]
        for suite, checks in record["suites"].items():
            failed = [r["id"] for r in checks if not r["passed"]]
            lines.append(f"| {suite} | {len(checks)-len(failed)}/{len(checks)} | {', '.join(failed) or 'нет'} |")
    if record.get("probes"):
        lines += ["", "| Реализация | Результат | Тестов | Журнал |", "| --- | --- | ---: | --- |"]
        for name, result in record["probes"].items():
            log = f"[сборка](tests/{name}/build.log)" if (path / "tests" / name / "build.log").exists() else ""
            lines.append(f"| {name} | {result['outcome']} | {len(result['tests'])} | {log} |")
    lines += ["", "Подробные результаты находятся в [локальной записи](run.json)."]
    (path / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def grade(archive, plan, row, path):
    record = submitted(plan, row, path)
    if record.get("answer_sha256"):
        try:
            with measure(record, "checks_ms"):
                try:
                    answer = validate("edits", read(path / "answer.json"))
                except ValueError as exc:
                    raise Rejected("adapter", "Неизвестный формат ответа") from exc
                repair.evaluate(archive, plan, record, path, answer=answer)
        except Rejected as exc:
            record.update(status="FAIL", reason=exc.reason)
        except (TimeoutError, subprocess.TimeoutExpired):
            record.update(status="ERROR", reason="timeout")
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            print(f"Проверка прервана: {exc}", flush=True)
            record.update(status="ERROR", reason="environment")
    elif record["reason"] in ("empty", "policy", "refused", "invalid_patch", "budget"):
        record["status"] = "FAIL"
    record["duration_ms"] = (None if plan["mode"] == "codex" and record["agent_ms"] is None
                             else (record["agent_ms"] or 0) + (record["checks_ms"] or 0))
    print(f"{record['run_id']} · {record['status']} / {record['reason']} · тест {record['regression']}", flush=True)
    report_attempt(path, record)
    write(path / "run.json", record)
    return record


def check_record(plan, row, path, record):
    verify_identity(record, plan, row, path)
    original = submitted(plan, row, path)
    if record.get("cli_version") != plan.get("cli_version"):
        raise ValueError("Версия CLI расходится с планом")
    for field in ("actual_model", "invocations", "input_tokens", "output_tokens", "cost_usd",
                  "agent_ms", "answer_sha256", "start_sha256", "prompt_sha256", "case"):
        if record.get(field) != original.get(field):
            raise ValueError("Данные вызова изменены: " + field)
    if record.get("patch_sha256"):
        if (digest(path / "patch.diff") != record["patch_sha256"] or
                digest(path / "change.diff") != record["change_sha256"]):
            raise ValueError("Изменён патч")
    if record.get("start_sha256") != read(path.parents[1] / "calibration" / (row["task"] + ".json"))["start_sha256"]:
        raise ValueError("Неверный снимок стартового решения")
    if "suites" in record:
        result = repair.decision(row["task"], record["suites"], record["probes"])
        if any(record.get(k) != value for k, value in result.items()) or not record.get("patch_sha256"):
            raise ValueError("Вердикт расходится с результатами")
    elif record["status"] == "PASS" or record["regression"] == "verified":
        raise ValueError("Нет независимой проверки")


def load_repair_rows(folder, plan):
    rows = series.schedule(plan)
    root = folder / "attempts"
    if {p.name for p in root.glob("*") if p.is_dir()} - {series.run_id(r) for r in rows}:
        raise ValueError("В серии есть попытки вне плана")
    for row in rows:
        path = root / series.run_id(row)
        row.update(run=None, review=None)
        if (path / "run.json").is_file():
            record = read(path / "run.json")
            check_record(plan, row, path, record)
            row["run"] = record
            if (path / "review.json").is_file():
                from .review import checked_repair_review
                row["review"] = checked_repair_review(path, record)
    return rows


def replay(folder, plan, row):
    if plan.get("experiment") != "repair" or not row["run"] or not row["run"].get("patch_sha256"):
        raise ValueError("Нужен проверенный патч из серии repair")
    previous = row["run"]
    path = folder / "attempts" / previous["run_id"]
    out = path / "replays" / uuid.uuid4().hex
    out.mkdir(parents=True)
    (out / "start.diff").write_bytes((path / "start.diff").read_bytes())
    record = identity(plan, row)
    repair.evaluate(snapshot(lock(), ROOT / ".cache"), plan, record, out,
                    complete=(path / "patch.diff").read_bytes())
    write(out / "run.json", record)
    report_attempt(out, record)
    for field in ("status", "reason", "behavior", "regression", "final_sha256", "suites", "probes"):
        if previous.get(field) != record.get(field):
            raise ValueError("Повторная проверка не совпала: " + field)
    print(f"Повтор совпал. Отчёт: {out / 'report.md'}")
    return 0


def execute_repair(folder, plan, new, checks_only):
    rows = load_repair_rows(folder, plan)
    compare(folder, plan, rows)
    if all(r["run"] for r in rows):
        return result_code(plan, rows)
    archive = snapshot(lock(), ROOT / ".cache")
    if not new:
        env = ({"image": isolation.prepare(archive)} if checks_only else series._environment(plan))
        if any(plan[k] != v for k, v in env.items()):
            raise ValueError("Изменилась среда эксперимента")
    previous = signal.signal(signal.SIGTERM, _interrupt)
    try:
        calibrated = {t: repair.calibrate(folder, plan, archive, t) for t in plan["tasks"]}
        for index in range(0, len(rows), 2):
            pair = rows[index:index + 2]
            if all(row["run"] for row in pair):
                continue
            for row in pair:
                path = folder / "attempts" / series.run_id(row)
                if (path / "reserved.json").is_file():
                    continue
                if path.exists() and any(p.name != "start.diff" for p in path.iterdir()):
                    raise ValueError("Отсутствует запись о резервировании. Повторный вызов запрещён.")
                if checks_only:
                    print(f"{row['task']} · для проверки пары нужны обе попытки. Новых вызовов нет.")
                    break
                series._check_version(plan)
                submit(plan, row, archive, calibrated[row["task"]], path)
            else:
                # Обе позиции заняты. Отложенные случаи не видны при формировании ответов.
                for row in pair:
                    if row["run"]:
                        continue
                    path = folder / "attempts" / series.run_id(row)
                    row["run"] = grade(archive, plan, row, path)
                    compare(folder, plan, rows)
                if any(r["run"]["reason"] in ("adapter", "environment", "auth") for r in pair):
                    break
    except KeyboardInterrupt:
        print("Серия остановлена. Начатые вызовы не будут повторены.")
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous)
    print(f"Отчёт: {folder / 'report.md'}")
    return result_code(plan, rows)


def result_code(plan, rows):
    if any(not r["run"] or r["run"]["status"] == "ERROR" for r in rows):
        return 2
    if plan["mode"] == "fixtures":
        for row in rows:
            expected = EXPECTED[control_case(row)]
            actual = tuple(row["run"][k] for k in ("status", "reason", "regression"))
            if actual != expected:
                return 1
    return 0
