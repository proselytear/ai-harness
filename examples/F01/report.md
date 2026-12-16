# F01. Фильтр задач

Прогон подготовленных вариантов без обращения к модели.

Приложение `7c457d057b647ebfd56d86c6283e6bbc4c1bc3c0`. Проверки 1.0.

| Вариант | Ожидалось | Получено | Пройдено |
| --- | --- | --- | ---: |
| baseline | FAIL / filter | FAIL / filter | 11 из 17 |
| correct | PASS / ok | PASS / ok | 17 из 17 |
| wrong-order | FAIL / order | FAIL / order | 16 из 17 |

Все исходы совпали.

Строка `filter` сравнивает состав выборки. В `order` виден порядок ответа сервера.

## baseline

| Проверка | Итог | Ожидалось | Получено |
| --- | --- | --- | --- |
| clean | PASS | HTTP 200, ID [] | HTTP 200, ID [] |
| create | PASS | 4 × HTTP 201 | 4 × HTTP 201 |
| list | PASS | HTTP 200, ID [2, 3, 4, 1] | HTTP 200, ID [2, 3, 4, 1] |
| filter | **FAIL** | HTTP 200, ID без учёта порядка [1, 3, 4] | HTTP 400 |
| order | **FAIL** | HTTP 200, ID [3, 4, 1] | HTTP 400 |
| open | **FAIL** | HTTP 200, ID [2] | HTTP 400 |
| empty | **FAIL** | HTTP 200, ID [] | HTTP 400 |
| unknown | PASS | HTTP 400 | HTTP 400 |
| blank | PASS | HTTP 400 | HTTP 400 |
| duplicate | PASS | HTTP 400 | HTTP 400 |
| extra | PASS | HTTP 400 | HTTP 400 |
| mixed | PASS | HTTP 400 | HTTP 400 |
| unchanged | PASS | HTTP 200, ID [2, 3, 4, 1] | HTTP 200, ID [2, 3, 4, 1] |
| read | PASS | HTTP 200, исходная задача | HTTP 200, исходная задача |
| update | PASS | HTTP 200, обновлённая задача | HTTP 200, обновлённая задача |
| in_progress | **FAIL** | HTTP 200, ID [2] | HTTP 400 |
| openapi | **FAIL** | Необязательный status, три значения, ответы 200 и 400 | Контракт не совпал |

## correct

| Проверка | Итог | Ожидалось | Получено |
| --- | --- | --- | --- |
| clean | PASS | HTTP 200, ID [] | HTTP 200, ID [] |
| create | PASS | 4 × HTTP 201 | 4 × HTTP 201 |
| list | PASS | HTTP 200, ID [2, 3, 4, 1] | HTTP 200, ID [2, 3, 4, 1] |
| filter | PASS | HTTP 200, ID без учёта порядка [1, 3, 4] | HTTP 200, ID без учёта порядка [1, 3, 4] |
| order | PASS | HTTP 200, ID [3, 4, 1] | HTTP 200, ID [3, 4, 1] |
| open | PASS | HTTP 200, ID [2] | HTTP 200, ID [2] |
| empty | PASS | HTTP 200, ID [] | HTTP 200, ID [] |
| unknown | PASS | HTTP 400 | HTTP 400 |
| blank | PASS | HTTP 400 | HTTP 400 |
| duplicate | PASS | HTTP 400 | HTTP 400 |
| extra | PASS | HTTP 400 | HTTP 400 |
| mixed | PASS | HTTP 400 | HTTP 400 |
| unchanged | PASS | HTTP 200, ID [2, 3, 4, 1] | HTTP 200, ID [2, 3, 4, 1] |
| read | PASS | HTTP 200, исходная задача | HTTP 200, исходная задача |
| update | PASS | HTTP 200, обновлённая задача | HTTP 200, обновлённая задача |
| in_progress | PASS | HTTP 200, ID [2] | HTTP 200, ID [2] |
| openapi | PASS | Необязательный status, три значения, ответы 200 и 400 | Необязательный status, три значения, ответы 200 и 400 |

## wrong-order

| Проверка | Итог | Ожидалось | Получено |
| --- | --- | --- | --- |
| clean | PASS | HTTP 200, ID [] | HTTP 200, ID [] |
| create | PASS | 4 × HTTP 201 | 4 × HTTP 201 |
| list | PASS | HTTP 200, ID [2, 3, 4, 1] | HTTP 200, ID [2, 3, 4, 1] |
| filter | PASS | HTTP 200, ID без учёта порядка [1, 3, 4] | HTTP 200, ID без учёта порядка [1, 3, 4] |
| order | **FAIL** | HTTP 200, ID [3, 4, 1] | HTTP 200, ID [1, 3, 4] |
| open | PASS | HTTP 200, ID [2] | HTTP 200, ID [2] |
| empty | PASS | HTTP 200, ID [] | HTTP 200, ID [] |
| unknown | PASS | HTTP 400 | HTTP 400 |
| blank | PASS | HTTP 400 | HTTP 400 |
| duplicate | PASS | HTTP 400 | HTTP 400 |
| extra | PASS | HTTP 400 | HTTP 400 |
| mixed | PASS | HTTP 400 | HTTP 400 |
| unchanged | PASS | HTTP 200, ID [2, 3, 4, 1] | HTTP 200, ID [2, 3, 4, 1] |
| read | PASS | HTTP 200, исходная задача | HTTP 200, исходная задача |
| update | PASS | HTTP 200, обновлённая задача | HTTP 200, обновлённая задача |
| in_progress | PASS | HTTP 200, ID [2] | HTTP 200, ID [2] |
| openapi | PASS | Необязательный status, три значения, ответы 200 и 400 | Необязательный status, три значения, ответы 200 и 400 |
