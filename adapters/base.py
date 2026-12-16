from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from runner.contracts import ROOT, TITLES
from runner.policy import MAX_PATCH, Rejected


class Adapter(Protocol):
    name: str

    def preflight(self, record: dict) -> None:
        """Проверить доступность исполнителя без запроса к модели."""

    def produce(self, workspace: Path, task: dict, output: Path, record: dict) -> bytes:
        """Вернуть патч или прервать попытку. Отмена через KeyboardInterrupt."""


@dataclass
class PatchAdapter:
    path: Path
    name = "patch"

    def preflight(self, record):
        if not self.path.is_file():
            raise Rejected("invalid_patch", "Не найден файл патча.")

    def produce(self, workspace, task, output, record):
        with self.path.open("rb") as patch:
            return patch.read(MAX_PATCH + 1)


class FixtureAdapter(PatchAdapter):
    name = "fixture"

    def __init__(self, label, task_id="F01"):
        if label == "wrong" and task_id == "F01":
            label = "wrong-order"
        if task_id not in TITLES or label not in (
                "correct", "wrong-order" if task_id == "F01" else "wrong"):
            raise ValueError("Нет такого контрольного патча.")
        super().__init__(ROOT / "fixtures" / task_id / (label + ".patch"))
