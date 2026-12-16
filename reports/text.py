"""Подписи к проверкам и общий для JSON и HTML набор метрик."""

from graders import b01, d01, r01
from runner.contracts import TITLES, REQUIRED_CHECKS


SOURCES = {"fixture": "Контрольный патч", "patch": "Патч из файла", "codex": "Codex CLI"}
REASONS = {
    "ok": "Все проверки пройдены. Изменение можно передать на ревью.",
    "environment": "Не удалось подготовить среду или запустить приложение.",
    "incomplete": "Проверки выполнены не полностью.",
    "build": "Сборка или тесты приложения завершились ошибкой.",
    "timeout": "Истекло время выполнения.",
    "cancelled": "Запуск отменён.",
    "refused": "Исполнитель отказался от задания.",
    "empty": "Исполнитель не вернул изменений.",
    "policy": "Изменения выходят за разрешённые границы.",
    "invalid_patch": "Не удалось применить патч к исходной версии.",
    "adapter": "Сбой при вызове исполнителя.",
    "auth": "Не удалось подтвердить доступ к исполнителю.",
    "budget": "Исчерпан бюджет запуска.",
}
LABELS = {
    "clean": "Пустая доска при запуске",
    "create": "Создание четырёх задач",
    "list": "Порядок общего списка",
    "filter": "Состав выборки DONE",
    "order": "Порядок выборки DONE",
    "open": "Выборка OPEN",
    "empty": "Пустая выборка IN_PROGRESS",
    "unknown": "Неизвестный статус",
    "blank": "Пустой параметр",
    "duplicate": "Повтор параметра",
    "extra": "Посторонний параметр",
    "mixed": "Сочетание разрешённых и лишних параметров",
    "unchanged": "Список после фильтрации",
    "read": "Чтение задачи",
    "update": "Смена статуса",
    "in_progress": "Выборка после смены статуса",
    "openapi": "Контракт OpenAPI",
}


BY_TASK = {"F01": LABELS, "D01": d01.LABELS, "B01": b01.LABELS,
           "R01": {**r01.LABELS, "structure": "Использование TaskOrder.DISPLAY в TaskBoard.list()"}}


def title(data):
    return data["task_id"] + ". " + TITLES[data["task_id"]]


def explanation(data):
    labels = BY_TASK[data["task_id"]]
    reason = data["reason"]
    if reason in labels and data["checks"]:
        return f"Не прошла проверка «{labels[reason]}»."
    return REASONS.get(reason, "Проверка не завершена.")


def metrics(data):
    checks = data["checks"]
    passed = sum(row["passed"] for row in checks)
    return [
        ("Пройдено проверок", f"{passed} из {len(REQUIRED_CHECKS[data['task_id']])}" if checks else "нет результатов"),
        ("Изменено файлов", data["files_changed"]),
        ("Весь запуск, мс", data["duration_ms"]),
        *([("Запрос, байт", data["prompt_bytes"])] if "prompt_bytes" in data else []),
        ("Работа агента, мс", data.get("agent_ms", "нет данных")),
        ("Проверки, мс", data.get("checks_ms", "нет данных")),
        ("Входные токены", data.get("input_tokens", "нет данных")),
        ("Выходные токены", data.get("output_tokens", "нет данных")),
        ("Стоимость, USD", data.get("cost_usd", "нет данных")),
    ]


def versions(data):
    parts = [f"Задание {data['task_version']}", f"проверки {data['grader_version']}"]
    if "profile_version" in data:
        profile = data.get("profile_id", "")
        parts.append(f"профиль {profile} {data['profile_version']}".replace("  ", " "))
    return " · ".join(parts)


def markdown(data):
    lines = [
        "# " + title(data), "", versions(data), "",
        f"{SOURCES[data['adapter']]} · **{data['status']}** / `{data['reason']}`",
        "", explanation(data), "", "| Показатель | Значение |", "| --- | ---: |",
    ]
    lines.extend(f"| {name} | {value} |" for name, value in metrics(data))
    if data["checks"]:
        lines += ["", "| Код | Проверка | Итог |", "| --- | --- | --- |"]
        for row in data["checks"]:
            key = row["id"]
            outcome = "PASS" if row["passed"] else "**FAIL**"
            lines.append(f"| {key} | {BY_TASK[data['task_id']][key]} | {outcome} |")
    return "\n".join(lines) + "\n"
