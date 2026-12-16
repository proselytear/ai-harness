import argparse
import json
import subprocess
import sys
from pathlib import Path

from .application import prerequisites
from .contracts import ROOT, assignment, load_task
from .demo import demo
from .source import lock, snapshot


def main():
    parser = argparse.ArgumentParser(description="Приёмка F01")
    parser.add_argument("command", choices=["doctor", "demo", "task"])
    args = parser.parse_args()
    task = load_task()
    if args.command == "task":
        print(json.dumps(assignment(task), ensure_ascii=False, indent=2))
        return 0
    prerequisites()
    spec = lock()
    archive = snapshot(spec, ROOT / ".cache")
    print(f"Исходники {spec['commit']}, SHA-256 проверен.", flush=True)
    if args.command == "doctor":
        return 0
    return 0 if demo(task, spec, archive, Path("runs/demo")) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"Подготовка не удалась: {exc}")
