import argparse
import json
import subprocess
import sys
from pathlib import Path

from adapters.base import FixtureAdapter, PatchAdapter
from adapters.codex import CodexAdapter
from reports.summary import summary
from . import isolation
from .attempts import run
from .application import prerequisites
from .contracts import ROOT, assignment, load_task
from .demo import demo
from .source import lock, snapshot


def main():
    parser = argparse.ArgumentParser(prog="python3 -m runner", description="Приёмка F01")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("doctor", "demo", "task", "prepare", "summary"):
        commands.add_parser(name)
    attempt = commands.add_parser("run", help="проверить одно решение в Docker")
    source = attempt.add_mutually_exclusive_group(required=True)
    source.add_argument("--patch", type=Path, help="текстовый git diff")
    source.add_argument("--fixture", choices=("correct", "wrong-order"))
    source.add_argument("--codex", action="store_true", help="отправить публичное задание в Codex CLI")
    attempt.add_argument("--model", help="модель для --codex")
    args = parser.parse_args()
    if args.command == "summary":
        print(summary(Path("runs/attempts")))
        return 0
    task = load_task()
    if args.command == "task":
        print(json.dumps(assignment(task), ensure_ascii=False, indent=2))
        return 0
    if args.command == "run":
        if args.model and not args.codex:
            parser.error("--model применим только к --codex")
        if args.codex:
            adapter = CodexAdapter(args.model)
        elif args.fixture:
            adapter = FixtureAdapter(args.fixture)
        else:
            adapter = PatchAdapter(args.patch)
        return run(adapter, task, Path("runs/attempts"))
    if args.command != "prepare":
        prerequisites()
    spec = lock()
    archive = snapshot(spec, ROOT / ".cache")
    print(f"Исходники {spec['commit']}, SHA-256 проверен.", flush=True)
    if args.command == "doctor":
        return 0
    if args.command == "prepare":
        print(f"Образ для проверки F01: {isolation.prepare(archive)}")
        return 0
    return 0 if demo(task, spec, archive, Path("runs/demo")) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"Подготовка не удалась: {exc}", file=sys.stderr)
        sys.exit(2)
