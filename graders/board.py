"""Шаги проверки доски. Тексты из HTTP-ответов в отчёт не попадают."""

from .filter import _request, _valid_task


def _describe(value):
    if isinstance(value, list) and all(map(_valid_task, value)):
        return f"ID {[task['id'] for task in value]}"
    if _valid_task(value):
        return f"ID {value['id']}, позиция {value['position']}"
    return "неверный формат"


class Board:
    def __init__(self, base_url):
        self.base_url = base_url
        self.checks = []

    def check(self, key, passed, expected, actual):
        self.checks.append(dict(id=key, passed=passed, expected=expected, actual=actual))
        return passed

    def _compare(self, code, method, suffix, payload, body):
        status, response = _request(self.base_url, method, suffix, payload)
        expected, actual = f"{method} HTTP {code}", f"{method} HTTP {status}"
        matches = True
        if body is not None:
            valid = (_valid_task(response) if isinstance(body, dict)
                     else isinstance(response, list) and all(map(_valid_task, response)))
            matches = valid and response == body
            expected += ", " + _describe(body)
            actual += ", " + _describe(response)
            if not matches and expected == actual:
                if isinstance(body, dict) and response.get("title") != body["title"]:
                    actual += ", изменено название"
                else:
                    actual += ", изменились поля"
        return code == status and matches, expected, actual

    def expect(self, key, code, method="GET", suffix="", payload=None, *, body=None):
        return self.check(key, *self._compare(code, method, suffix, payload, body))

    def create(self, key, *tasks, read_back=False):
        results = []
        for task in tasks:
            payload = {field: value for field, value in task.items() if field != "id"}
            results.append(self._compare(201, "POST", "", payload, task))
            if read_back:
                results.append(self._compare(200, "GET", f"/{task['id']}", None, task))
        for passed, expected, actual in results:
            if not passed:
                return self.check(key, False, expected, actual)
        summary = f"{len(tasks)} × HTTP 201" if len(tasks) > 1 else results[0][1]
        if read_back:
            summary += ", при чтении поля совпали"
        return self.check(key, True, summary, summary)

    def change(self, key, task, status):
        updated = dict(task, status=status)
        self.expect(key, 200, "PATCH", f"/{task['id']}/status", {"status": status}, body=updated)
        return updated
