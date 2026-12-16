"""Публичные файлы строятся из новой записи со строгой схемой."""

from decimal import Decimal
from pathlib import Path

from runner.contracts import validate, write

from .local import html_report
from .text import markdown


def public_record(record):
    # Не переносим тексты ответов, исходные имена файлов и произвольные метаданные.
    data = {key: record[key] for key in (
        "schema_version", "task_id", "task_version", "grader_version", "adapter",
        "status", "reason", "duration_ms",
    )}
    data["files_changed"] = len(record["files"])
    data["checks"] = [
        {"id": row["id"], "passed": row["passed"]} for row in record["checks"]
    ]
    for key in ("profile_id", "profile_version", "prompt_bytes", "agent_ms", "checks_ms", "input_tokens", "output_tokens"):
        if record.get(key) is not None:
            data[key] = record[key]
    price = record.get("cost_usd")
    if type(price) in (float, int):
        data["cost_usd"] = format(Decimal(str(price)), "f")
    return validate("public-run", data)


def write_reports(directory: Path, record: dict, patch: bytes) -> None:
    public = public_record(record)
    local = html_report(record, public, patch)
    (directory / "report.html").write_text(local, encoding="utf-8")
    folder = directory / "public"
    folder.mkdir()
    write(folder / "run.json", public)
    (folder / "report.md").write_text(markdown(public), encoding="utf-8")
