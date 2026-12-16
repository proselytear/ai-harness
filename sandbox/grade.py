"""Runs inside the separate checker container, with only loopback available."""

import json
import sys
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from importlib import import_module


def wait_for_boot(seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        connection = HTTPConnection("127.0.0.1", 8080, timeout=1)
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
    module = {"F01": "filter", "D01": "d01", "R01": "r01", "B01": "b01"}[sys.argv[2]]
    evaluate = import_module("graders." + module).evaluate
    wait_for_boot(int(sys.argv[1]))
    try:
        checks = evaluate("http://127.0.0.1:8080", Path("openapi.yaml"))
    except TimeoutError:
        sys.exit(22)
    except (OSError, HTTPException):
        sys.exit(23)
    print(json.dumps(checks))
