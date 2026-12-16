"""Runs inside the separate checker container, with only loopback available."""

import json
import sys
import time
from http.client import HTTPConnection, HTTPException
from importlib import import_module
from pathlib import Path


def wait_for_boot(seconds, port):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        connection = HTTPConnection("127.0.0.1", port, timeout=1)
        try:
            connection.request("GET", "/health")
            if connection.getresponse().status == 200:
                return
        except (OSError, HTTPException):
            pass
        finally:
            connection.close()
        time.sleep(0.2)
    sys.exit(22)


if __name__ == "__main__":
    _, seconds, task, suite, port = sys.argv
    base = "http://127.0.0.1:" + port
    wait_for_boot(int(seconds), int(port))
    try:
        if suite == "original":
            module = {"F01": "filter", "D01": "d01", "R01": "r01", "B01": "b01"}[task]
            checks = import_module("graders." + module).evaluate(base, Path("openapi.yaml"))
        else:
            from graders.repair import evaluate
            checks = evaluate(base, task, suite)
    except TimeoutError:
        sys.exit(22)
    except (OSError, HTTPException):
        sys.exit(23)
    print(json.dumps(checks))
