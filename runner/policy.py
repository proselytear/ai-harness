"""Проверка текстового патча через отдельный индекс Git."""

import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

MAX_PATCH = 256 * 1024
MAX_FILES = 24


class Rejected(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def permitted(name):
    return name == "openapi.yaml" or bool(re.fullmatch(
        r"src/(?:main|test)/java/(?:[A-Za-z_][A-Za-z_0-9]*/)*[A-Za-z_][A-Za-z_0-9]*\.java", name))


def check_bytes(data):
    if not data.strip():
        raise Rejected("empty", "Патч пуст. Проверьте git diff HEAD.")
    if len(data) > MAX_PATCH:
        raise Rejected("budget", "Патч больше 256 КиБ.")
    if b"\0" in data or b"GIT binary patch" in data.splitlines():
        raise Rejected("policy", "Нужен текстовый патч.")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Rejected("invalid_patch", "Сохраните патч в UTF-8.") from exc


def apply_patch(workspace: Path, data: bytes):
    """Сперва проверяем весь индекс. На диск пишем лишь разрешённые обычные файлы."""
    check_bytes(data)
    with TemporaryDirectory(prefix="f01-index-") as tmp:
        env = {"PATH": os.environ["PATH"], "HOME": tmp, "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
               "GIT_DIR": str(Path(tmp) / "index.git"), "GIT_WORK_TREE": str(workspace.resolve())}

        def git(*args, stdin=None):
            proc = subprocess.run(["git", "-c", "core.autocrlf=false", *args],
                                  env=env, cwd=workspace, input=stdin,
                                  capture_output=True, timeout=15)
            if proc.returncode:
                if args[0] == "apply":
                    raise Rejected("invalid_patch", "Патч не применяется к исходной версии приложения.")
                raise RuntimeError(f"Ошибка подготовки индекса Git ({args[0]}).")
            return proc.stdout

        git("init", "--quiet", "--template=")
        git("add", "-f", "--", ".")
        tree = git("write-tree").decode().strip()
        git("apply", "--cached", "--whitespace=nowarn", "-", stdin=data)
        changes = git("diff-index", "--cached", "--no-renames", "--raw", "-z", tree, "--")
        entries = changes.split(b"\0")[:-1]
        if not entries:
            raise Rejected("empty", "Патч не меняет ни одного файла.")
        if len(entries) > 2 * MAX_FILES:
            raise Rejected("budget", f"Допустимо не больше {MAX_FILES} файлов.")

        files = {}
        for header, raw_name in zip(entries[::2], entries[1::2]):
            name = raw_name.decode("utf-8", errors="replace")
            _, mode, _, oid, status = header.split()
            if mode != b"100644" or status not in (b"M", b"A") or not permitted(name):
                raise Rejected("policy", "Разрешены только добавление и правка Java и openapi.yaml.")
            body = git("cat-file", "blob", oid.decode())
            if b"\0" in body or len(body) > MAX_PATCH:
                raise Rejected("policy", "Ожидается небольшой текстовый файл.")
            try:
                body.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise Rejected("policy", "Нужна кодировка UTF-8.") from exc
            files[name] = body
        if len(set(name.casefold() for name in files)) != len(files):
            raise Rejected("policy", "Конфликт имён файлов.")
        for name, body in files.items():
            dest = workspace / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(body)
        return sorted(files)
