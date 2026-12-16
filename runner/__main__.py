import argparse
import json
import subprocess
import sys
from pathlib import Path

from adapters.base import FixtureAdapter, PatchAdapter
from adapters.codex import CodexAdapter, PROFILES
from reports.summary import summary
from . import isolation, series
from .review import review
from reports.comparison import compare
from .attempts import run
from .application import prerequisites
from .contracts import ROOT, TITLES, assignment, load_task
from .demo import demo
from .source import lock, snapshot


def main():
    parser = argparse.ArgumentParser(prog="python3 -m runner", description="Приёмка решений для доски задач")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("doctor", "demo", "prepare", "summary"):
        commands.add_parser(name)
    attempt = commands.add_parser("run", help="проверить одно решение в Docker")
    for command in (attempt, commands.add_parser("task")):
        command.add_argument("--task", choices=TITLES, default="F01")
    attempt.add_argument("--profile", choices=PROFILES)
    source = attempt.add_mutually_exclusive_group(required=True)
    source.add_argument("--patch", type=Path, help="текстовый git diff")
    source.add_argument("--fixture", choices=("correct", "wrong", "wrong-order"))
    source.add_argument("--codex", action="store_true", help="отправить публичное задание в Codex CLI")
    attempt.add_argument("--model", help="модель для --codex")
    batch = commands.add_parser("series", help="сравнить варианты на одних заданиях")
    kind = batch.add_mutually_exclusive_group(required=True)
    kind.add_argument("--fixtures", action="store_true")
    kind.add_argument("--codex", action="store_true")
    batch.add_argument("--experiment", choices=("repair",), help="исправить готовый ошибочный патч")
    batch.add_argument("--tasks", choices=TITLES, nargs="+", required=True)
    batch.add_argument("--name", required=True)
    batch.add_argument("--profiles", choices=PROFILES, nargs="+")
    batch.add_argument("--repeat", type=int, default=2)
    batch.add_argument("--model")
    batch.add_argument("--dry-run", action="store_true")
    resume = commands.add_parser("resume", help="выполнить оставшиеся попытки")
    resume.add_argument("--checks-only", action="store_true", help="проверить уже сохранённые ответы без CLI")
    resume.add_argument("--codex", action="store_true")
    for command in (batch, resume):
        command.add_argument("--max-calls", type=int, help="общий лимит вызовов модели на серию")
    update = commands.add_parser("review", help="принять исходное решение или проверить доработку")
    update.add_argument("--slot", type=int, required=True)
    update.add_argument("--minutes", type=int, required=True)
    decision = update.add_mutually_exclusive_group(required=True)
    decision.add_argument("--return-reason", help="вернуть на доработку с локальным замечанием")
    decision.add_argument("--accept", action="store_true")
    decision.add_argument("--patch", type=Path, help="полный исправленный патч от исходной версии")
    replay = commands.add_parser("replay", help="повторить приёмку сохранённого исправления без модели")
    replay.add_argument("--slot", type=int, required=True)
    for command in (resume, update, replay, commands.add_parser("compare", help="обновить отчёт")):
        command.add_argument("name")
    args = parser.parse_args()
    if args.command == "series":
        return series.start(args)
    if args.command == "resume":
        return series.execute(series.folder_for(args.name), args.codex, args.max_calls, checks_only=args.checks_only)
    if args.command in ("compare", "review", "replay"):
        folder = series.folder_for(args.name)
        with series.locked(folder) as plan:
            rows = series.load_rows(folder, plan)
            if args.command in ("review", "replay"):
                if not 1 <= args.slot <= len(rows):
                    parser.error("Номер попытки вне плана")
                row = rows[args.slot - 1]
                if args.command == "replay":
                    from .repair_series import replay
                    return replay(folder, plan, row)
                if plan.get("experiment") == "repair":
                    from .review import review_repair
                    row["review"] = review_repair(folder, plan, row, args.minutes, args.patch,
                                                   args.return_reason)
                else:
                    if args.return_reason is not None:
                        parser.error("Замечание доступно только в repair")
                    row["review"] = review(folder, row, args.minutes, args.patch)
            compare(folder, plan, rows)
        print(f"Отчёт: {folder / 'report.md'}")
        return 0
    if args.command == "summary":
        print(summary(Path("runs/attempts")))
        return 0
    task = load_task(getattr(args, "task", "F01"))
    if args.command == "task":
        print(json.dumps(assignment(task), ensure_ascii=False, indent=2))
        return 0
    if args.command == "run":
        if (args.model or args.profile) and not args.codex:
            parser.error("--model и --profile применимы только к --codex")
        if args.codex:
            adapter = CodexAdapter(args.model, args.profile or "developer")
        elif args.fixture:
            adapter = FixtureAdapter(args.fixture, task["id"])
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
        print(f"Образ для проверки решений: {isolation.prepare(archive)}")
        return 0
    return 0 if demo(task, spec, archive, Path("runs/demo")) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"Подготовка не удалась: {exc}", file=sys.stderr)
        sys.exit(2)
