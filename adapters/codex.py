"""Один явный вызов Codex CLI. Вход и выход содержат только текст."""

import difflib
import hashlib
import tempfile
import json
import os
import re
import shutil
import signal
import subprocess
from contextlib import contextmanager, suppress
from pathlib import Path

from runner.contracts import ROOT, assignment, read
from runner.policy import Rejected, permitted

PROFILES = ("developer", "focused", "guided")


def profile_path(name):
    if name not in PROFILES:
        raise ValueError("Нет такого профиля разработчика")
    return ROOT / "profiles" / (name + ".json")


def context_files(source, mode):
    if mode == "all":
        return source
    if mode == "main":
        return {key: value for key, value in source.items() if not key.startswith("src/test/")}
    raise ValueError("Неизвестный состав контекста")


def sources(workspace):
    return {f.relative_to(workspace).as_posix(): f.read_text(encoding="utf-8")
            for f in sorted(workspace.rglob("*")) if f.is_file() and
            permitted(f.relative_to(workspace).as_posix())}


def patch_from_edits(original, answer):
    if not isinstance(answer, dict) or answer.get("status") not in ("patch", "refused"):
        raise Rejected("adapter", "Ответ не соответствует формату edits.")
    if answer["status"] == "refused":
        raise Rejected("refused", "Исполнитель отказался от задания.")
    edits = answer.get("edits")
    if not isinstance(edits, list) or not edits:
        raise Rejected("empty", "Исполнитель не предложил изменений.")
    if len(edits) > 80:
        raise Rejected("budget", "Слишком много замен.")
    grouped = {}
    for edit in edits:
        if (not isinstance(edit, dict) or set(edit) != {"path", "before", "after"}
                or any(not isinstance(v, str) for v in edit.values())):
            raise Rejected("adapter", "Некорректная запись edits.")
        key, before, after = edit["path"], edit["before"], edit["after"]
        if not permitted(key):
            raise Rejected("policy", "Ответ содержит недопустимый путь.")
        source = original.get(key, "")
        if (key in original and (not before or source.count(before) != 1)) or (
                key not in original and (before or key in grouped)):
            raise Rejected("invalid_patch", "Замена не соответствует исходному файлу.")
        start = source.index(before)
        grouped.setdefault(key, []).append((start, start + len(before), after))

    result = []
    for key, changes in sorted(grouped.items()):
        source = original.get(key, "")
        candidate = source
        boundary = len(source)
        for start, end, text in sorted(changes, reverse=True):
            if end > boundary:
                raise Rejected("invalid_patch", "Участки замены пересекаются.")
            candidate = candidate[:start] + text + candidate[end:]
            boundary = start
        if candidate and not candidate.endswith("\n"):
            candidate += "\n"
        result.extend(difflib.unified_diff(
            source.splitlines(True), candidate.splitlines(True),
            fromfile=("a/" + key if key in original else "/dev/null"), tofile="b/" + key))
    return "".join(result).encode()


def usage(log, record):
    with log.open("rb") as events:
        for line in events:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") in ("turn.started", "turn.completed", "thread.started"):
                reported = event.get("model")
                if isinstance(reported, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,96}", reported):
                    record["actual_model"] = reported
            if event.get("type") != "turn.completed":
                continue
            counts = event.get("usage")
            if isinstance(counts, dict):
                for key in ("input_tokens", "output_tokens"):
                    number = counts.get(key)
                    if type(number) is int and number >= 0:
                        record[key] = number


@contextmanager
def capture_events(path, record):
    try:
        with path.open("wb") as stream:
            yield stream
    finally:
        with suppress(OSError):
            usage(path, record)


class CodexAdapter:
    name = "codex"

    def __init__(self, model=None, profile="developer"):
        self.model = model
        self.profile_id = profile
        raw = profile_path(profile).read_bytes()
        self.profile_digest = hashlib.sha256(raw).hexdigest()
        self.profile = json.loads(raw)
        if self.profile["context"] not in ("all", "main"):
            raise ValueError("Неизвестный состав контекста")
        self.env = {key: os.environ[key] for key in
                    ("HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "CODEX_HOME") if key in os.environ}

    def preflight(self, record):
        record.update(profile_id=self.profile_id, profile_version=self.profile["version"],
                      profile_sha256=self.profile_digest, model=self.model or "cli-default",
                      invocations=0)
        self.cli = shutil.which("codex")
        if not self.cli:
            raise Rejected("auth", "Не найден codex. Установите Codex CLI и выполните codex login.")
        if self.profile["max_invocations"] != 1:
            raise Rejected("budget", "Профиль допускает один вызов CLI.")
        for args in (["--version"], ["login", "status"]):
            result = subprocess.run([self.cli, *args], env=self.env, capture_output=True,
                                    stdin=subprocess.DEVNULL, timeout=15)
            if result.returncode:
                raise Rejected("auth", "Нет активного входа. Выполните codex login.")
            if args[0] == "--version":
                record["cli_version"] = result.stdout.decode(errors="replace").strip()[:100]

    def produce(self, workspace: Path, task, output, record):
        if record["invocations"] >= self.profile["max_invocations"]:
            raise Rejected("budget", "Лимит вызовов исчерпан.")
        source = sources(workspace)
        prompt = self.prompt(source, task)
        return self.submit(source, prompt, output, record)

    def prompt(self, source, task, example=None):
        data = {"role": self.profile["role"], "instructions": self.profile["instructions"],
                "task": assignment(task), "files": context_files(source, self.profile["context"])}
        if example is not None:
            data["example"] = example
        return json.dumps(data, ensure_ascii=False).encode()

    def submit(self, source, prompt, output, record):
        if record["invocations"] >= self.profile["max_invocations"]:
            raise Rejected("budget", "Лимит вызовов исчерпан.")
        record.update(prompt_bytes=len(prompt), prompt_sha256=hashlib.sha256(prompt).hexdigest())
        # В рабочем каталоге CLI нет исключённых из контекста файлов.
        with tempfile.TemporaryDirectory(prefix="board-cli-") as tmp:
            return self._invoke(Path(tmp), source, prompt, output, record)

    def _invoke(self, workspace, source, prompt, output, record):
        schema = workspace / "edits.schema.json"
        schema.write_bytes((ROOT / "schemas/edits.json").read_bytes())
        response = workspace / "response.json"
        events = output / "events.jsonl"
        args = [self.cli, "exec", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check",
                "--sandbox", "read-only", "--disable", "shell_tool", "--disable", "apps",
                "--disable", "plugins", "--disable", "multi_agent", "-c", 'web_search="disabled"',
                "--json", "--output-schema", schema.name, "--output-last-message", response.name]
        if self.model:
            args.extend(["--model", self.model])
        record["invocations"] += 1
        with capture_events(events, record) as stream, (output / "codex.log").open("wb") as errors:
            proc = subprocess.Popen([*args, "-"], cwd=workspace, env=self.env, stdin=subprocess.PIPE,
                                    stdout=stream, stderr=errors, start_new_session=True)
            try:
                proc.communicate(input=prompt, timeout=self.profile["timeout_seconds"])
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
                    except ProcessLookupError:
                        proc.wait()
        if proc.returncode:
            raise Rejected("adapter", "Ошибка Codex CLI. См. локальные codex.log и events.jsonl.")
        if not response.is_file() or response.stat().st_size == 0:
            raise Rejected("empty", "CLI не вернул результат.")
        if response.stat().st_size > self.profile["max_output_bytes"]:
            raise Rejected("budget", "Превышен лимит размера ответа.")
        try:
            answer = read(response)
        except ValueError as exc:
            raise Rejected("adapter", "Некорректный JSON от исполнителя.") from exc
        # Для исправления сохраняем ответ до построения diff, чтобы завершить проверку без CLI.
        if record.get("experiment") == "repair":
            from runner.contracts import write
            write(output / "answer.json", answer)
        return patch_from_edits(source, answer)
