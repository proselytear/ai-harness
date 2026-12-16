"""D01. Проверяем отказ до записи и точное сохранение допустимого названия."""

from .board import Board

LABELS = {
    "clean": "Пустая доска при запуске",
    "missing_title": "Отсутствующее название",
    "null_title": "Значение null вместо названия",
    "number_title": "Число вместо названия",
    "empty_title": "Пустая строка",
    "whitespace": "Пробел, табуляция и перевод строки",
    "nbsp": "Неразрывный пробел U+00A0",
    "figure_space": "Цифровой пробел U+2007",
    "narrow_space": "Узкий неразрывный пробел U+202F",
    "separators": "Смесь пробелов разных видов",
    "no_write": "После отклонённых запросов доска пуста",
    "inner_spaces": "Пробелы внутри названия",
    "edges": "Пробелы по краям названия",
}
CHECK_IDS = tuple(LABELS)


def evaluate(base_url, openapi):
    board = Board(base_url)
    if not board.expect("clean", 200, body=[]):
        return board.checks

    fields = {"status": "OPEN", "position": 5}
    board.expect("missing_title", 400, "POST", payload=fields)
    for key, title in (
        ("null_title", None), ("number_title", 12), ("empty_title", ""),
        ("whitespace", " \t\n"), ("nbsp", "\u00a0"), ("figure_space", "\u2007"),
        ("narrow_space", "\u202f"), ("separators", "\t\u2003\u00a0 \u202f\u2007\n"),
    ):
        board.expect(key, 400, "POST", payload=dict(fields, title=title))

    board.expect("no_write", 200, body=[])
    board.create("inner_spaces", dict(fields, id=1, title="Стол\u00a0№\u202f2"), read_back=True)
    board.create("edges", dict(fields, id=2, title=" \t\u2007Книги\u00a0 "), read_back=True)
    return board.checks
