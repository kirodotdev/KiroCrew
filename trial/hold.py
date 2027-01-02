"""Windows side: saves as a Windows install does while a WSL sandbox holds its masks."""

import os
import pathlib
import subprocess
import sys
import time

distro, name, code = sys.argv[1:4]
home = pathlib.Path(os.environ["USERPROFILE"])


def step(what, do):
    try:
        do()
        print(f"  {code} {tier}: Windows, {what}: ok", flush=True)
    except OSError as exc:
        print(f"  {code} {tier}: Windows, {what}: {exc!r}", flush=True)


def replace(rel):
    target = home / rel
    tmp = target.with_name(target.name + ".new")
    tmp.write_text("MADE-UP NEW")
    os.replace(tmp, target)


def move():
    os.rename(home / ".azure", home / ".azure-moved")
    os.rename(home / ".azure-moved", home / ".azure")


def remake():
    (home / ".azure/made-up.json").unlink()
    (home / ".azure").rmdir()
    (home / ".azure").mkdir()
    (home / ".azure/made-up.json").write_text("MADE-UP NEW")


for tier in ("auto", "strict"):
    flag = pathlib.Path(rf"C:\trial\hold-{code}-{tier}")
    p = subprocess.Popen(
        ["wsl", "-d", distro, "-e", "env", f"PYTHONPATH=/home/tester/{code}:/home/tester/deps"]
        + ["python3", "/mnt/c/trial/box.py", code, f"/mnt/c/Users/{name}", "hold", tier]
        + [f"/mnt/c/trial/{flag.name}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    ready = pathlib.Path(str(flag) + ".ready")
    for _ in range(600):
        if ready.exists() or p.poll() is not None:
            break
        time.sleep(0.1)
    step("write .env in place", lambda: (home / ".kiro/crew/.env").write_text("MADE-UP NEW"))
    step("replace .env", lambda: replace(".kiro/crew/.env"))
    step("replace denied_commands.json", lambda: replace(".kiro/crew/denied_commands.json"))
    step("replace .azure/made-up.json", lambda: replace(".azure/made-up.json"))
    step("rename .azure and back", move)
    step("delete and remake .azure", remake)
    pathlib.Path(str(flag) + ".go").write_text("")
    print(p.communicate(timeout=120)[0], flush=True)
