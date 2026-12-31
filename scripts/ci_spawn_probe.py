"""Throwaway probe: why does starting a process cost ~0.3 s on the CodeBuild Windows runner?

Prints one CSV-ish line per case: name, n, median ms, p10, p90.
Never merged; lives only on the crew/mate/ci-spawn-probe branch.
"""

from __future__ import annotations

import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

N = int(os.environ.get("PROBE_N", "40"))
GIT_ROOT = Path(r"C:\Program Files\Git")
RESULTS: list[str] = []


def _stats(name: str, samples: list[float]) -> None:
    samples = sorted(samples)
    k = len(samples)
    med = statistics.median(samples) * 1000
    p10 = samples[max(0, int(k * 0.1))] * 1000
    p90 = samples[min(k - 1, int(k * 0.9))] * 1000
    line = f"PROBE,{name},{k},{med:.1f},{p10:.1f},{p90:.1f}"
    print(line, flush=True)
    RESULTS.append(line)


def bench(name: str, argv: list[str], n: int = N, **kw) -> None:
    try:
        subprocess.run(argv, capture_output=True, timeout=60, **kw)  # warm
    except Exception as exc:  # noqa: BLE001
        print(f"PROBE,{name},ERROR,{exc!r}", flush=True)
        return
    out = []
    for _ in range(n):
        t = time.perf_counter()
        subprocess.run(argv, capture_output=True, timeout=60, **kw)
        out.append(time.perf_counter() - t)
    _stats(name, out)


def bench_suspended(name: str, argv: list[str], n: int = N) -> None:
    """CreateProcess only (CREATE_SUSPENDED), then kill: kernel + image map cost, no DLL init."""
    out = []
    for _ in range(n):
        t = time.perf_counter()
        p = subprocess.Popen(argv, creationflags=0x4, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        out.append(time.perf_counter() - t)
        p.kill()
        p.wait()
    _stats(name, out)


def bench_parallel(name: str, argv: list[str], threads: int, per: int = 15, **kw) -> None:
    out: list[float] = []
    lock = threading.Lock()

    def run() -> None:
        for _ in range(per):
            t = time.perf_counter()
            subprocess.run(argv, capture_output=True, timeout=60, **kw)
            d = time.perf_counter() - t
            with lock:
                out.append(d)

    ts = [threading.Thread(target=run) for _ in range(threads)]
    for x in ts:
        x.start()
    for x in ts:
        x.join()
    _stats(name, out)


def main() -> None:
    print("PATH entries:", len(os.environ.get("PATH", "").split(os.pathsep)), "PATH chars:", len(os.environ.get("PATH", "")))
    print("env vars:", len(os.environ), "env chars:", sum(len(k) + len(v) + 2 for k, v in os.environ.items()))
    print("which git:", shutil.which("git"))
    print("cpu:", os.cpu_count(), "python:", sys.executable, sys.version.split()[0])
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    cmd = os.path.join(sysroot, "System32", "cmd.exe")
    hostname = os.path.join(sysroot, "System32", "hostname.exe")
    mingw_git = str(GIT_ROOT / "mingw64" / "bin" / "git.exe")
    cmd_git = str(GIT_ROOT / "cmd" / "git.exe")
    bin_git = str(GIT_ROOT / "bin" / "git.exe")

    # 1) plain native exes
    bench("cmd_c_exit", [cmd, "/c", "exit"])
    bench("hostname_system32", [hostname])
    bench_suspended("suspended_hostname", [hostname])
    # same tiny exe copied into the workspace, temp, and C:\ root (per-path scanning / filter drivers)
    for label, base in (
        ("workspace", os.environ.get("GITHUB_WORKSPACE", os.getcwd())),
        ("runner_temp", os.environ.get("RUNNER_TEMP", tempfile.gettempdir())),
        ("c_root", "C:\\"),
    ):
        try:
            d = Path(base) / "spawnprobe-bin"
            d.mkdir(exist_ok=True)
            dst = d / "hostname.exe"
            shutil.copy2(hostname, dst)
            bench(f"hostname_copy_{label}", [str(dst)])
        except Exception as exc:  # noqa: BLE001
            print(f"PROBE,hostname_copy_{label},ERROR,{exc!r}")

    # 2) python
    bench("python_c_pass", [sys.executable, "-c", "pass"])
    bench("python_IS_c_pass", [sys.executable, "-I", "-S", "-c", "pass"])

    # 3) git: wrapper vs real binary
    bench("git_version_PATH", ["git", "--version"])
    bench("git_version_cmd_wrapper", [cmd_git, "--version"])
    bench("git_version_bin_wrapper", [bin_git, "--version"])
    bench("git_version_mingw64", [mingw_git, "--version"])
    bench_suspended("suspended_git_mingw64", [mingw_git, "--version"])
    bench_suspended("suspended_git_cmd_wrapper", [cmd_git, "--version"])

    # 4) git in a repo: config reading cost
    repo = Path(tempfile.mkdtemp(prefix="spawnprobe-repo-", dir=os.environ.get("RUNNER_TEMP")))
    subprocess.run([mingw_git, "init", "-q", str(repo)], check=True)
    subprocess.run([mingw_git, "-C", str(repo), "-c", "user.name=p", "-c", "user.email=p@e", "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    bench("git_revparse_PATH", ["git", "rev-parse", "HEAD"], cwd=repo)
    bench("git_revparse_mingw64", [mingw_git, "rev-parse", "HEAD"], cwd=repo)
    env_nosys = dict(os.environ, GIT_CONFIG_NOSYSTEM="1")
    bench("git_revparse_mingw64_nosystem", [mingw_git, "rev-parse", "HEAD"], cwd=repo, env=env_nosys)
    empty_home = Path(tempfile.mkdtemp(prefix="spawnprobe-home-", dir=os.environ.get("RUNNER_TEMP")))
    env_iso = dict(env_nosys, HOME=str(empty_home), GIT_CONFIG_GLOBAL=os.devnull)
    bench("git_revparse_mingw64_noconfig", [mingw_git, "rev-parse", "HEAD"], cwd=repo, env=env_iso)
    small_env = {k: os.environ[k] for k in ("SystemRoot", "SYSTEMDRIVE", "TEMP", "TMP", "USERPROFILE", "HOME") if k in os.environ}
    small_env["PATH"] = str(GIT_ROOT / "mingw64" / "bin") + os.pathsep + os.path.join(sysroot, "System32")
    bench("git_revparse_mingw64_small_env", [mingw_git, "rev-parse", "HEAD"], cwd=repo, env=small_env)
    bench("git_status_mingw64", [mingw_git, "status", "--porcelain"], cwd=repo)

    # 5) git's own view of its time (trace2): process-internal vs outside
    tr = Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / "spawnprobe-trace2.txt"
    env_tr = dict(os.environ, GIT_TRACE2_PERF=str(tr))
    for _ in range(5):
        subprocess.run([mingw_git, "rev-parse", "HEAD"], cwd=repo, env=env_tr, capture_output=True)
    subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, env=env_tr, capture_output=True)
    try:
        text = tr.read_text(encoding="utf-8", errors="replace").splitlines()
        print("TRACE2 (last 40 lines):")
        for line in text[-40:]:
            print("  ", line)
    except OSError as exc:
        print("trace2 unreadable", exc)

    # 6) contention: 7 parallel spawners, like 7 xdist workers
    bench_parallel("par7_hostname", [hostname], 7)
    bench_parallel("par7_git_mingw64_revparse", [mingw_git, "rev-parse", "HEAD"], 7, cwd=repo)
    bench_parallel("par7_git_PATH_revparse", ["git", "rev-parse", "HEAD"], 7, cwd=repo)
    bench_parallel("par7_python_c_pass", [sys.executable, "-c", "pass"], 7)

    out = os.environ.get("PROBE_OUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write("\n".join(RESULTS) + "\n")


if __name__ == "__main__":
    main()
