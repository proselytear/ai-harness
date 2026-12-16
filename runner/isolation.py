"""Сборка приложения без сети и приёмка из отдельного контейнера."""

import hashlib
import io
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from .contracts import ROOT, TITLES
from .source import digest, lock, unpack

SANDBOX = ROOT / "sandbox"
PYTHON = "python:3.12.10-slim-bookworm@sha256:fd95fa221297a88e1cf49c55ec1828edd7c5a428187e67b5d1805692d11588db"
RESTRICTIONS = (
    "--pull=never", "--rm", "--read-only", "--user=10001:10001", "--init",
    "--cap-drop=ALL", "--security-opt=no-new-privileges", "--log-driver=none",
    "--cpus=2", "--pids-limit=256", "--workdir=/tmp",
    # Docker может автоматически передать настройки прокси из конфигурации клиента.
    *(f"--env={key}=" for proxy in ("http", "https", "ftp", "no", "all")
      for key in (proxy + "_proxy", proxy.upper() + "_PROXY")),
)


class CandidateError(RuntimeError):
    """Сборка или тесты кандидата завершились ошибкой."""


class Incomplete(RuntimeError):
    """Проверка остановилась после успешной сборки."""


def _docker(*args, timeout=30, data=None, check=True):
    try:
        result = subprocess.run(["docker", *args], input=data, capture_output=True, timeout=timeout)
    except OSError as exc:
        raise RuntimeError("Нужен Docker с поддержкой контейнеров Linux") from exc
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"Docker {args[0]}: превышен лимит {timeout} с") from exc
    if check and result.returncode:
        raise RuntimeError(f"Docker {args[0]}: проверьте доступ к Docker и наличие образов")
    return result


def prepare(archive: Path) -> str:
    """Единственный этап, на котором разрешена загрузка зависимостей."""
    sha = digest(archive)
    if sha != lock()["sha256"]:
        raise RuntimeError("Подготовка отменена: неверная контрольная сумма исходного архива")
    if _docker("info", "--format", "{{.OSType}}").stdout.strip() != b"linux":
        raise RuntimeError("Переключите Docker на контейнеры Linux")
    if _docker("image", "inspect", PYTHON, check=False).returncode:
        _docker("pull", "--quiet", PYTHON, timeout=180)
    inputs = ("Dockerfile", "build.sh")
    key = hashlib.sha256((sha + "".join(digest(SANDBOX / f) for f in inputs)).encode()).hexdigest()
    tag = "ai-harness-f01:" + key
    metadata = _docker("image", "inspect", "--format",
                       '{{.Id}} {{index .Config.Labels "f01.inputs"}}', tag, check=False)
    if not metadata.returncode:
        image, _, label = metadata.stdout.decode().strip().partition(" ")
        if label == key and re.fullmatch(r"sha256:[a-f0-9]{64}", image):
            return image
    with tempfile.TemporaryDirectory(prefix="f01-base-") as tmp:
        base = Path(tmp)
        unpack(archive, base / "app")
        for name in inputs:
            shutil.copyfile(SANDBOX / name, base / name)
        result = _docker("build", "--quiet", "--label", "f01.inputs=" + key,
                         "--tag", tag, str(base), timeout=600, check=False)
    if result.returncode:
        if any(text in result.stderr for text in
               (b"Could not transfer", b"429", b"could not be resolved", b"Non-resolvable")):
            raise RuntimeError("Не удалось скачать зависимости. Проверьте доступ к Maven Central.")
        raise RuntimeError("Сборка базового образа не удалась. Проверьте Docker Hub и Maven Central.")
    image = result.stdout.decode().strip()
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise RuntimeError("Docker не вернул идентификатор образа")
    return image


def _bundle(files):
    # На хосте ничего не монтируется. Только перечисленные файлы передаются в stdin.
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for name, path in files:
            if path.is_symlink() or not path.is_file():
                raise CandidateError("Ожидается обычный файл")
            info = tarfile.TarInfo(name)
            info.size = path.stat().st_size
            with path.open("rb") as source:
                archive.addfile(info, source)
    return stream.getvalue()


@contextmanager
def _container(network, memory, tmp_size):
    name = "f01-" + uuid.uuid4().hex
    flags = ["run", "--name", name, *RESTRICTIONS, "--network", network,
             f"--memory={memory}m", f"--memory-swap={memory}m",
             f"--tmpfs=/tmp:rw,noexec,nosuid,nodev,size={tmp_size}m,mode=1777"]
    with tempfile.TemporaryDirectory(prefix="f01-cid-") as temp:
        cid = Path(temp) / "id"
        try:
            yield name, [*flags, "--cidfile", str(cid)]
        finally:
            # Удаляем по полному ID, только если этот запуск создал контейнер.
            if cid.is_file():
                identifier = cid.read_text().strip()
                if re.fullmatch("[a-f0-9]{64}", identifier):
                    _docker("rm", "--force", identifier, check=False)


def _log(name, filename, output):
    # Непроверенные журналы остаются локально. Ограничиваем их размер.
    result = _docker("exec", name, "tail", "-c", "65536", "/tmp/" + filename,
                     check=False, timeout=5)
    (output / filename).write_bytes(result.stdout)


def _structure(image, workspace):
    directory = workspace / "src/main/java/org/example/taskboard"
    files = [(f, directory / f) for f in ("TaskBoard.java", "TaskOrder.java")]
    passed = False
    if all(path.is_file() for _, path in files):
        bundle = _bundle([*files, ("Structure.java", SANDBOX / "Structure.java")])
        with _container("none", 384, 32) as (_, flags):
            result = _docker(*flags, "-i", "--entrypoint=sh", image, "-ec",
                             "tar xf - && exec java -Xmx192m Structure.java",
                             data=bundle, timeout=30)
        if result.stdout.strip() not in (b"PASS", b"FAIL"):
            raise Incomplete("Нет результата проверки структуры")
        passed = result.stdout.strip() == b"PASS"
    return dict(id="structure", passed=passed, expected="TaskOrder.DISPLAY в TaskBoard.list()",
                actual="Компаратор вынесен" if passed else "Проверьте TaskOrder, чтение id, поле DISPLAY и вызов sorted")


def _check(name, checks, seconds, task_id, suite, port):
    with _container("container:" + name, 192, 16) as (_, flags):
        result = _docker(*flags, "-i", PYTHON, "sh", "-ec",
                         'tar xf - && exec python -B grade.py "$@"', "grader",
                         str(int(seconds)), task_id, suite, str(port),
                         data=checks, timeout=seconds + 30, check=False)
        if result.returncode == 22:
            raise TimeoutError("Не дождались ответа приложения")
        if result.returncode == 23:
            raise Incomplete("Приложение прервало HTTP-запрос")
        if result.returncode:
            raise RuntimeError("Ошибка контейнера проверки")
        return json.loads(result.stdout)


def regression_path(workspace, task_id):
    return workspace / "src/test/java/org/example/taskboard" / (task_id + "RegressionTest.java")


def project(workspace, exclude=None):
    sources = [(p.relative_to(workspace).as_posix(), p)
               for p in (workspace / "src").rglob("*") if not p.is_dir() and p != exclude]
    return _bundle([*sources, ("openapi.yaml", workspace / "openapi.yaml")])


def _grader(workspace, task_id, suite):
    modules = ["__init__", "filter"]
    if suite != "original":
        modules.extend(("board", "repair"))
    elif task_id != "F01":
        modules.extend(("board", task_id.lower()))
    return _bundle([("openapi.yaml", workspace / "openapi.yaml"), ("grade.py", SANDBOX / "grade.py"),
                    *((f"graders/{m}.py", ROOT / f"graders/{m}.py") for m in modules)])


def _evaluate(image, workspace, output, limits, task_id, *, repair):
    if task_id not in TITLES:
        raise ValueError("Нет такого задания")
    output.mkdir(parents=True, exist_ok=True)
    build = project(workspace, regression_path(workspace, task_id) if repair else None)
    boards = [("original", 8080, "spring.log")]
    if repair:
        boards.extend([("diagnostic", 8081, "diagnostic.log"), ("holdout", 8082, "holdout.log")])
    results = {}
    with _container("none", 1536, 384) as (name, flags):
        _docker(*flags, "-d", image)
        result = _docker("exec", "-i", name, "sh", "/opt/base/build.sh",
                         data=build, timeout=limits["build_seconds"], check=False)
        _log(name, "build.log", output)
        if result.returncode in (20, 21):
            raise CandidateError("Проверьте сборку и тесты приложения в build.log")
        if result.returncode:
            raise RuntimeError("Ошибка контейнера сборки")
        # У каждого набора своя JVM с пустой доской. Для всех берём один и тот же JAR.
        try:
            for _, port, log in boards:
                _docker("exec", "-d", name, "sh", "-ec",
                        "exec java -Xmx192m -jar /tmp/app/target/task-board.jar "
                        f"--server.address=127.0.0.1 --server.port={port} >/tmp/{log} 2>&1")
            for suite, port, _ in boards:
                checks = _grader(workspace, task_id, suite)
                results[suite] = _check(name, checks, limits["start_seconds"], task_id, suite, port)
        finally:
            for _, _, log in boards:
                _log(name, log, output)
    if task_id == "R01":
        results["original"].append(_structure(image, workspace))
    return results


def evaluate(image: str, workspace: Path, output: Path, limits: dict, task_id="F01") -> list[dict]:
    """Получить те же проверки, что в демонстрации, для новой копии приложения."""
    return _evaluate(image, workspace, output, limits, task_id, repair=False)["original"]


def evaluate_repair(image: str, workspace: Path, output: Path, limits: dict, task_id: str) -> dict:
    """Проверить API с исходными тестами, исключив новый тест участника из сборки."""
    return _evaluate(image, workspace, output, limits, task_id, repair=True)
