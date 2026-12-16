"""Сравнение по заранее назначенным повторам. Публичный отчёт содержит только агрегаты."""

import re
from collections import Counter
from decimal import Decimal
from itertools import combinations
from pathlib import Path
from statistics import median

from runner.contracts import write


VARIANTS = {"fixtures": ("correct", "wrong"), "codex": ("developer", "focused", "guided")}
TASKS = ("D01", "R01", "B01", "F01")


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError("Ожидалось целое неотрицательное число")
    return value


def _hash(value, length):
    if not isinstance(value, str) or not re.fullmatch(f"[a-f0-9]{{{length}}}", value):
        raise ValueError("Неверная контрольная сумма")
    return value


def _price(value):
    if type(value) not in (int, float):
        raise ValueError("Неверная стоимость")
    amount = Decimal(str(value))
    if not amount.is_finite() or amount < 0:
        raise ValueError("Неверная стоимость")
    return amount


def _group(task, variant, rounds):
    runs = [row["run"] for row in rounds.values() if row["run"] is not None]
    statuses = Counter(run["status"] for run in runs)
    if statuses.keys() - {"PASS", "FAIL", "ERROR"}:
        raise ValueError("Неизвестный результат запуска")
    group = dict(task=task, variant=variant, planned=len(rounds), passed=statuses["PASS"],
                 failed=statuses["FAIL"], errors=statuses["ERROR"], missing=len(rounds) - len(runs))

    for key in ("duration_ms", "agent_ms", "input_tokens", "output_tokens", "cost_usd"):
        convert = _price if key == "cost_usd" else _count
        values = [convert(run[key]) for run in runs if run.get(key) is not None]
        if key in ("duration_ms", "agent_ms"):
            group[key] = dict(median=median(values) if values else None, n=len(values))
        else:
            total = sum(values) if values else None
            if key == "cost_usd" and total is not None:
                total = format(total, "f")
            group[key] = dict(sum=total, n=len(values))

    reviews = [row["review"] for row in rounds.values() if row["review"] is not None]
    kinds = Counter(review["kind"] for review in reviews)
    if kinds.keys() - {"accepted", "revised"}:
        raise ValueError("Неизвестный результат ревью")
    review = dict(reviewed=len(reviews), accepted=kinds["accepted"], revised=kinds["revised"])
    for key in ("added", "removed", "minutes"):
        review[key] = sum(_count(r[key]) for r in reviews) if reviews else None
    group["review"] = review
    return group


def _pair(task, left, right, index):
    a, b = index[task, left], index[task, right]
    outcomes = Counter((a[i]["run"]["status"], b[i]["run"]["status"])
                       for i in a if a[i]["run"] is not None and b[i]["run"] is not None)
    counts = dict(both_pass=outcomes["PASS", "PASS"], left_only=outcomes["PASS", "FAIL"],
                  right_only=outcomes["FAIL", "PASS"], both_fail=outcomes["FAIL", "FAIL"])
    return dict(task=task, left=left, right=right, **counts, unresolved=len(a) - sum(counts.values()))


def _aggregate(plan, rows):
    mode, repeat = plan["mode"], _count(plan["repeat"])
    tasks, variants = plan["tasks"], plan["variants"]
    if (mode not in VARIANTS or repeat == 0 or not tasks or not variants
            or any(t not in TASKS for t in tasks) or any(v not in VARIANTS[mode] for v in variants)
            or len(set(tasks)) != len(tasks) or len(set(variants)) != len(variants)):
        raise ValueError("Неверный план серии")
    index = {(t, v): {} for t in tasks for v in variants}
    for row in rows:
        group = index.get((row["task"], row["variant"]))
        i = _count(row["round"])
        if group is None or not 1 <= i <= repeat or i in group:
            raise ValueError("Попытка не соответствует плану")
        group[i] = row
    if any(len(group) != repeat for group in index.values()):
        raise ValueError("В отчёте должны быть все запланированные попытки")
    hashes = {} if mode == "fixtures" else {v: _hash(plan["profile_hashes"][v], 64) for v in variants}
    return dict(schema_version=1, mode=mode, repeat=repeat, profile_hashes=hashes,
                app_commit=_hash(plan["app_commit"], 40), harness_commit=_hash(plan["harness_commit"], 40),
                groups=[_group(t, v, group) for (t, v), group in index.items()],
                pairs=[_pair(t, a, b, index) for t in tasks for a, b in combinations(variants, 2)])


def _metric(group, key):
    field = group[key]
    value = field.get("median", field.get("sum"))
    if isinstance(value, float):
        value = f"{value:.1f}".removesuffix(".0").replace(".", ",")
    return f"{value if value is not None else 'нет данных'} ({field['n']}/{group['planned']})"


def _markdown(data):
    model = data["mode"] == "codex"
    source = "Профили Codex CLI" if model else "Контрольные патчи без вызова модели"
    lines = [
        "# Сравнение решений", "", f"{source}.",
        "", "## Приёмка", "",
        "В знаменатель PASS входят все попытки по плану, включая ошибки и пропуски. "
        "Рядом с медианой времени указано, для скольких попыток есть замеры.",
        "", "| Задача | Вариант | PASS / план | FAIL | ERROR | Без результата | Время, мс |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for g in data["groups"]:
        lines.append(f"| {g['task']} | {g['variant']} | {g['passed']}/{g['planned']} | {g['failed']} "
                     f"| {g['errors']} | {g['missing']} | {_metric(g, 'duration_ms')} |")
    if data["pairs"]:
        lines += [
            "", "## Сравнение по повторам", "",
            "В пару входят два варианта одной задачи с одинаковым номером повтора. "
            "Пары с ERROR или пропуском вынесены в последний столбец.", "",
            "| Задача | А | Б | Оба PASS | PASS только А | PASS только Б | Оба FAIL | Нет пары |",
            "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for p in data["pairs"]:
            lines.append(f"| {p['task']} | {p['left']} | {p['right']} | {p['both_pass']} "
                         f"| {p['left_only']} | {p['right_only']} | {p['both_fail']} | {p['unresolved']} |")
    if model:
        lines += [
            "", "## Работа агента", "",
            "В таблице приведены медиана времени работы агента, сумма токенов и стоимость всех вызовов "
            "с известной ценой. В скобках указано, сколько попыток вошло в расчёт.", "",
            "| Задача | Профиль | Время, мс | Токены на входе | На выходе | Стоимость, USD |",
            "| --- | --- | ---: | ---: | ---: | ---: |",
        ]
        for g in data["groups"]:
            lines.append(f"| {g['task']} | {g['variant']} | {_metric(g, 'agent_ms')} "
                         f"| {_metric(g, 'input_tokens')} | {_metric(g, 'output_tokens')} "
                         f"| {_metric(g, 'cost_usd')} |")
    lines += ["", "## Ручные доработки", ""]
    if not any(g["review"]["reviewed"] for g in data["groups"]):
        lines.append("Ревью пока нет. Объём доработок неизвестен.")
    else:
        lines += [
            "В сумму строк и минут входят только попытки с ревью. Исправление засчитывается после "
            "повторной проверки. В таблице приёмки сохранён первоначальный результат.", "",
            "| Задача | Вариант | Ревью / план | Без правок | Исправлено | Добавлено строк | Удалено строк | Минут |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
        for g in data["groups"]:
            r = g["review"]
            values = " | ".join(str(r[k]) if r[k] is not None else "нет данных"
                                for k in ("added", "removed", "minutes"))
            lines.append(f"| {g['task']} | {g['variant']} | {r['reviewed']}/{g['planned']} "
                         f"| {r['accepted']} | {r['revised']} | {values} |")
    lines += ["", "## Версии", "", f"- Приложение `{data['app_commit']}`",
              f"- Стенд `{data['harness_commit']}`"]
    lines.extend(f"- Профиль {profile}, SHA-256 `{sha}`" for profile, sha in data["profile_hashes"].items())
    return "\n".join(lines) + "\n"


def _details(rows):
    lines = ["", "## Локальные отчёты", "",
             "| Номер | Задача | Вариант | Повтор | Итог | Ревью |", "| ---: | --- | --- | ---: | --- | --- |"]
    for row in rows:
        run = row["run"]
        result = "нет результата"
        if run is not None:
            result = run["status"]
            run_id = run.get("run_id")
            if isinstance(run_id, str) and re.fullmatch("[a-zA-Z0-9-]+", run_id):
                result = f"[{result}](attempts/{run_id}/report.html)"
        review = row["review"]
        details = "нет"
        if review is not None:
            change = "без правок" if review["kind"] == "accepted" else f"+{review['added']} / -{review['removed']}"
            details = f"{change}, {review['minutes']} мин"
            key = review.get("revision")
            if (isinstance(key, str) and re.fullmatch("[a-f0-9]{32}", key)
                    and isinstance(run_id, str) and re.fullmatch("[a-zA-Z0-9-]+", run_id)):
                details = f"[{details}](attempts/{run_id}/revisions/{key}/report.html)"
        lines.append(f"| {_count(row['slot'])} | {row['task']} | {row['variant']} "
                     f"| {row['round']} | {result} | {details} |")
    return "\n".join(lines) + "\n"


def compare(folder: Path, plan: dict, rows: list) -> None:
    if plan.get("experiment") == "repair":
        from .repair import compare as compare_repair
        return compare_repair(folder, plan, rows)
    data = _aggregate(plan, rows)
    report = _markdown(data)
    local = report + _details(rows)
    if plan["mode"] == "codex":
        model = plan.get("model") or "cli-default"
        if not re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", model):
            model = "не указана"
        local += f"\nВыбор модели для CLI `{model}`.\n"
    public = folder / "public"
    public.mkdir(exist_ok=True)
    write(public / "comparison.json", data)
    (public / "report.md").write_text(report, encoding="utf-8")
    (folder / "report.md").write_text(local, encoding="utf-8")
