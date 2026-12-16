"""Собираем пример только после воспроизведения известного отказа."""

from graders.repair import diagnostic_case


def feedback(task_id, diagnostic_checks):
    requests, outcomes = diagnostic_case(task_id)
    expected, actual = outcomes[0][2], outcomes[1][2]
    control = dict(id="diagnostic", passed=False, expected=expected, actual=actual)
    if diagnostic_checks != [control] or diagnostic_checks[0]["passed"] is not False:
        raise ValueError("Диагностика не воспроизвела ожидаемый отказ")
    return {"requests": requests, "expected": expected, "actual": actual}
