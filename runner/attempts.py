"""Одна попытка. Источник патча не влияет на решение проверяющего."""

import hashlib
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from adapters.base import Adapter
from reports.export import write_reports
from .application import build_problem
from . import isolation
from .contracts import ROOT, REQUIRED_CHECKS, write
from .demo import verdict
from .policy import MAX_PATCH, Rejected, apply_patch
from .source import lock, snapshot, unpack


@contextmanager
def measure(record, key):
    started = time.monotonic()
    try:
        yield
    finally:
        record[key] = round((time.monotonic() - started) * 1000)


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def run(adapter: Adapter, task, destination, *, run_id=None, environment=None):
    spec = lock()
    rev = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True)
    state = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True)
    run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:12]
    output = destination / run_id
    output.mkdir(parents=True, mode=0o700)
    record = dict(schema_version=2, run_id=run_id, task_id=task["id"], task_version=task["version"],
                  grader_version=task["grader_version"], app_commit=spec["commit"],
                  archive_sha256=spec["sha256"], adapter=adapter.name,
                  harness_commit=rev.stdout.strip() if rev.returncode == 0 else "unversioned",
                  harness_dirty=bool(state.stdout) if not state.returncode else None,
                  checks=[], files=[], patch_sha256=None, input_tokens=None, output_tokens=None,
                  cost_usd=None, agent_ms=None, checks_ms=None, profile_version=None,
                  profile_sha256=None, status="ERROR", reason="environment")
    print(f"{task['id']} · {adapter.name} · {output}", flush=True)
    data = b""
    previous = signal.signal(signal.SIGTERM, _interrupt)
    try:
        with measure(record, "duration_ms"):
            adapter.preflight(record)
            archive = snapshot(spec, ROOT / ".cache")
            if environment:
                record["image"] = environment["image"]
                if adapter.name == "codex" and (record["cli_version"] != environment["cli_version"]
                        or record["profile_sha256"] != environment["profile_hashes"][record["profile_id"]]):
                    raise ValueError("Изменились версия CLI или профиль")
            elif adapter.name == "codex":
                # До платного запроса проверяем возможность независимой приёмки.
                record["image"] = isolation.prepare(archive)
            with tempfile.TemporaryDirectory(prefix="f01-agent-") as tmp:
                workspace = Path(tmp)
                unpack(archive, workspace)
                with measure(record, "agent_ms" if adapter.name == "codex" else "input_ms"):
                    data = adapter.produce(workspace, task, output, record)
            if len(data) > MAX_PATCH:
                data = b""
                raise Rejected("budget", "Патч больше 256 КиБ.")
            if data:
                record["patch_sha256"] = hashlib.sha256(data).hexdigest()
                (output / "patch.diff").write_bytes(data)

            # Проверяющий никогда не использует файлы из рабочего каталога исполнителя.
            with tempfile.TemporaryDirectory(prefix="f01-check-") as tmp:
                clean = Path(tmp)
                unpack(archive, clean)
                record["files"] = apply_patch(clean, data)
                if "image" not in record:
                    record["image"] = isolation.prepare(archive)
                with measure(record, "checks_ms"):
                    checks = isolation.evaluate(record["image"], clean, output, task["limits"], task["id"])
                    result = verdict(run_id, adapter.name, checks, required=REQUIRED_CHECKS[task["id"]])
                    record.update(status=result["status"], reason=result["reason"], checks=checks)
    except Rejected as exc:
        record["reason"] = exc.reason
        print(str(exc), file=sys.stderr)
    except isolation.Incomplete as exc:
        record["reason"] = "incomplete"
        print(str(exc), file=sys.stderr)
    except isolation.CandidateError as exc:
        record.update(status="FAIL", reason="build")
        log = output / "build.log"
        print(build_problem(log) if log.exists() and not (output / "spring.log").exists()
              else str(exc), file=sys.stderr)
    except (TimeoutError, subprocess.TimeoutExpired):
        record.update(status="ERROR", reason="timeout")
    except KeyboardInterrupt:
        record.update(status="ERROR", reason="cancelled")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        record.update(status="ERROR", reason="environment")
        print(f"Проверьте среду запуска: {exc}", file=sys.stderr)
    finally:
        signal.signal(signal.SIGTERM, previous)
    write(output / "run.json", record)
    write_reports(output, record, data)
    print(f"{record['status']} / {record['reason']}\nОтчёт: {output / 'report.html'}")
    return {"PASS": 0, "FAIL": 1, "ERROR": 2}[record["status"]]
