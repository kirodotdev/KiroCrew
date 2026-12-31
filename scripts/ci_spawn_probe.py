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


def summarize_trace2(d: str) -> None:
    """Sum git's own in-process time (exit event t_abs) over every process that wrote a trace file."""
    import json

    n = 0
    tot = 0.0
    by: dict[str, list[float]] = {}
    for f in Path(d).iterdir():
        verb = "?"
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("event") == "cmd_name":
                verb = ev.get("name", "?")
            if ev.get("event") == "exit":
                n += 1
                tot += ev.get("t_abs", 0.0)
                by.setdefault(verb, []).append(ev.get("t_abs", 0.0))
    print(f"TRACE2 processes={n} sum_in_process_s={tot:.1f} mean_ms={tot / max(n, 1) * 1000:.1f}")
    for verb, xs in sorted(by.items(), key=lambda kv: -sum(kv[1]))[:15]:
        print(f"TRACE2 {verb}: n={len(xs)} median_ms={statistics.median(xs) * 1000:.1f} sum_s={sum(xs):.1f}")


def variants() -> None:
    """Which part of git's early init (before trace2_initialize) costs ~85 ms in the container?"""
    git = shutil.which("git")
    print("git:", git, "LANG:", os.environ.get("LANG"), "LC_ALL:", os.environ.get("LC_ALL"))
    locale_dir = GIT_ROOT / "ucrt64" / "share" / "locale"
    print("locale dir exists:", locale_dir.exists(), "entries:", len(list(locale_dir.iterdir())) if locale_dir.exists() else 0)
    nodir = os.path.join(os.environ.get("RUNNER_TEMP", "C:\\"), "no-such-locale-dir")
    cases = {
        "base": {},
        "textdomaindir_missing": {"GIT_TEXTDOMAINDIR": nodir},
        "lc_all_c": {"LC_ALL": "C"},
        "lang_c": {"LANG": "C"},
        "lc_all_c_textdomain_missing": {"LC_ALL": "C", "GIT_TEXTDOMAINDIR": nodir},
        "lang_en_us_utf8": {"LANG": "en_US.UTF-8"},
        "lang_c_utf8": {"LANG": "C.UTF-8"},
        "lc_all_c_utf8": {"LC_ALL": "C.UTF-8"},
        "lc_ctype_c": {"LC_CTYPE": "C"},
        "lc_messages_c": {"LC_MESSAGES": "C"},
    }
    for name, extra in cases.items():
        env = dict(os.environ, **extra)
        bench(f"var_version_{name}", [git, "--version"], env=env)
    for name in ("base", "textdomaindir_missing", "lc_all_c_textdomain_missing"):
        env = dict(os.environ, **cases[name])
        bench_parallel(f"var_par7_version_{name}", [git, "--version"], 7, env=env)
    # other ucrt64 binaries that link libintl / the same runtime
    for exe in ("gettext.exe", "envsubst.exe", "iconv.exe", "curl.exe", "openssl.exe", "tclsh.exe", "xmllint.exe"):
        for base in (GIT_ROOT / "ucrt64" / "bin", GIT_ROOT / "usr" / "bin"):
            p = base / exe
            if p.exists():
                bench(f"var_other_{base.parent.name}_{exe}", [str(p), "--version"], n=20)
    # trace2 perf for the fastest variant, to see where the time goes now
    tr = Path(os.environ.get("RUNNER_TEMP", tempfile.gettempdir())) / "spawnprobe-trace2-var.txt"
    for name in ("base", "textdomaindir_missing", "lc_all_c_textdomain_missing"):
        env = dict(os.environ, GIT_TRACE2_PERF=str(tr), **cases[name])
        subprocess.run([git, "--version"], env=env, capture_output=True)
        lines = [ln for ln in tr.read_text(encoding="utf-8", errors="replace").splitlines() if "atexit" in ln]
        print(f"TRACE2VAR {name}: {lines[-1] if lines else 'none'}")


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--trace2":
        summarize_trace2(sys.argv[2])
        return
    if len(sys.argv) == 2 and sys.argv[1] == "--variants":
        variants()
        return
    print("PATH entries:", len(os.environ.get("PATH", "").split(os.pathsep)), "PATH chars:", len(os.environ.get("PATH", "")))
    print("env vars:", len(os.environ), "env chars:", sum(len(k) + len(v) + 2 for k, v in os.environ.items()))
    print("which git:", shutil.which("git"))
    print("cpu:", os.cpu_count(), "python:", sys.executable, sys.version.split()[0])
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    cmd = os.path.join(sysroot, "System32", "cmd.exe")
    hostname = os.path.join(sysroot, "System32", "hostname.exe")
    mingw_git = next((str(c) for c in (GIT_ROOT / "ucrt64" / "bin" / "git.exe", GIT_ROOT / "mingw64" / "bin" / "git.exe") if c.exists()), "git")
    print("real git:", mingw_git)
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
    bench("msys_usr_bin_true", [str(GIT_ROOT / "usr" / "bin" / "true.exe")])
    bench("git_bash_c_colon", [str(GIT_ROOT / "bin" / "bash.exe"), "--noprofile", "--norc", "-c", ":"])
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
    small_env["PATH"] = str(Path(mingw_git).parent) + os.pathsep + os.path.join(sysroot, "System32")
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

    # 5b) per-DLL load cost of git's own imports, in a fresh python
    dll_probe = r'''
import ctypes, struct, sys, time, os
exe = sys.argv[1]
d = os.path.dirname(exe)
data = open(exe, "rb").read()
pe = struct.unpack_from("<I", data, 0x3C)[0]
nsec = struct.unpack_from("<H", data, pe + 6)[0]
opt = pe + 24
imp_rva = struct.unpack_from("<I", data, opt + 112 + 8)[0]
secs = [struct.unpack_from("<8sIIII", data, opt + struct.unpack_from("<H", data, pe + 20)[0] + 40 * i) for i in range(nsec)]
def off(rva):
    for _n, vs, va, rs, ro in secs:
        if va <= rva < va + max(vs, rs):
            return rva - va + ro
names = []
o = off(imp_rva)
while True:
    nm = struct.unpack_from("<I", data, o + 12)[0]
    if nm == 0:
        break
    s = off(nm); names.append(data[s:data.index(b"\0", s)].decode())
    o += 20
os.add_dll_directory(d)
tot = time.perf_counter()
for n in names:
    t = time.perf_counter()
    try:
        ctypes.WinDLL(os.path.join(d, n) if os.path.exists(os.path.join(d, n)) else n)
        print(f"DLL,{n},{(time.perf_counter()-t)*1000:.1f}")
    except OSError as e:
        print(f"DLL,{n},ERR {e}")
print(f"DLL,TOTAL,{(time.perf_counter()-tot)*1000:.1f}")
'''
    r = subprocess.run([sys.executable, "-c", dll_probe, mingw_git], capture_output=True, text=True)
    print(r.stdout, r.stderr[-2000:])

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
