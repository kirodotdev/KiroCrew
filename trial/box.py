"""WSL side. argv: label, profile under /mnt/c, mode, more. Made-up files only."""

import json
import os
import subprocess
import sys
import time

from kiro_crew.sandbox import warm_backend, wrap_argv

label, win, mode = sys.argv[1:4]
warm_backend()
HOME = os.path.expanduser("~")
CHILD = ["/usr/bin/python3", "/home/tester/child.py"]
LEAVES = (
    ".aws/credentials",
    ".aws/config",
    ".ssh/id_rsa",
    ".ssh/known_hosts",
    ".azure/made-up.json",
    ".npmrc",
    ".kiro/crew/.env",
    ".kiro/crew/denied_commands.json",
    ".kiro/crew/run/note",
    ".kiro/crew/trust/note",
    "project/notes.txt",
)


def size(q):
    try:
        return os.path.getsize(q)
    except OSError:
        return None


def spawn(cmd, tier):
    t = time.time()
    argv, _ = wrap_argv(cmd, tier)
    a = time.time()
    r = subprocess.run(argv, capture_output=True, text=True, timeout=120, cwd=HOME)
    return r, a - t, time.time() - a


def show(r):
    if r.stdout.strip():
        print(r.stdout.rstrip())
    print("    exit", r.returncode, r.stderr.strip()[-600:], flush=True)


def probe(tier, paths):
    before = {q: size(q) for q in paths}
    r, _, _ = spawn([*CHILD, json.dumps(paths)], tier)
    show(r)
    print("    real file grew:", [q for q in paths if size(q) != before[q]], flush=True)


if mode == "tiers":
    for tier in ("auto", "cc", "strict"):
        print(f"\n## {label}, {tier}", flush=True)
        probe(tier, [f"{base}/{leaf}" for base in (HOME, win) for leaf in LEAVES])
elif mode == "time":
    for tier in ("auto", "strict"):
        for i in range(5):
            r, w, c = spawn(["/bin/true"], tier)
            tail = r.stderr.strip()[-200:]
            print(f"  {label}, {sys.argv[4]}, {tier} #{i}: build {w:.2f} s, run {c:.2f} s, exit {r.returncode} {tail}")
elif mode == "hold":
    tier, flag = sys.argv[4:6]
    leaves = (".kiro/crew/.env", ".kiro/crew/denied_commands.json", ".azure/made-up.json")
    print(f"\n## {label}, {tier}, Windows saves while the sandbox runs", flush=True)
    r, _, _ = spawn([*CHILD, json.dumps([f"{win}/{leaf}" for leaf in leaves]), flag], tier)
    show(r)
elif mode == "absent":
    target = f"{win}/.kiro/crew/denied_commands.json"
    if os.path.exists(target):
        os.unlink(target)
    there = set(os.listdir(os.path.dirname(target)))
    print(f"\n## {label}, auto, denied_commands.json absent at the start", flush=True)
    r, w, c = spawn([*CHILD, json.dumps([target])], "auto")
    show(r)
    print(f"    build {w:.2f} s, run {c:.2f} s")
    print("    file now:", repr(open(target).read()) if os.path.exists(target) else "absent")
    print("    created:", sorted(set(os.listdir(os.path.dirname(target))) - there))
elif mode == "daily":
    project = f"{win}/project"
    script = f"""cd {project} && rm -rf r && mkdir r && cd r && git init -q . && echo a > a
git add a && git -c user.name=t -c user.email=t@example.com commit -qm a
echo "git commits: $(git log --oneline | wc -l)"
ssh -G madeup | grep -E '^(hostname|user) '
python3 -c "import botocore.session as s; print('aws region', s.Session().get_config_variable('region'))"
cd / && mv {project}/r {win}/moved && mv {win}/moved {project}/r && rm -rf {project}/r && echo moved and removed
"""
    for tier in ("auto", "cc", "strict"):
        print(f"\n## {label}, {tier}, ~/.aws and ~/.ssh are links to the profile", flush=True)
        r, _, _ = spawn(["/bin/sh", "-c", script], tier)
        show(r)
elif mode == "start":
    print(f"\n## {label}, {sys.argv[4]}", flush=True)
    for tier in ("auto", "strict"):
        paths = [f"{HOME}/project/notes.txt", f"{win}/.azure/made-up.json"]
        r, w, c = spawn([*CHILD, json.dumps(paths)], tier)
        show(r)
        print(f"    build {w:.2f} s, run {c:.2f} s", flush=True)
