"""Один запуск нового класса на одной реализации. Имена методов остаются локально."""

import xml.etree.ElementTree as ET
from pathlib import Path

from . import isolation
from .contracts import TITLES

MAX_REPORT = 512 * 1024
ASSERTIONS = {
    "java.lang.AssertionError", "org.opentest4j.AssertionFailedError",
    "org.opentest4j.MultipleFailuresError",
}


def _result(outcome, reason, tests=(), failed=()):
    return dict(outcome=outcome, reason=reason, tests=sorted(tests), failed=sorted(failed))


def _asserted(failure, suite, name):
    # Surefire также записывает ошибки @BeforeEach в строку самого теста.
    # В стеке должен быть кадр проверяемого метода, в том числе для параметризованного теста.
    method = name.partition("(")[0]
    return (failure.get("type") in ASSERTIONS
            and any(line.lstrip().startswith(f"at {suite}.{method}(")
                    for line in (failure.text or "").splitlines()))


def _read_report(data, suite, build_ok):
    if not data or len(data) > MAX_REPORT:
        return _result("invalid", "report_size")
    try:
        xml = data.decode("utf-8")
        if "<!DOCTYPE" in xml or "<!ENTITY" in xml:
            return _result("invalid", "report_format")
        root = ET.fromstring(xml)
        if root.tag != "testsuite" or root.get("name") != suite:
            return _result("invalid", "suite")
        cases = root.findall("testcase")
        counts = {key: int(root.attrib[key]) for key in ("tests", "skipped", "errors", "failures")}
    except (ValueError, KeyError, ET.ParseError):
        return _result("invalid", "report_format")
    if not cases or len(cases) != counts["tests"]:
        return _result("invalid", "test_count")
    names = [case.get("name", "") for case in cases]
    if any(case.get("classname") != suite for case in cases):
        return _result("invalid", "test_class")
    if any(not name.strip() for name in names) or len(set(names)) != len(names):
        return _result("invalid", "test_name")
    if counts["skipped"] or root.find("testcase/skipped") is not None:
        return _result("skipped", "skipped")
    if counts["errors"] or root.find("testcase/error") is not None:
        return _result("invalid", "test_error", names)
    failed = []
    for case, name in zip(cases, names):
        failures = case.findall("failure")
        if not failures:
            continue
        if len(failures) != 1 or not _asserted(failures[0], suite, name):
            return _result("invalid", "outside_test", names)
        failed.append(name)
    if counts["failures"] != len(failed) or bool(failed) == build_ok:
        return _result("invalid", "inconsistent", names)
    if failed:
        return _result("assertion", "assertion", names, failed)
    return _result("pass", "ok", names)


def probe(image: str, workspace: Path, output: Path, limits: dict, task_id: str) -> dict:
    """Запустить только <ID>RegressionTest и проверить отчёт Surefire и исход Maven."""
    if task_id not in TITLES:
        raise ValueError("Нет такого задания")
    test = isolation.regression_path(workspace, task_id)
    if not test.is_file():
        return _result("invalid", "missing")
    suite = "org.example.taskboard." + task_id + "RegressionTest"
    output.mkdir(parents=True, exist_ok=True)
    try:
        build = isolation.project(workspace)
        with isolation._container("none", 1536, 384) as (name, flags):
            isolation._docker(*flags, "-d", image)
            result = isolation._docker("exec", "-i", name, "sh", "/opt/base/build.sh", suite,
                                       data=build, timeout=limits["build_seconds"], check=False)
            isolation._log(name, "build.log", output)
            if result.returncode not in (0, 20):
                return _result("error", "environment")
            report = isolation._docker(
                "exec", name, "sh", "-ec",
                "cd /tmp/app/target/surefire-reports || exit 24; "
                "set -- TEST-*.xml; test -f \"$1\" || exit 24; "
                f"test \"$#\" -eq 1 && test \"$1\" = 'TEST-{suite}.xml' || exit 25; "
                f"head -c {MAX_REPORT + 1} \"$1\"",
                check=False, timeout=10)
            if report.returncode == 24:
                log = (output / "build.log").read_bytes()
                if b"COMPILATION ERROR" in log or b"Compilation failure" in log:
                    return _result("compile", "compile")
                return _result("invalid", "missing_report")
            if report.returncode == 25:
                return _result("invalid", "unexpected_suite")
            if report.returncode:
                return _result("error", "environment")
            return _read_report(report.stdout, suite, result.returncode == 0)
    except TimeoutError:
        return _result("timeout", "timeout")
    except (OSError, RuntimeError):
        return _result("error", "environment")
