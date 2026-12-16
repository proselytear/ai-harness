"""Один пример для разбора ошибки и независимый сценарий на другой пустой доске."""

from .board import Board
from .filter import _request, _valid_task

IDS = {
    "D01": {"diagnostic": ("diagnostic",), "holdout": ("title_roundtrip", "reject_spaces")},
    "B01": {"diagnostic": ("diagnostic",), "holdout": ("setup", "finish", "retry", "conflict", "preserved")},
    "F01": {"diagnostic": ("diagnostic",), "holdout": ("setup", "move", "filtered", "empty", "preserved")},
    "R01": {"diagnostic": ("diagnostic",), "holdout": ("setup", "move", "ordered")},
}


def _task(number, title, position, status="OPEN"):
    return dict(id=number, title=title, position=position, status=status)


def _post(task):
    return {"method": "POST", "path": "/api/tasks",
            "body": {k: v for k, v in task.items() if k != "id"}}


def diagnostic_case(task_id):
    """Запросы, два известных результата и их краткие описания для проверки калибровки."""
    requests = [dict(method="GET", path="/api/tasks")]
    if task_id == "D01":
        task = _task(1, " Книги ", 5)
        requests.append(_post(task))
        return requests, [
            (201, task, 'HTTP 201, title " Книги "'),
            (201, dict(task, title="Книги"), 'HTTP 201, title "Книги"'),
        ]
    if task_id == "B01":
        task = _task(1, "Полки", 10, "DONE")
        requests.append(_post(task))
        requests.append(dict(method="PATCH", path="/api/tasks/1/status", body={"status": "DONE"}))
        return requests, [(200, task, "HTTP 200, та же задача в DONE"), (409, None, "HTTP 409")]
    if task_id == "F01":
        tasks = [_task(1, "Карты", 30, "DONE"), _task(2, "Книги", 10, "DONE")]
        requests.extend(_post(t) for t in tasks)
        requests.append(dict(method="GET", path="/api/tasks?status=DONE"))
        correct, wrong = tasks[::-1], tasks
    elif task_id == "R01":
        tasks = [_task(i, f"Стол {i}", 5 if i in (2, 10) else 10 + i) for i in range(1, 11)]
        requests.extend(_post(t) for t in tasks)
        requests.append(dict(method="GET", path="/api/tasks"))
        rest = [t for t in tasks if t["position"] != 5]
        correct = [tasks[1], tasks[9], *rest]
        wrong = [tasks[9], tasks[1], *rest]
    else:
        raise ValueError("Неизвестное задание")
    return requests, [(200, rows, f"HTTP 200, ID {[t['id'] for t in rows]}") for rows in (correct, wrong)]


def _matches(expected, actual):
    if expected is None:
        # Для HTTP 409 тело ошибки не входит в контракт.
        return True
    if isinstance(expected, list):
        return isinstance(actual, list) and all(map(_valid_task, actual)) and actual == expected
    return _valid_task(actual) and actual == expected


def _diagnostic(base_url, task_id):
    requests, outcomes = diagnostic_case(task_id)
    check = dict(id="diagnostic", passed=False, expected=outcomes[0][2], actual="Ошибка подготовки доски")
    for number, request in enumerate(requests):
        status, body = _request(base_url, request["method"], request["path"][len("/api/tasks"):],
                                request.get("body"))
        if number == len(requests) - 1:
            break
        if number == 0:
            if status != 200 or body != []:
                return [check]
        elif status != 201 or not _matches(dict(request["body"], id=number), body):
            return [check]

    # Ответы приложения не копируем. Распознаём только заданные сценарием исходы.
    for index, (code, expected, description) in enumerate(outcomes):
        if code == status and _matches(expected, body):
            check.update(passed=index == 0, actual=description)
            return [check]
    check["actual"] = "Другой ответ приложения"
    return [check]


def _titles(board):
    task = _task(1, "\tЧитальный\nзал\u2003", 0)
    board.create("title_roundtrip", task, read_back=True)
    board.expect("reject_spaces", 400, "POST", payload=dict(title="\u2003\t\u00a0", position=3, status="DONE"))


def _completion(board):
    task = _task(2, "  Приём книг  ", 8, "IN_PROGRESS")
    neighbor = _task(1, "Дежурство", 8, "OPEN")
    board.create("setup", neighbor, task)
    done = board.change("finish", task, "DONE")
    board.change("retry", done, "DONE")
    board.expect("conflict", 409, "PATCH", "/2/status", {"status": "OPEN"})
    board.expect("preserved", 200, body=[neighbor, done])


def _filter(board):
    a = _task(1, "Таблички", 30)
    b = _task(2, "Лестница", 10, "IN_PROGRESS")
    c = _task(3, "Атласы", 10)
    d = _task(4, "Картоны", 5, "DONE")
    board.create("setup", a, b, c, d)
    moved = board.change("move", b, "OPEN")
    board.expect("filtered", 200, suffix="?status=OPEN", body=[moved, c, a])
    board.expect("empty", 200, suffix="?status=IN_PROGRESS", body=[])
    board.expect("preserved", 200, body=[d, moved, c, a])


def _order(board):
    tasks = [_task(i, f"Стеллаж {i}", 0 if i in (3, 12) else 2147483647 - i)
             for i in range(1, 13)]
    board.create("setup", *tasks)
    tasks[2] = board.change("move", tasks[2], "IN_PROGRESS")
    # Только задачи 3 и 12 стоят в начале. Остальные идут в порядке убывания ID.
    expected = [tasks[2], tasks[11], *reversed(tasks[3:11]), tasks[1], tasks[0]]
    board.expect("ordered", 200, body=expected)


def evaluate(base_url, task_id, suite):
    if task_id not in IDS or suite not in IDS[task_id]:
        raise ValueError("Нет такого сценария")
    if suite == "diagnostic":
        return _diagnostic(base_url, task_id)
    board = Board(base_url)
    if _request(base_url) != (200, []):
        raise ValueError("Сценарий требует пустой доски")
    handlers = {"D01": _titles, "B01": _completion, "F01": _filter, "R01": _order}
    handlers[task_id](board)
    return board.checks
