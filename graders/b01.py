"""B01. Все девять переходов статуса и состояние доски после конфликта."""

import json

from .board import Board

LABELS = {
    "clean": "Пустая доска при запуске",
    "new_open": "Создание задачи в OPEN",
    "new_progress": "Создание задачи в IN_PROGRESS",
    "new_done": "Создание задачи в DONE",
    "keep_open": "Повтор OPEN",
    "start_work": "Переход из OPEN в IN_PROGRESS",
    "keep_progress": "Повтор IN_PROGRESS",
    "back_to_open": "Возврат из IN_PROGRESS в OPEN",
    "finish_open": "Завершение из OPEN",
    "finish_progress": "Завершение из IN_PROGRESS",
    "repeat_done": "Повтор DONE",
    "reopen": "Попытка вернуть завершённую задачу в OPEN",
    "resume": "Попытка перевести завершённую задачу в IN_PROGRESS",
    "bad_status": "Неверный статус для завершённой задачи",
    "bad_id": "Нечисловой ID",
    "missing": "Задача отсутствует",
    "bad_body": "Неверное тело для отсутствующей задачи",
    "after_conflict": "Все поля и порядок после отказов",
    "conflict_doc": "Ответы PATCH в OpenAPI",
}
CHECK_IDS = tuple(LABELS)


def _documented(path):
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
        responses = spec["paths"]["/api/tasks/{id}/status"]["patch"]["responses"]
        response = responses["409"]
        if "$ref" in response:
            prefix = "#/components/responses/"
            reference = response["$ref"]
            if not reference.startswith(prefix):
                return False
            response = spec["components"]["responses"][reference[len(prefix):]]
        description = response["description"]
        return ({"200", "400", "404"} <= responses.keys()
                and isinstance(description, str) and bool(description.strip()))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def evaluate(base_url, openapi):
    board = Board(base_url)
    if not board.expect("clean", 200, body=[]):
        return board.checks

    first = dict(id=1, title="Плакаты", position=3, status="OPEN")
    second = dict(id=2, title="Плакаты", position=1, status="IN_PROGRESS")
    third = dict(id=3, title="Карты", position=3, status="DONE")
    board.create("new_open", first)
    board.create("new_progress", second)
    board.create("new_done", third)
    board.change("keep_open", first, "OPEN")
    first = board.change("start_work", first, "IN_PROGRESS")
    board.change("keep_progress", first, "IN_PROGRESS")
    first = board.change("back_to_open", first, "OPEN")
    first = board.change("finish_open", first, "DONE")
    second = board.change("finish_progress", second, "DONE")
    board.change("repeat_done", first, "DONE")

    board.expect("reopen", 409, "PATCH", "/1/status", {"status": "OPEN"})
    board.expect("resume", 409, "PATCH", "/3/status", {"status": "IN_PROGRESS"})
    board.expect("bad_status", 400, "PATCH", "/2/status", {"status": "CLOSED"})
    board.expect("bad_id", 400, "PATCH", "/abc/status", {"status": "DONE"})
    board.expect("missing", 404, "PATCH", "/99/status", {"status": "OPEN"})
    board.expect("bad_body", 400, "PATCH", "/99/status", {})
    board.expect("after_conflict", 200, body=[second, first, third])

    expected = "200, 400, 404 и описание 409"
    documented = _documented(openapi)
    board.check("conflict_doc", documented, expected, expected if documented else "Контракт не совпал")
    return board.checks
