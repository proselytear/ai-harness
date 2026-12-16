"""Проверка записей по небольшому подмножеству JSON Schema из schemas/."""

import hashlib
import json
import re
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TYPES = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
KEYWORDS = {
    "$schema", "type", "const", "enum", "required", "properties", "additionalProperties",
    "items", "minItems", "minLength", "minimum", "pattern",
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    # Читатель видит либо целую запись, либо пропуск после прерывания процесса.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")
    Path(f.name).replace(path)


def _check(rule, value, path):
    unsupported = rule.keys() - KEYWORDS
    if unsupported:
        raise ValueError(f"{path}: неизвестное правило {sorted(unsupported)}")
    if "type" in rule and type(value) is not TYPES[rule["type"]]:
        raise ValueError(f"{path}: ожидается {rule['type']}")
    if "const" in rule and (type(value) is not type(rule["const"]) or value != rule["const"]):
        raise ValueError(f"{path}: ожидается {rule['const']}")
    if "enum" in rule and value not in rule["enum"]:
        raise ValueError(f"{path}: недопустимое значение")
    if isinstance(value, dict):
        missing = set(rule["required"]) - value.keys()
        extra = value.keys() - rule["properties"].keys()
        if missing or (extra and not rule["additionalProperties"]):
            raise ValueError(f"{path}: пропущены {sorted(missing)}, лишние поля {sorted(extra)}")
        for key, item in value.items():
            _check(rule["properties"][key], item, f"{path}.{key}")
    elif isinstance(value, list):
        if len(value) < rule.get("minItems", 0):
            raise ValueError(f"{path}: слишком мало записей")
        for index, item in enumerate(value):
            _check(rule["items"], item, f"{path}[{index}]")
    elif isinstance(value, str):
        if len(value) < rule.get("minLength", 0) or not re.fullmatch(rule.get("pattern", ".*"), value, re.S):
            raise ValueError(f"{path}: неверная строка")
    elif "minimum" in rule and value < rule["minimum"]:
        raise ValueError(f"{path}: значение меньше {rule['minimum']}")


def validate(name, record):
    _check(read(ROOT / "schemas" / f"{name}.json"), record, name)
    return record


TITLES = {"F01": "Фильтр задач", "D01": "Пустое название", "R01": "Порядок на доске",
          "B01": "Завершённая задача"}


# Состав приёмки задаётся независимо от фактически выполненных проверок.
REQUIRED_CHECKS = {
    "F01": tuple(("clean create list filter order open empty unknown blank duplicate "
                  "extra mixed unchanged read update in_progress openapi").split()),
    "D01": tuple(("clean missing_title null_title number_title empty_title whitespace "
                  "nbsp figure_space narrow_space separators no_write inner_spaces "
                  "edges").split()),
    "R01": tuple(("clean last_position middle_position zero_position bounds change "
                  "after_change same_position tie_ids extra structure").split()),
    "B01": tuple(("clean new_open new_progress new_done keep_open start_work "
                  "keep_progress back_to_open finish_open finish_progress repeat_done "
                  "reopen resume bad_status bad_id missing bad_body after_conflict "
                  "conflict_doc").split()),
}


def load_task(task_id="F01"):
    if task_id not in TITLES:
        raise ValueError("Неизвестное задание")
    task = validate("task", read(ROOT / "tasks" / task_id / "task.json"))
    if task["id"] != task_id:
        raise ValueError("Идентификатор задания не совпадает с каталогом")
    return task


def assignment(task):
    return {key: task[key] for key in ("id", "version", "brief", "allowed_paths")}


def load_repair(task_id):
    if task_id not in TITLES:
        raise ValueError("Нет такого задания")
    item = validate("repair", read(ROOT / "tasks" / task_id / "repair.json"))
    expected = "wrong-order.patch" if task_id == "F01" else "wrong.patch"
    if (item["id"] != task_id or item["test"] != task_id + "RegressionTest.java"
            or item["wrong"] != expected or item["reason"] not in REQUIRED_CHECKS[task_id]):
        raise ValueError("Проверьте описание исходного дефекта")
    for side in ("wrong", "correct"):
        path = ROOT / "fixtures" / task_id / item[side]
        if hashlib.sha256(path.read_bytes()).hexdigest() != item[side + "_sha256"]:
            raise ValueError(f"{task_id} изменился контрольный патч {side}")
    return item
