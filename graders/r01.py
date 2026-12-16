"""R01. Данные подобраны так, чтобы числовой порядок отличался от строкового."""

from .board import Board

LABELS = {
    "clean": "Пустая доска при запуске",
    "last_position": "Максимальная позиция 2147483647",
    "middle_position": "Промежуточная позиция",
    "zero_position": "Позиция 0",
    "bounds": "Порядок крайних позиций",
    "change": "Изменение статуса без изменения позиции",
    "after_change": "Порядок после изменения статуса",
    "same_position": "Несколько задач на одной позиции",
    "tie_ids": "Числовой порядок ID 2 и 10 на одной позиции",
    "extra": "Посторонний параметр",
}
CHECK_IDS = tuple(LABELS)


def evaluate(base_url, openapi):
    board = Board(base_url)
    if not board.expect("clean", 200, body=[]):
        return board.checks

    last = dict(id=1, title="Проверить дверь", position=2147483647, status="DONE")
    middle = dict(id=2, title="Ящики", position=12, status="OPEN")
    first = dict(id=3, title="Столы", position=0, status="IN_PROGRESS")
    board.create("last_position", last)
    board.create("middle_position", middle)
    board.create("zero_position", first)
    board.expect("bounds", 200, body=[first, middle, last])
    middle = board.change("change", middle, "DONE")
    board.expect("after_change", 200, body=[first, middle, last])

    # Названия и статусы на позиции 12 не упорядочены ни в одну сторону.
    titles = ("Афиши", "Касса", "Вход", "Книги", "Карты", "Ленты", "Билеты")
    others = [dict(id=i, title=title, position=12, status="OPEN" if i % 2 == 0 else "DONE")
              for i, title in enumerate(titles, start=4)]
    board.create("same_position", *others)
    board.expect("tie_ids", 200, body=[first, middle, *others, last])
    board.expect("extra", 400, suffix="?extra=1")
    return board.checks
