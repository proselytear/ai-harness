"""Одна сборка и один процесс Spring Boot на каждый вариант."""

import os
import re
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from .source import unpack


def prerequisites():
    if sys.version_info < (3, 9):
        raise RuntimeError("Нужен Python 3.9 или новее")
    for tool in ("git", "make", "java", "javac"):
        if not shutil.which(tool):
            raise RuntimeError(f"Не найден {tool} в PATH")
        proc = subprocess.run([tool, "--version"], text=True, capture_output=True,
                              check=True, timeout=10)
        version = (proc.stdout or proc.stderr).splitlines()[0]
        print(version, flush=True)
        if tool in ("java", "javac"):
            match = re.search(r"\b(\d+)(?:\.|\s|$)", version)
            if not match or int(match[1]) < 21:
                raise RuntimeError("Для сборки нужен JDK 21 или новее")


@contextmanager
def process(args, directory, log):
    with log.open("wb") as stream:
        child = subprocess.Popen(args, cwd=directory, stdout=stream, stderr=subprocess.STDOUT,
                                 start_new_session=True)
        try:
            yield child
        finally:
            if child.poll() is None:
                try:
                    os.killpg(child.pid, signal.SIGTERM)
                    child.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
                except ProcessLookupError:
                    child.wait()


def build_problem(log):
    """Return a short diagnosis without copying Maven output to public logs."""
    data = log.read_bytes()[-65536:]
    if b"Failed to validate Maven distribution" in data:
        return "Не совпала контрольная сумма Maven. Проверьте настройки Maven Wrapper."
    if any(key in data for key in (b"Failed to fetch", b"Could not transfer", b"429",
                                   b"UnknownHostException", b"Non-resolvable parent")):
        return "Не удалось загрузить зависимости. Проверьте доступ к Maven Central."
    if b"COMPILATION ERROR" in data:
        return "Не удалось скомпилировать приложение. См. build.log."
    if b"There are test failures" in data:
        return "Не прошли тесты приложения. См. build.log."
    return "Ошибка Maven. См. build.log."


def build(directory, log, timeout):
    with process(["./mvnw", "-B", "-ntp", "verify"], directory, log) as child:
        if child.wait(timeout=timeout) != 0:
            raise RuntimeError(build_problem(log))
    reports = list((directory / "target/surefire-reports").glob("TEST-*.xml"))
    if not reports:
        raise RuntimeError("Нет результатов тестов приложения")
    for path in reports:
        counts = ET.parse(path).getroot().attrib
        if int(counts["tests"]) < 1 or any(int(counts[k]) for k in ("failures", "errors", "skipped")):
            raise RuntimeError("Нужны все тесты приложения без пропусков")


def ready(child, log, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise RuntimeError("Spring Boot завершился до готовности")
        match = re.search(rb"Tomcat started on port (\d+)", log.read_bytes())
        if match:
            port = int(match[1])
            connection = HTTPConnection("127.0.0.1", port, timeout=1)
            try:
                connection.request("GET", "/health")
                if connection.getresponse().status == 200:
                    return f"http://127.0.0.1:{port}"
            except (OSError, HTTPException):
                pass
            finally:
                connection.close()
        time.sleep(0.15)
    raise RuntimeError("Приложение не ответило на /health вовремя")


@contextmanager
def running(archive, patch, directory: Path, output, limits):
    unpack(archive, directory)
    if patch:
        subprocess.run(["git", "apply", "--whitespace=error-all", str(patch.resolve())],
                       cwd=directory, check=True, timeout=15)
    build(directory, output / "build.log", limits["build_seconds"])
    log = output / "spring.log"
    args = ["java", "-jar", "target/task-board.jar", "--server.address=127.0.0.1",
            "--server.port=0", "--spring.output.ansi.enabled=never"]
    with process(args, directory, log) as child:
        yield ready(child, log, limits["start_seconds"])
