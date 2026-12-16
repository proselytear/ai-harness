"""Получаем неизменяемый снимок приложения. Рабочие деревья Git не нужны."""

import hashlib
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from .contracts import ROOT, read


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def lock():
    spec = read(ROOT / "locks/app.json")
    if (spec.get("repository") != "https://github.com/proselytear/ai-reference-app.git"
            or not re.fullmatch("[0-9a-f]{40}", spec.get("commit", ""))
            or not re.fullmatch("[0-9a-f]{64}", spec.get("sha256", ""))):
        raise ValueError("Проверьте locks/app.json")
    return spec


def snapshot(spec, cache):
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / (spec["sha256"] + ".tar")
    if target.exists():
        if digest(target) != spec["sha256"]:
            raise ValueError(f"Повреждён архив {target.name}. Удалите его из .cache и повторите запуск.")
        return target

    # Параллельные запуски не видят частично скачанные файлы.
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        folder = Path(tmp)
        repo = folder / "source.git"
        archive = folder / "app.tar"
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        subprocess.run(["git", "init", "--quiet", "--bare", str(repo)], check=True, env=env)
        git = ["git", "-C", str(repo)]
        subprocess.run(git + ["fetch", "--quiet", "--depth=1", "--no-tags",
                              spec["repository"], spec["commit"]], check=True, timeout=90, env=env)
        subprocess.run(git + ["-c", "tar.umask=0022", "-c", "core.autocrlf=false",
                              "-c", "core.eol=lf", "-c", "core.attributesFile=/dev/null",
                              "archive", "--format=tar",
                              "--output=" + str(archive.resolve()), spec["commit"]], check=True)
        if digest(archive) != spec["sha256"]:
            raise ValueError("SHA-256 архива приложения не совпадает с locks/app.json")
        archive.replace(target)
    return target


def unpack(archive, directory):
    # Из закреплённого архива нужны только файлы, без ссылок и служебных записей.
    with tarfile.open(archive, "r:") as tar:
        for member in tar:
            name = Path(member.name)
            if name.is_absolute() or ".." in name.parts or ".git" in name.parts:
                raise ValueError("Недопустимый путь в архиве")
            if member.isdir():
                continue
            if not member.isfile():
                raise ValueError("В архиве ожидаются обычные файлы")
            dest = directory / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as source, dest.open("xb") as output:
                shutil.copyfileobj(source, output)
            dest.chmod(member.mode & 0o755)
