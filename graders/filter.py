"""F01. Проверка фильтра задач через публичный API и файл OpenAPI."""

import json
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit


CHECK_IDS = (
    "clean", "create", "list", "filter", "order", "open", "empty",
    "unknown", "blank", "duplicate", "extra", "mixed", "unchanged",
    "read", "update", "in_progress", "openapi",
)

SEED = (
    {"title": "Расставить столы", "status": "DONE", "position": 30},
    {"title": "Подписать полки", "status": "OPEN", "position": 10},
    {"title": "Принести коробки", "status": "DONE", "position": 20},
    {"title": "Разложить карты", "status": "DONE", "position": 20},
)


def _request(base_url, method="GET", suffix="", payload=None):
    # Не следуем за перенаправлениями. Ошибки транспорта обрабатывает runner.
    address = urlsplit(base_url)
    conn = HTTPConnection(address.hostname, address.port, timeout=5)
    try:
        body = json.dumps(payload).encode() if payload is not None else None
        headers = {"Content-Type": "application/json"} if body else {}
        conn.request(method, "/api/tasks" + suffix, body, headers)
        response = conn.getresponse()
        raw = response.read(65537)
        try:
            data = json.loads(raw) if len(raw) <= 65536 else None
        except ValueError:
            data = None
        return response.status, data
    finally:
        conn.close()


def _valid_task(task):
    return (isinstance(task, dict) and type(task.get("id")) is int
            and task["id"] > 0 and type(task.get("position")) is int)


def _describe(status, body, unordered=False):
    # Публикуем только код ответа и числовые идентификаторы.
    if status != 200:
        return f"HTTP {status}"
    if isinstance(body, list) and all(_valid_task(row) for row in body):
        label = "ID без учёта порядка" if unordered else "ID"
        return f"HTTP 200, {label} {[row['id'] for row in body]}"
    return "HTTP 200, неверный формат списка"


def _openapi_matches(path):
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
        operation = spec["paths"]["/api/tasks"]["get"]
        params = [p for p in operation["parameters"]
                  if p["in"] == "query" and p["name"] == "status"]
        if len(params) != 1:
            return False
        param = params[0]
        schema = param["schema"]
        return (param.get("required", False) is False
                and schema["type"] == "string"
                and sorted(schema["enum"]) == ["DONE", "IN_PROGRESS", "OPEN"]
                and {"200", "400"} <= operation["responses"].keys())
    except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
        return False


def evaluate(base_url: str, openapi: Path) -> list[dict]:
    """Запускать один раз на пустой доске. Каждый вызов создаёт четыре задачи."""
    checks = []

    def record(name, passed, expected, actual):
        checks.append({"id": name, "passed": passed, "expected": expected, "actual": actual})

    def check_list(name, query, expected, *, unordered=False, reply=None):
        status, rows = reply if reply is not None else _request(base_url, suffix=query)
        valid = status == 200 and isinstance(rows, list) and all(map(_valid_task, rows))
        if unordered:
            expected = sorted(expected, key=lambda row: row["id"])
            if valid:
                rows = sorted(rows, key=lambda row: row["id"])
        wanted = _describe(200, expected, unordered)
        observed = _describe(status, rows, unordered)
        if valid and rows != expected and observed == wanted:
            observed += ", изменились поля задач"
        record(name, valid and rows == expected, wanted, observed)

    check_list("clean", "", [])
    if not checks[-1]["passed"]:
        return checks

    tasks = []
    for fields in SEED:
        status, task = _request(base_url, "POST", payload=fields)
        if (status != 201 or not _valid_task(task)
                or task != {**fields, "id": task["id"]}
                or any(row["id"] == task["id"] for row in tasks)):
            record("create", False, "HTTP 201, четыре задачи с разными ID",
                   f"Запись {len(tasks) + 1}, HTTP {status}, ошибка создания")
            return checks
        tasks.append(task)
    record("create", True, "4 × HTTP 201", "4 × HTTP 201")

    board = sorted(tasks, key=lambda row: (row["position"], row["id"]))
    done = [row for row in board if row["status"] == "DONE"]
    opened = next(row for row in board if row["status"] == "OPEN")
    check_list("list", "", board)

    # По одному ответу различаем потерю записей и нарушение сортировки.
    reply = _request(base_url, suffix="?status=DONE")
    check_list("filter", "?status=DONE", done, unordered=True, reply=reply)
    check_list("order", "?status=DONE", done, reply=reply)
    check_list("open", "?status=OPEN", [opened])
    check_list("empty", "?status=IN_PROGRESS", [])

    for name, query in (
        ("unknown", "?status=ARCHIVED"),
        ("blank", "?status="),
        ("duplicate", "?status=DONE&status=OPEN"),
        ("extra", "?extra=1"),
        ("mixed", "?status=DONE&extra=1"),
    ):
        status, _ = _request(base_url, suffix=query)
        record(name, status == 400, "HTTP 400", f"HTTP {status}")
    check_list("unchanged", "", board)

    suffix = f"/{opened['id']}"
    status, task = _request(base_url, suffix=suffix)
    record("read", status == 200 and task == opened, "HTTP 200, исходная задача",
           f"HTTP {status}, " + ("исходная задача" if task == opened else "другая запись"))

    update = {"status": "IN_PROGRESS"}
    changed = {**opened, **update}
    status, task = _request(base_url, "PATCH", suffix + "/status", update)
    record("update", status == 200 and task == changed, "HTTP 200, обновлённая задача",
           f"HTTP {status}, " + ("обновлённая задача" if task == changed else "неверный ответ"))
    check_list("in_progress", "?status=IN_PROGRESS", [changed])

    matches = _openapi_matches(openapi)
    description = "Необязательный status, три значения, ответы 200 и 400"
    record("openapi", matches, description, description if matches else "Контракт не совпал")
    return checks
