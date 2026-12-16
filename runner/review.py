"""Повторная приёмка и подсчёт разницы между двумя решениями одной задачи."""

import subprocess
import tempfile
import uuid
from pathlib import Path

from adapters.base import PatchAdapter
from .attempts import run
from .contracts import ROOT, REQUIRED_CHECKS, load_task, read, write
from .demo import verdict
from .policy import apply_patch
from .source import digest, lock, snapshot, unpack


def line_delta(archive, first, final):
    # Контекст патча и порядок его фрагментов не влияют на объём правок.
    with tempfile.TemporaryDirectory() as tmp:
        for name, patch in (("before", first), ("after", final)):
            dest = Path(tmp) / name
            unpack(archive, dest)
            apply_patch(dest, patch.read_bytes())
        diff = subprocess.run(["git", "diff", "--no-index", "--no-ext-diff", "--no-textconv",
                               "--no-renames", "--numstat", "--", "before", "after"],
                              cwd=tmp, capture_output=True, timeout=30)
        if diff.returncode != 1:
            if diff.returncode == 0:
                raise ValueError("Исправление совпадает с исходным решением")
            raise RuntimeError("Не удалось сравнить результаты двух патчей")
        added = removed = 0
        for line in diff.stdout.splitlines():
            plus, minus, _ = line.split(b"\t", 2)
            added += int(plus)
            removed += int(minus)
        return added, removed


def checked_review(path, record):
    review = read(path / "review.json")
    if review["original"] != record["patch_sha256"] or record["status"] not in ("PASS", "FAIL"):
        raise ValueError("Ревью относится к другому патчу")
    if review["kind"] == "accepted":
        if record["status"] != "PASS" or review["added"] or review["removed"]:
            raise ValueError("Нельзя принять исходный патч")
    elif review["kind"] == "revised":
        key = review["revision"]
        if not isinstance(key, str) or len(key) != 32 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("Повреждён идентификатор исправления")
        revised = path / "revisions" / key
        final = read(revised / "run.json")
        same = ("image", "task_id", "task_version", "grader_version", "app_commit", "archive_sha256", "harness_commit")
        result = verdict(key, "patch", final["checks"], required=REQUIRED_CHECKS[record["task_id"]])
        if (result["status"] != "PASS" or final["reason"] != "ok"):
            raise ValueError("Исправление не прошло полную приёмку")
        if (final["status"] != "PASS" or final["run_id"] != key or final["adapter"] != "patch"
                or final["patch_sha256"] != digest(revised / "patch.diff") or final["harness_dirty"]
                or any(final[k] != record[k] for k in same)):
            raise ValueError("Не подтверждена повторная приёмка")
        actual = line_delta(snapshot(lock(), ROOT / ".cache"), path / "patch.diff", revised / "patch.diff")
        if actual != (review["added"], review["removed"]):
            raise ValueError("Количество исправленных строк не совпало")
    else:
        raise ValueError("Нет решения по ревью")
    return review


def review(folder, row, minutes, patch):
    if type(minutes) is not int or minutes < 0:
        raise ValueError("Укажите минуты целым неотрицательным числом")
    record = row["run"]
    if not record or record["status"] not in ("FAIL", "PASS") or not record["patch_sha256"]:
        raise ValueError("Для ревью нужен проверенный патч")
    path = folder / "attempts" / record["run_id"]
    target = path / "review.json"
    if target.exists():
        raise ValueError("Решение по этой попытке уже записано")
    data = dict(kind="accepted", added=0, removed=0, minutes=minutes, original=record["patch_sha256"])
    if patch is None:
        if record["status"] != "PASS":
            raise ValueError("Исправьте замечания и передайте полный патч через --patch")
    else:
        key = uuid.uuid4().hex
        code = run(PatchAdapter(patch), load_task(row["task"]), path / "revisions", run_id=key,
                   environment={"image": record["image"]})
        if code:
            raise ValueError("Доработка не прошла проверку. Ревью не записано.")
        revised = path / "revisions" / key / "patch.diff"
        added, removed = line_delta(snapshot(lock(), ROOT / ".cache"), path / "patch.diff", revised)
        data.update(kind="revised", added=added, removed=removed, revision=key)
    write(target, data)
    return checked_review(path, record)
