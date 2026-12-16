"""Сравнение двух вариантов обратной связи на одном стартовом патче."""

import re
from collections import Counter
from pathlib import Path
from statistics import median

from runner.contracts import TITLES, read, write
from .comparison import _count, _hash, _metric, _price

VARIANTS = ("signal", "example")
TESTS = ("verified", "weak", "missing", "invalid", "error", "unknown")


def _measure(runs, key):
    convert = _price if key == "cost_usd" else _count
    values = [convert(r[key]) for r in runs if r.get(key) is not None]
    if key in ("duration_ms", "checks_ms", "agent_ms"):
        return dict(median=median(values) if values else None, n=len(values))
    total = sum(values) if values else None
    if key == "cost_usd" and total is not None:
        total = format(total, "f")
    return dict(sum=total, n=len(values))


def _reviews(rounds):
    entries = [r["review"] for r in rounds if r["review"] is not None]
    kinds = Counter(r["kind"] for r in entries)
    if kinds.keys() - {"accepted", "returned", "revised"}:
        raise ValueError("Неизвестный исход ревью")
    result = dict(reviewed=len(entries), accepted=kinds["accepted"], returned=kinds["returned"],
                  revised=kinds["revised"])
    for key in ("added", "removed", "minutes"):
        result[key] = sum(_count(r[key]) for r in entries) if entries else None
    return result


def _suite_passed(run, name):
    rows = run.get("suites", {}).get(name)
    if not rows:
        return None
    if any(type(r["passed"]) is not bool for r in rows):
        raise ValueError("Неверная запись проверки поведения")
    return all(r["passed"] for r in rows)


def _group(task, variant, rounds):
    runs = [r["run"] for r in rounds if r["run"] is not None]
    status = Counter(r["status"] for r in runs)
    behavior = Counter(r.get("behavior", "UNKNOWN") for r in runs)
    tests = Counter(r.get("regression", "unknown") for r in runs)
    if (status.keys() - {"PASS", "FAIL", "ERROR"}
            or behavior.keys() - {"PASS", "FAIL", "ERROR", "UNKNOWN"} or tests.keys() - set(TESTS)):
        raise ValueError("Неизвестный исход исправления")
    examples = Counter()
    for run in runs:
        if run["status"] == "PASS" and (run.get("behavior") != "PASS" or run.get("regression") != "verified"):
            raise ValueError("Полный успех требует принятого кода и подтверждённого теста")
        examples[_suite_passed(run, "diagnostic"), _suite_passed(run, "holdout")] += 1
    group = dict(task=task, variant=variant, planned=len(rounds), completed=status["PASS"] + status["FAIL"],
                 passed=status["PASS"], failed=status["FAIL"], errors=status["ERROR"],
                 missing=len(rounds) - len(runs), timeouts=sum(r.get("reason") == "timeout" for r in runs),
                 interrupted=sum(r.get("reason") == "cancelled" for r in runs),
                 diagnostic_passed=sum(n for (shown, _), n in examples.items() if shown),
                 holdout_failed=sum(n for (_, held), n in examples.items() if held is False),
                 partial=examples[True, False],
                 behavior_passed=behavior["PASS"], verified=tests["verified"], weak=tests["weak"],
                 test_missing=tests["missing"], invalid=tests["invalid"], test_errors=tests["error"],
                 unknown=tests["unknown"], review=_reviews(rounds))
    for key in ("agent_ms", "checks_ms", "duration_ms", "input_tokens", "output_tokens", "cost_usd"):
        group[key] = _measure(runs, key)
    return group


def _pairs(task, plan, index):
    count = Counter()
    for i in range(1, plan["repeat"] + 1):
        a, b = [index[task, v][i]["run"] for v in VARIANTS]
        if any(run is None or run["status"] == "ERROR" for run in (a, b)):
            count["incomplete"] += 1
            continue
        if plan["mode"] == "codex":
            actual = [run.get("actual_model") for run in (a, b)]
            if any(name and name != plan["model"] for name in actual):
                count["mismatched"] += 1
                continue
            if not all(actual):
                count["unconfirmed"] += 1
        count[a["status"], b["status"]] += 1
    unresolved = count["incomplete"] + count["mismatched"]
    return dict(task=task, left="signal", right="example", both_pass=count["PASS", "PASS"],
                left_only=count["PASS", "FAIL"], right_only=count["FAIL", "PASS"],
                both_fail=count["FAIL", "FAIL"], comparable=plan["repeat"] - unresolved,
                unresolved=unresolved, incomplete=count["incomplete"], mismatched=count["mismatched"],
                unconfirmed=count["unconfirmed"])


def _aggregate(folder, plan, rows):
    tasks, repeat, mode = plan["tasks"], _count(plan["repeat"]), plan["mode"]
    if (plan["experiment"] != "repair" or mode not in ("codex", "fixtures")
            or tuple(plan["variants"]) != VARIANTS or not 1 <= repeat <= 30
            or not tasks or any(t not in TITLES for t in tasks) or len(tasks) != len(set(tasks))
            or (mode == "codex" and (not isinstance(plan.get("model"), str) or not plan["model"]))):
        raise ValueError("Неверный план исправлений")
    index = {(task, v): {} for task in tasks for v in VARIANTS}
    for row in rows:
        group = index.get((row["task"], row["variant"]))
        i = _count(row["round"])
        if group is None or i in group or not 1 <= i <= repeat:
            raise ValueError("Попытка не соответствует плану")
        group[i] = row
    if any(len(rounds) != repeat for rounds in index.values()):
        raise ValueError("В отчёте должны быть все назначенные попытки")
    calibration = []
    for task in tasks:
        path = folder / "calibration" / (task + ".json")
        if path.is_file():
            calibration.append({"calibration_ms": read(path).get("duration_ms")})
    # Не копируем имена моделей, содержимое диагностики и свободный текст ревью.
    return dict(schema_version=2, experiment="repair", mode=mode, repeat=repeat,
                app_commit=_hash(plan["app_commit"], 40), harness_commit=_hash(plan["harness_commit"], 40),
                profile_hashes={"developer": _hash(plan["profile_hashes"]["developer"], 64)},
                calibration_ms=_measure(calibration, "calibration_ms"),
                groups=[_group(t, v, group.values()) for (t, v), group in index.items()],
                pairs=[_pairs(task, plan, index) for task in tasks])


def _markdown(data):
    groups = data["groups"]
    model = data["mode"] == "codex"
    lines = [
        "# Исправление после отказа", "",
        "А (signal) получает факт отказа. Б (example) получает ещё и один пример запроса и ответа.",
        "Обе попытки начинаются с одного ошибочного патча." if model else
        "Это контрольные ответы без вызова модели. На них проверяют работу стенда.",
        "", "## Приёмка", "",
        "Полный успех требует верного поведения и теста, который обнаруживает исходный дефект. "
        "В знаменатель входят все назначенные попытки. Тайм-ауты и отмены учтены в ERROR.", "",
        "| Задача | Вариант | Успех / план | Завершено | FAIL | ERROR | Тайм-аут | Отмена | Пропуск |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for g in groups:
        lines.append(f"| {g['task']} | {g['variant']} | {g['passed']}/{g['planned']} | {g['completed']} "
                     f"| {g['failed']} | {g['errors']} | {g['timeouts']} | {g['interrupted']} | {g['missing']} |")
    lines += [
        "", "## Поведение приложения", "",
        "Частичное исправление проходит диагностический пример, но проваливает отложенную проверку. "
        "Обе проверки выполняются для каждого собранного решения.", "",
        "| Задача | Вариант | Код принят | Пример пройден | Отложенная проверка провалена | Частичных |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for g in groups:
        lines.append(f"| {g['task']} | {g['variant']} | {g['behavior_passed']} | {g['diagnostic_passed']} "
                     f"| {g['holdout_failed']} | {g['partial']} |")
    lines += [
        "", "## Регрессионный тест", "",
        "Подтверждённый тест падает на исходной ошибке и проходит на эталоне и исправлении. "
        "Слабый тест пропускает исходную ошибку.", "",
        "| Задача | Вариант | Подтверждён | Слабый | Отсутствует | Отклонён | Ошибка запуска | Нет оценки |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for g in groups:
        lines.append(f"| {g['task']} | {g['variant']} | {g['verified']} | {g['weak']} | {g['test_missing']} "
                     f"| {g['invalid']} | {g['test_errors']} | {g['unknown']} |")
    lines += [
        "", "## Пары одного повтора", "",
        "Для сравнения нужны два завершённых запуска одной задачи. "
        "Несовпадение модели с запросом исключает пару из сравнения.", "",
        "| Задача | Сопоставимо | Успех обоих | Только А | Только Б | Ни один | Неполные | Модель не совпала |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for p in data["pairs"]:
        lines.append(f"| {p['task']} | {p['comparable']}/{data['repeat']} | {p['both_pass']} "
                     f"| {p['left_only']} | {p['right_only']} | {p['both_fail']} "
                     f"| {p['incomplete']} | {p['mismatched']} |")
    if model:
        n = sum(p["unconfirmed"] for p in data["pairs"])
        if n:
            lines += ["", f"Для {n} из {sum(p['comparable'] for p in data['pairs'])} сопоставимых пар "
                      "хотя бы в одной попытке известна только запрошенная модель. "
                      "CLI не подтвердил фактическую версию."]
    cal = data["calibration_ms"]
    total = (f"На общую калибровку ушло {cal['sum']} мс. "
             f"Задач с замером {cal['n']}/{len(data['pairs'])}."
             if cal["n"] else "Время калибровки неизвестно.")
    lines += [
        "", "## Затраты", "",
        f"{total} Для каждого этапа указана медиана. В скобках число замеров из всех попыток по плану.", "",
        "| Задача | Вариант | Агент, мс | Проверки, мс | Вся попытка, мс |",
        "| --- | --- | ---: | ---: | ---: |",
    ]
    for g in groups:
        lines.append(f"| {g['task']} | {g['variant']} | {_metric(g, 'agent_ms')} "
                     f"| {_metric(g, 'checks_ms')} | {_metric(g, 'duration_ms')} |")
    if model:
        lines += ["", "Токены и стоимость суммируются по известным значениям.", "",
                  "| Задача | Вариант | Токены на входе | На выходе | Стоимость, USD |",
                  "| --- | --- | ---: | ---: | ---: |"]
        for g in groups:
            lines.append(f"| {g['task']} | {g['variant']} | {_metric(g, 'input_tokens')} "
                         f"| {_metric(g, 'output_tokens')} | {_metric(g, 'cost_usd')} |")
    lines += ["", "## Ручные доработки", ""]
    if any(g["review"]["reviewed"] for g in groups):
        lines += ["Указаны суммы по попыткам с ревью. Доработка сохраняет первоначальный исход.", "",
                  "| Задача | Вариант | Ревью / план | Принято | Возвращено | Исправлено | Добавлено строк | Удалено строк | Минут |",
                  "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
        for g in groups:
            r = g["review"]
            values = " | ".join(str(r[k]) if r[k] is not None else "нет данных"
                                for k in ("added", "removed", "minutes"))
            lines.append(f"| {g['task']} | {g['variant']} | {r['reviewed']}/{g['planned']} "
                         f"| {r['accepted']} | {r['returned']} | {r['revised']} | {values} |")
    else:
        lines.append("Ревью не зарегистрировано. Объём ручной работы неизвестен.")
    lines += ["", "## Версии", "", f"- Приложение `{data['app_commit']}`",
              f"- Стенд `{data['harness_commit']}`",
              f"- SHA-256 профиля developer `{data['profile_hashes']['developer']}`"]
    return "\n".join(lines) + "\n"


def _details(plan, rows):
    lines = ["", "## Локальные отчёты", ""]
    if plan["mode"] == "codex":
        lines += [f"Запрошена модель {_model(plan['model'])}.", ""]
    lines += ["| Номер | Задача | Вариант | Повтор | Итог | Код | Тест | Модель из ответа |",
              "| ---: | --- | --- | ---: | --- | --- | --- | --- |"]
    for row in rows:
        run = row["run"] or {}
        result = run.get("status", "нет результата")
        key = run.get("run_id")
        if isinstance(key, str) and re.fullmatch(r"[a-zA-Z0-9-]+", key):
            result = f"[{result}](attempts/{key}/report.md)"
        name = _model(run.get("actual_model")) if plan["mode"] == "codex" else "без модели"
        lines.append(f"| {_count(row['slot'])} | {row['task']} | {row['variant']} | {row['round']} "
                     f"| {result} | {run.get('behavior', 'UNKNOWN')} | {run.get('regression', 'unknown')} | {name} |")
    return "\n".join(lines) + "\n"


def _model(value):
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", value):
        return f"`{value}`"
    return "нет данных"


def compare(folder: Path, plan: dict, rows: list) -> None:
    data = _aggregate(folder, plan, rows)
    report = _markdown(data)
    local = report + _details(plan, rows)
    public = folder / "public"
    public.mkdir(exist_ok=True)
    write(public / "comparison.json", data)
    (public / "report.md").write_text(report, encoding="utf-8")
    (folder / "report.md").write_text(local, encoding="utf-8")
