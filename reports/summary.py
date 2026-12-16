"""Описательная сводка отдельных прогонов. Никакого выбора лучшей попытки."""

from collections import Counter

from runner.contracts import TITLES, read


def summary(directory):
    groups = {}
    unknown = 0
    for folder in sorted(directory.glob("*")):
        if not folder.is_dir():
            continue
        try:
            row = read(folder / "run.json")
            source, status = row["adapter"], row["status"]
            if (source not in ("codex", "patch", "fixture") or row["task_id"] not in TITLES
                    or status not in ("PASS", "FAIL", "ERROR") or row["run_id"] != folder.name):
                raise ValueError()
        except (OSError, KeyError, TypeError, ValueError):
            unknown += 1
            continue
        groups.setdefault((row["task_id"], source, row.get("profile_id", "")), Counter())[status] += 1
    lines = ["Локальные попытки, включая повторы и ошибки среды"]
    for (task, source, profile), counts in sorted(groups.items()):
        if profile:
            source += "/" + profile
        total = sum(counts.values())
        rate = counts["PASS"] / total
        lines.append(f"{task} · {source}: PASS {counts['PASS']}/{total} ({rate:.1%}), "
                     f"FAIL {counts['FAIL']}, ERROR {counts['ERROR']}")
    if not groups:
        lines.append("Завершённых попыток пока нет.")
    if unknown:
        lines.append(f"Неполные или повреждённые записи: {unknown}")
    return "\n".join(lines)
