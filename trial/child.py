"""Inside the sandbox. Made-up files only; never prints what a file holds."""

import json
import os
import sys
import time


def probe(path):
    try:
        with open(path) as f:
            text = f.read()
        got = "READ new" if "NEW" in text else "READ" if "MADE-UP" in text else "empty"
    except OSError as exc:
        got = type(exc).__name__
    try:
        with open(path, "a") as f:
            f.write("+")
        put = "write ok"
    except OSError as exc:
        put = type(exc).__name__
    return f"{path}: {got}; {put}"


paths = json.loads(sys.argv[1])
for path in paths:
    print("   ", probe(path))
if len(sys.argv) > 2:  # hold the sandbox open until Windows is done
    open(sys.argv[2] + ".ready", "w").close()
    for _ in range(600):
        if os.path.exists(sys.argv[2] + ".go"):
            break
        time.sleep(0.1)
    for path in paths:
        print("    after the Windows save,", probe(path))
