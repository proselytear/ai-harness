"""Проверка записей по небольшому подмножеству JSON Schema из schemas/."""

import json
import re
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
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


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
        if len(value) < rule["minItems"]:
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


def load_task():
    return validate("task", read(ROOT / "tasks/F01/task.json"))


def assignment(task):
    return {key: task[key] for key in ("id", "version", "brief", "allowed_paths")}
