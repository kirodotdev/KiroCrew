"""How the host pod job keeps running on a host, and what its script needs there.

What is pinned: the host picks the runner (systemd when it was booted with it, a detached
process otherwise, either one forced by ``KIROCREW_POD_BACKEND``); a detached job is a real
process in a session of its own whose liveness, output and exit the job reads back, which a
stop ends, and which stops itself at its own deadline; and the script refuses ``no_tools``
when the host lacks ``base64``, ``gunzip`` or ``git`` and ``no_python`` when it has no
Python 3.7 or later, running nothing in either case. A stop of the job stops and reaps the
command it runs, and a pod read that fails is ``unknown``, never ``down``.

These start real processes on this machine under ``tmp_path`` and never a shell from an app.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_scripts as hps
from kiro_crew.cloud import host_python
from kiro_crew.testing.wait import default_timeout, wait_until

POD = "fix-login"
COMMIT = "a" * 40
PUBLIC_URL = "https://github.com/kirodotdev/KiroCrew.git"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the host job runs on POSIX")


@pytest.fixture()
def detached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A host home under *tmp_path*, with the detached runner forced for this process and
    every job it starts (they read ``HOME`` and the backend from their environment)."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    monkeypatch.delenv(job_mod.UNIT_ENV, raising=False)
    root = home / "kirocrew-host-pods"
    monkeypatch.setattr(job_mod, "ROOT", str(root))
    return root


def _launch_receiver(max_secs: int, *, listening: bool = True) -> None:
    """Start ``run`` detached, waiting for a bundle that never comes.

    Nothing here connects to the receiver, so it listens on port 0: a picked and
    released number could be taken first, failing the job ``port_busy`` (D9).
    """
    body = [
        "run",
        POD,
        COMMIT,
        "bundle",
        "0",
        "10",
        "b" * 64,
        PUBLIC_URL,
        "-",
        "main",
        "-",
    ]
    job_mod.launch(job_mod.unit(POD), POD, max_secs, body)
    if listening:
        wait_until(lambda: job_mod.read_state(POD).get("phase") == "receiving")


# ── the host decides ──


@pytest.mark.parametrize(
    ("forced", "marker", "expected"),
    [
        ("", True, "systemd"),
        ("", False, "detached"),
        ("detached", True, "detached"),
        ("systemd", False, "systemd"),
        ("auto", False, "detached"),
    ],
)
def test_the_host_picks_the_runner(tmp_path, monkeypatch, forced, marker, expected) -> None:
    mark = tmp_path / "run-systemd-system"
    if marker:
        mark.mkdir()
    monkeypatch.setattr(job_mod, "SYSTEMD_MARK", str(mark))
    monkeypatch.setenv(job_mod.BACKEND_ENV, forced)
    assert job_mod.backend() == expected


def test_a_detached_host_needs_no_lingering(detached, monkeypatch) -> None:
    def _no_linger() -> None:
        raise AssertionError("lingering is a systemd host's concern")

    monkeypatch.setattr(job_mod, "ensure_linger", _no_linger)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    job_mod.prepare()
    assert detached.is_dir()
    assert "XDG_RUNTIME_DIR" not in job_mod.env()


# ── a detached job ──


def test_a_detached_job_runs_reads_alive_and_stops(detached) -> None:
    _launch_receiver(job_mod.JOB_MAX_SECS)
    info = job_mod.job_info(POD)
    assert info["ActiveState"] == "active" and info["MainPID"] != "0"
    pid = int(info["MainPID"])
    assert os.getsid(pid) == pid, "the job leads a session of its own"
    assert job_mod.unit_active(POD)
    with pytest.raises(job_mod.JobError) as busy:
        job_mod.start([POD, COMMIT, "bundle", "1", "10", "b" * 64, PUBLIC_URL, "-", "main", "-"])
    assert busy.value.code == "pod_busy"
    job_mod.stop_job(job_mod.unit(POD), POD)
    wait_until(lambda: job_mod.job_info(POD)["ActiveState"] != "active")
    ended = job_mod.job_info(POD)
    assert ended["MainPID"] == "0" and ended["ExecMainStatus"] == "1"
    state = job_mod.read_state(POD)
    assert state["phase"] == "failed" and state["error"].startswith("job_stopped")
    assert job_mod.ended_at(ended, 10**10) < 10**10
    assert "KCHP-RESULT" in job_mod.job_log(POD, 20)


def test_a_detached_job_stops_itself_at_its_deadline(detached) -> None:
    _launch_receiver(1, listening=False)  # flake-ok: the job's own deadline is what fires
    wait_until(lambda: job_mod.read_state(POD).get("phase") == "failed")
    assert "reached its deadline" in job_mod.read_state(POD)["error"]
    wait_until(lambda: not job_mod.unit_active(POD))


def test_a_dead_job_with_no_exit_record_reads_gone_in_one_status(detached) -> None:
    _launch_receiver(job_mod.JOB_MAX_SECS)
    pid = int(job_mod.job_info(POD)["MainPID"])
    os.killpg(pid, 9)
    wait_until(lambda: not job_mod.unit_active(POD))
    view = job_mod.status(POD)
    assert view["phase"] == "failed" and view["error"].startswith("job_gone")
    assert view["job_running"] is False


def test_a_pid_that_is_not_the_jobs_process_reads_dead(detached) -> None:
    job_mod.prepare()
    proc_file = job_mod._files(job_mod.unit(POD), POD)[0]
    job_mod.write_json(proc_file, {"pid": os.getpid(), "start": "not-this-process"})
    assert job_mod.job_info(POD)["MainPID"] == "0"
    assert job_mod.job_info("other")["LoadState"] == "not-found"


def test_a_job_is_read_and_stopped_by_the_runner_that_launched_it(detached, monkeypatch) -> None:
    """D5: lingering turned on after a detached launch; every verb still finds that job."""
    _launch_receiver(job_mod.JOB_MAX_SECS)
    monkeypatch.setattr(job_mod, "backend", lambda: "systemd")

    def _no_systemctl(argv: list, **_k: object) -> None:
        raise AssertionError(argv)

    monkeypatch.setattr(job_mod, "run", _no_systemctl)
    assert job_mod.unit_active(POD)
    job_mod.stop_job(job_mod.unit(POD), POD, if_active=True)
    assert not job_mod.unit_active(POD)
    job_mod.reset_job(job_mod.unit(POD), POD)
    assert isinstance(job_mod.job_log(POD, 5), str)  # the job's own log file, not the journal


def test_down_stops_and_forgets_a_detached_job(detached, monkeypatch) -> None:
    _launch_receiver(job_mod.JOB_MAX_SECS)
    monkeypatch.setattr(job_mod, "kirocrew", lambda: "/bin/true")
    # What the guarded ``kirocrew pod down --json`` answers when nothing runs under the
    # name (``test_cloud_host_pod_job`` pins that stop itself).
    monkeypatch.setattr(job_mod, "stop_own", lambda *a, **k: {"outcome": "reclaimed"})
    job_mod.down(POD)
    assert not job_mod.unit_active(POD)
    assert not Path(job_mod.pod_dir(POD)).exists()


# ── what the script needs on the host ──


def _shell_with(tmp_path: Path, tools: tuple[str, ...]) -> tuple[Path, dict]:
    """A ``bin`` holding only *tools* (links to this machine's), and an env that uses it."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in tools:
        found = shutil.which(tool)
        if found is None:
            pytest.skip(f"{tool} is not on this machine")
        (bin_dir / tool).symlink_to(found)
    home = tmp_path / "shell-home"
    home.mkdir()
    # The user's login shell adds nothing to ``PATH``, so no profile of this machine is read.
    shell = _login_shell(tmp_path, "")
    return bin_dir, {"HOME": str(home), "PATH": str(bin_dir), "SHELL": str(shell)}


def _login_shell(tmp_path: Path, adds: str) -> Path:
    """A stand-in login shell whose profile puts *adds* on ``PATH``."""
    shell = tmp_path / "login-shell"
    shell.write_text(f"#!/bin/sh\nprintf 'KCHP-PATH:%s\\n' \"$PATH:{adds}\"\n", encoding="utf-8")
    shell.chmod(0o755)
    return shell


def _run_script(tmp_path: Path, text: str, bin_dir: Path, env: dict) -> tuple[int, dict]:
    pinned = text.replace(
        'export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"', f'export PATH="{bin_dir}"'
    )
    done = subprocess.run(
        ["/bin/sh", "-c", pinned],
        env=env,
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    line = [x for x in done.stdout.splitlines() if x.startswith(hps.RESULT_MARK)]
    return done.returncode, json.loads(line[-1][len(hps.RESULT_MARK) :]) if line else {}


def test_a_host_without_gunzip_is_refused_no_tools_with_nothing_run(tmp_path) -> None:
    bin_dir, env = _shell_with(tmp_path, ("base64",))
    code, answer = _run_script(tmp_path, hps.script("status", POD), bin_dir, env)
    assert code == hps.NO_TOOLS_EXIT and answer["code"] == hps.NO_TOOLS
    assert answer["ok"] is False and answer["detail"] == "missing: gunzip"
    assert not (Path(env["HOME"]) / "kirocrew-host-pods").exists()


def test_the_script_leaves_git_to_the_jobs_login_aware_search() -> None:
    """A Git only the login profile puts on ``PATH`` is found by the job, not refused early."""
    assert "git" not in hps.TOOLS


def test_the_job_finds_git_on_the_login_path(tmp_path, monkeypatch) -> None:
    login = tmp_path / "login-bin"
    login.mkdir()
    git = login / "git"
    git.write_text("#!/bin/sh\n", encoding="utf-8")
    git.chmod(0o755)
    monkeypatch.setattr(job_mod.job_env, "search_dirs", lambda _folder="": [str(login)])
    assert job_mod.git_bin() == str(git)
    monkeypatch.setattr(job_mod.job_env, "search_dirs", lambda _folder="": [])
    job_mod.job_env._READ.clear()  # the Git is chosen once a process (``best_git``)
    with pytest.raises(job_mod.JobError) as caught:
        job_mod.git_bin()
    assert caught.value.code == "no_tools" and caught.value.detail == "missing: git"


def test_a_base64_that_takes_only_capital_d_still_writes_the_job(tmp_path) -> None:
    """An older macOS ``base64`` decodes with ``-D`` and refuses ``-d``."""
    real = shutil.which("base64")
    if real is None:
        pytest.skip("base64 is not on this machine")
    tools = ("gunzip", "gzip", "git", "mkdir", "mv", "rm", "python3")
    bin_dir, env = _shell_with(tmp_path, tools)
    old_mac = bin_dir / "base64"
    old_mac.write_text(
        "#!/bin/sh\n"
        'case "$1" in -d) echo "base64: invalid option -- d" >&2; exit 64;; '
        f'-D) exec {real} -d;; esac\nexec {real} "$@"\n',
        encoding="utf-8",
    )
    old_mac.chmod(0o755)
    _run_script(tmp_path, hps.script("status", POD), bin_dir, env)
    [folder] = (Path(env["HOME"]) / "kirocrew-host-pods").glob("job-*")
    for name in hps.JOB_FILES:
        shipped = Path(job_mod.__file__).with_name(name).read_text(encoding="utf-8")
        assert (folder / name).read_text(encoding="utf-8") == shipped


def test_a_host_without_python_is_refused_no_python_with_nothing_run(tmp_path) -> None:
    bin_dir, env = _shell_with(tmp_path, ("base64", "gunzip", "git"))
    code, answer = _run_script(tmp_path, hps.script("status", POD), bin_dir, env)
    assert code == host_python.NO_PYTHON_EXIT and answer["code"] == host_python.NO_PYTHON
    assert not (Path(env["HOME"]) / "kirocrew-host-pods").exists()


def test_a_python_only_the_login_path_has_runs_the_job(tmp_path) -> None:
    """DC1: a Python the login profile alone puts on ``PATH`` is found before ``no_python``."""
    tools = ("base64", "gunzip", "gzip", "git", "head", "dirname", "mkdir", "mv", "rm", "sleep")
    bin_dir, env = _shell_with(tmp_path, tools)
    login = tmp_path / "login-bin"
    login.mkdir()
    (login / "python3").symlink_to(sys.executable)
    _login_shell(tmp_path, str(login))
    code, answer = _run_script(tmp_path, hps.script("status", POD), bin_dir, env)
    assert code == 0 and answer["ok"] is True, answer


def test_the_interpreter_of_the_hosts_kirocrew_runs_the_job(tmp_path) -> None:
    bin_dir, env = _shell_with(
        tmp_path, ("base64", "gunzip", "gzip", "git", "head", "dirname", "mkdir", "mv")
    )
    venv = tmp_path / "venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "python3").symlink_to(sys.executable)
    launcher = bin_dir / "kirocrew"
    launcher.write_text(f"#!{venv / 'python3'}\nprint('kirocrew')\n", encoding="utf-8")
    launcher.chmod(0o755)
    code, answer = _run_script(tmp_path, hps.script("status", POD), bin_dir, env)
    assert code == 0 and answer["ok"] is True and answer["phase"] == ""


def test_the_job_python_floor_is_the_jobs_own() -> None:
    source = Path(job_mod.__file__).read_text(encoding="utf-8")
    assert "from __future__ import annotations" in source and hps.JOB_PYTHON == (3, 7)
    assert "sys.version_info >= (3, 7)" in hps.script("status", POD)
    hasher = hashlib.sha256()
    for name in hps.JOB_FILES:
        hasher.update(name.encode() + b"\0" + Path(job_mod.__file__).with_name(name).read_bytes())
    assert f'K="$D/job-{hasher.hexdigest()[:12]}"' in hps.script("status", POD)


def test_the_job_runs_from_its_folder_with_its_sibling_and_nothing_left_half_written(
    tmp_path,
) -> None:
    """The script writes the job and its sibling into one folder, the job last, and the job
    imports the sibling from there (it never imports Kiro Crew on the host)."""
    tools = ("base64", "gunzip", "gzip", "git", "mkdir", "mv", "rm", "python3")
    bin_dir, env = _shell_with(tmp_path, tools)
    env["KCHP_LOGIN_PATH"] = ""
    code, answer = _run_script(tmp_path, hps.script("status", POD), bin_dir, env)
    assert code == 0 and answer["ok"] is True, answer
    root = Path(env["HOME"]) / "kirocrew-host-pods"
    assert sorted(p.name for p in root.iterdir()) == ["job-" + hps.job_digest()]
    assert sorted(p.name for p in (root / ("job-" + hps.job_digest())).glob("*.py")) == sorted(
        hps.JOB_FILES
    )
    again, answer = _run_script(tmp_path, hps.script("status", POD), bin_dir, env)
    assert again == 0 and answer["ok"] is True


# ── the job's own commands ──


def _reap_group(pid_file: Path) -> None:
    """Kill the process group whose leader's pid *pid_file* holds, if it is still there."""
    try:
        pgid = int(pid_file.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return
    try:
        os.killpg(pgid, 9)
    except OSError:
        pass


#: Stands in for a job a stop signals while one of its commands runs.
_STOPPED_MID_COMMAND = (
    "import signal\n"
    "from kiro_crew.cloud import host_pod_job as job_mod\n"
    "signal.signal(signal.SIGTERM, job_mod._stopped)\n"
    "try:\n"
    "    job_mod.run(['sh', '-c', 'echo $$ > \"$PIDFILE\"; exec sleep 60'], timeout=600)\n"
    "except job_mod.JobError as exc:\n"
    "    print(exc.code, flush=True)\n"
)


def test_a_stopped_job_stops_and_reaps_the_command_it_runs(detached, tmp_path) -> None:
    """A stop of the job ends the command's own session too: none of it outlives the job."""
    pid_file = tmp_path / "command.pid"
    env = {**os.environ, "PIDFILE": str(pid_file)}
    env["PYTHONPATH"] = os.pathsep.join(
        [str(Path(job_mod.__file__).resolve().parents[2]), env.get("PYTHONPATH", "")]
    )
    with unblocked_signals():
        job = subprocess.Popen(
            [sys.executable, "-c", _STOPPED_MID_COMMAND],
            env=env,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            start_new_session=True,
        )
    try:
        wait_until(
            lambda: pid_file.exists() and pid_file.read_text().strip(), timeout=default_timeout()
        )
        command = int(pid_file.read_text().strip())
        job.send_signal(15)
        out, _err = job.communicate(timeout=default_timeout())
        assert out.strip() == "job_stopped"
        with pytest.raises(ProcessLookupError):
            os.killpg(command, 0)  # the command's session is gone with the job
    finally:
        _reap_group(pid_file)
        if job.poll() is None:
            job.kill()
            job.wait()


#: Stands in for a detached job that ends while a command it started still runs.
_ENDS_WITH_A_COMMAND_LEFT = (
    "import os, subprocess, sys, time\n"
    "from kiro_crew.cloud import host_pod_job as job_mod\n"
    "job_mod.STOP_SECS = 1\n"
    "subprocess.Popen(['sh', '-c', 'trap \"\" TERM; echo $$ > \"$PIDFILE\"; exec sleep 60'])\n"
    "for _ in range(600):\n"
    "    if os.path.exists(os.environ['PIDFILE']) and open(os.environ['PIDFILE']).read().strip():\n"
    "        break\n"
    "    time.sleep(0.05)\n"
    "sys.exit(job_mod.main(['no_such_verb']))\n"
)


def test_a_detached_job_ends_the_commands_it_leaves_as_it_exits(detached, tmp_path) -> None:
    """A command a timeout left (its own children stay when it is killed) does not outlive
    the job: the job ends its group as it exits."""
    pid_file = tmp_path / "command.pid"
    env = {**os.environ, "PIDFILE": str(pid_file), job_mod.UNIT_ENV: job_mod.unit(POD)}
    env["PYTHONPATH"] = os.pathsep.join(
        [str(Path(job_mod.__file__).resolve().parents[2]), env.get("PYTHONPATH", "")]
    )
    with unblocked_signals():
        job = subprocess.Popen(
            [sys.executable, "-c", _ENDS_WITH_A_COMMAND_LEFT],
            env=env,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            start_new_session=True,
        )
    try:
        out, _err = job.communicate(timeout=default_timeout())
        assert job_mod.MARK in out and "invalid_argument" in out
        assert job_mod.read_json(job_mod._files(job_mod.unit(POD), POD)[2])["status"] == 1
        # Nothing of the job's group is left once the host reaped the killed command.
        wait_until(lambda: job_mod.job_stop.members(job_mod, job.pid) == [])
    finally:
        _reap_group(pid_file)
        if job.poll() is None:
            job.kill()
            job.wait()


def _cli(tmp_path: Path, help_text: str, refusal: str = "") -> str:
    """A stub ``kirocrew`` whose ``pod <verb> --help`` prints *help_text*; any other call
    prints *refusal* to stderr and exits 2, as an argparse refusal does."""
    stub = tmp_path / "kirocrew"
    stub.write_text(
        "#!/bin/sh\n"
        f'if [ "$3" = "--help" ]; then echo "{help_text}"; exit 0; fi\n'
        f'echo "{refusal}" >&2; exit 2\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return str(stub)


def _start_on(monkeypatch: pytest.MonkeyPatch, launched: list) -> None:
    """``_start`` with the clone and its checks stubbed: only what decides here runs."""
    monkeypatch.setattr(job_mod, "pods_on_other_upstream", lambda *_a: [])
    monkeypatch.setattr(job_mod, "kept", lambda *_a: [])
    monkeypatch.setattr(job_mod, "reset_job", lambda *_a: None)
    monkeypatch.setattr(job_mod, "launch", lambda *a: launched.append(a))


@pytest.mark.parametrize(
    ("refusal", "pod"), [("timed_out", {"status": "unknown"}), (job_mod.NOT_OWN_POD, {})]
)
def test_a_pod_read_that_fails_reads_unknown_never_down(
    detached, monkeypatch, refusal, pod
) -> None:
    job_mod.write_state(POD, phase="up", commit=COMMIT)
    os.makedirs(os.path.join(job_mod.ROOT, "wt", POD))
    monkeypatch.setattr(job_mod, "kirocrew", lambda: "/bin/true")

    def _own_pod(_bin: str, _name: str) -> dict:
        raise job_mod.JobError(refusal, "")

    monkeypatch.setattr(job_mod, "own_pod", _own_pod)
    seen = job_mod.status(POD)
    assert seen["pod"] == pod and seen["phase"] == "up" and not seen.get("error")
