"""The SSM hand-over (``cloud/ssm_handout.py``): a dashboard token that never reaches Run Command.

What is pinned: the Run Command script holds the token command, a port and a digest,
never the secret; the program it runs on the host hands the token only to the
connection that sends the secret, runs the command only then, hands nothing when the
command failed, and prints the command's output with every token shape replaced; a
host with no Python fails closed and never runs the command; the whole hand-over fits
the caller's budget; a taken port is tried again on another; and both callers,
``cloud.connect.mint_token`` and the Instances SSM mint, take the token from the
hand-over and never parse it out of output.

Nothing reaches AWS: ``ssm.run_command`` runs the script with ``bash`` on this machine
and the forward is the loopback port itself.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.cloud import connect, ssm
from kiro_crew.cloud import ssm_handout as ho
from kiro_crew.config.paths import CONFIG_DIR_NAME
from kiro_crew.instances import ssm_token_mint as sm
from kiro_crew.instances.constants import (
    DEFAULT_CHAINED_MINT_TIMEOUT_SECS,
    MINT_TIMEOUT_CEILING_SECS,
)
from kiro_crew.testing.wait import default_timeout, wait_until

TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJkYXNoIn0.dGVzdC1vbmx5LXNpZ25hdHVyZQ"
#: The token command, which prints the token without spelling it, as ``kirocrew token`` does.
_URL_B64 = base64.b64encode(f"http://localhost:5476/?token={TOKEN}".encode()).decode()
_BARE_B64 = base64.b64encode(TOKEN.encode()).decode()
COMMAND = f"echo {_URL_B64} | base64 -d; echo; echo minted >&2"
BASH = shutil.which("bash") or "/bin/bash"
#: The host side is a POSIX shell, its tools and a Python: a Linux host's, not Windows'.
POSIX_HOST = pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None or shutil.which("python3") is None,
    reason="the host side runs a POSIX shell and python3",
)
#: The tests that start the host program's real Python share one worker, one at a time.
REAL_PROGRAM = pytest.mark.xdist_group("ssm_handout_program")


class _Proc:
    def poll(self) -> Any:
        return None


def _bash(text: str, env: dict | None = None) -> ssm.CommandResult:
    done = subprocess.run(
        [BASH, "-c", text],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        env=env,
    )
    status = "Success" if done.returncode == 0 else "Failed"
    return ssm.CommandResult(status, done.stdout, done.stderr, done.returncode)


@pytest.fixture()
def loopback(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Run Command runs the script here; the forward to the host's port is that port.

    The mint asks for port 0, so the host program binds a port of its own and reports
    it, and the gateway side connects to exactly that port: no other listener is reached.
    """
    seen: dict[str, Any] = {"scripts": []}
    bound = threading.Event()
    real_take = ho.take

    def _run(_target: str, text: str, *_a: Any, **_k: Any) -> ssm.CommandResult:
        seen["scripts"].append(text)
        proc = subprocess.Popen(
            [BASH, "-c", text],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            assert proc.stdout is not None
            first = proc.stdout.readline()
            record = ho.result_line(first)
            seen["port"] = record.get("port")
            bound.set()
            out, err = proc.communicate(timeout=default_timeout())
        finally:
            bound.set()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        status = "Success" if proc.returncode == 0 else "Failed"
        seen["result"] = ssm.CommandResult(status, first + out, err, proc.returncode)
        return seen["result"]

    def _take(target: str, profile: str, region: str, port: int, secret: str, **k: Any) -> str:
        assert bound.wait(default_timeout())
        if not seen.get("port"):
            return ""
        local = int(seen["port"])
        monkeypatch.setattr(ho, "_free_port", lambda: local)
        return real_take(target, profile, region, local, secret, **k)

    monkeypatch.setattr(ho, "HANDOUT_PORTS", (0, 0))

    monkeypatch.setattr(ssm, "run_command", _run)
    monkeypatch.setattr(ho, "take", _take)
    monkeypatch.setattr(ssm, "open_port_forward", lambda *a, **k: _Proc())
    monkeypatch.setattr(ssm, "wait_for_local_port", lambda *a, **k: True)
    monkeypatch.setattr(ssm, "kill_port_forward", lambda _p: None)
    return seen


@POSIX_HOST
@REAL_PROGRAM
def test_the_token_crosses_the_forward_and_never_the_command(loopback) -> None:
    got = ho.mint("i-0abc", COMMAND, "dev", "us-west-2")
    assert got.token == TOKEN and got.handed_over
    text = loopback["scripts"][-1]
    result = loopback["result"]
    assert TOKEN not in text and TOKEN not in result.stdout and TOKEN not in result.stderr
    assert "?token=<handed-over>" in result.stdout and "minted" in result.stderr
    assert ho.result_line(result.stdout) == {"code": 0, "handed": True}
    assert result.ok


@POSIX_HOST
@REAL_PROGRAM
def test_a_bare_token_in_the_output_never_reaches_the_history(loopback) -> None:
    """A launcher that prints the token outside a URL: nothing to hand, nothing kept."""
    command = f"echo {_BARE_B64} | base64 -d; echo; echo {_BARE_B64} | base64 -d >&2"
    got = ho.mint("i-0abc", command)
    result = loopback["result"]
    assert got.token == ""
    assert TOKEN not in result.stdout and TOKEN not in result.stderr
    assert "<handed-over>" in result.stdout and "<handed-over>" in result.stderr


@POSIX_HOST
@REAL_PROGRAM
def test_output_without_a_final_newline_keeps_the_result_line(loopback) -> None:
    got = ho.mint("i-0abc", f"echo {_URL_B64} | base64 -d")
    assert got.token == TOKEN
    assert ho.result_line(loopback["result"].stdout) == {"code": 0, "handed": True}


@POSIX_HOST
@REAL_PROGRAM
def test_a_failed_token_command_hands_nothing_over(loopback) -> None:
    got = ho.mint("i-0abc", COMMAND + "; exit 3")
    result = loopback["result"]
    assert got.token == "" and result.exit_code == 3
    assert ho.result_line(result.stdout) == {"code": 3, "handed": False}
    assert TOKEN not in result.stdout and "?token=<handed-over>" in result.stdout


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the host binds over TIME_WAIT on Linux only"
)
@POSIX_HOST
@REAL_PROGRAM
def test_a_mint_binds_a_port_an_earlier_hand_over_left_in_time_wait(loopback, monkeypatch) -> None:
    """A hand-over that closed its connection first leaves its port in ``TIME_WAIT``.

    A later mint that draws that port must still bind it, not answer ``port_busy``.
    """
    port = _port_in_time_wait()
    monkeypatch.setattr(ho, "HANDOUT_PORTS", (port, port))
    got = ho.mint("i-0abc", COMMAND)
    assert ho.result_line(loopback["result"].stdout) == {"code": 0, "handed": True}
    assert got.token == TOKEN and got.handed_over


def _binds_without_reuse(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
        return True


def _port_in_time_wait() -> int:
    """A free port the kernel picks, left in ``TIME_WAIT`` with no listener, as a closed
    hand-over leaves its own: the listener's side closes first."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port)) as client:
            conn, _ = srv.accept()
            conn.close()
            client.recv(1)
    wait_until(lambda: not _binds_without_reuse(port), timeout=default_timeout())
    return port


def _listening_port(proc: subprocess.Popen) -> int:
    """The port the host program reports it bound, from its first result line."""
    assert proc.stdout is not None
    first = proc.stdout.readline()
    assert first.startswith(ho.MARK), first
    return int(json.loads(first[len(ho.MARK) :])["port"])


@POSIX_HOST
@REAL_PROGRAM
def test_only_the_secret_gets_the_token_and_runs_the_command(tmp_path) -> None:
    secret = "ab" * 32
    command = f"echo once >> ran; {COMMAND}"
    text = ho.script(
        command, 0, hashlib.sha256(secret.encode()).hexdigest(), wait=default_timeout()
    )
    proc = subprocess.Popen(
        [BASH, "-c", text],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        cwd=tmp_path,
    )
    try:
        port = _listening_port(proc)
        answers, proofs = [], []
        for attempt in ("cd" * 32, secret):
            with socket.create_connection(("127.0.0.1", port), timeout=default_timeout()) as sock:
                sock.settimeout(default_timeout())
                proofs.append(sock.makefile("rb").readline().strip())
                sock.sendall(attempt.encode() + b"\n")
                sock.settimeout(default_timeout())
                answers.append(sock.recv(8192))
        out, _err = proc.communicate(timeout=default_timeout())
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    digest = hashlib.sha256(secret.encode()).hexdigest()
    assert proofs == [ho.listener_proof(digest).encode()] * 2
    assert answers[0] == b"" and answers[1].strip() == TOKEN.encode()
    assert (tmp_path / "ran").read_text(encoding="utf-8") == "once\n"
    assert TOKEN not in out and ho.handed_over(out)


def test_a_listener_without_the_proof_never_gets_the_secret(monkeypatch) -> None:
    """Whatever held the port before the hand-over (it answers ``port_busy``) learns nothing."""
    got: list[bytes] = []
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        port = srv.getsockname()[1]

        def _serve() -> None:
            srv.settimeout(default_timeout())
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                conn.sendall("not-the-proof \u00e9\n".encode("utf-8"))
                conn.settimeout(default_timeout())
                try:
                    got.append(conn.recv(4096))
                except OSError:
                    pass

        server = threading.Thread(target=_serve, daemon=True)
        server.start()
        monkeypatch.setattr(ho, "_free_port", lambda: port)
        monkeypatch.setattr(ssm, "open_port_forward", lambda *a, **k: _Proc())
        monkeypatch.setattr(ssm, "wait_for_local_port", lambda *a, **k: True)
        monkeypatch.setattr(ssm, "kill_port_forward", lambda _p: None)
        calls = iter([True, False])
        secret = "ab" * 32
        token = ho.take(  # flake-ok: the loop ends on running(), the deadline only bounds it
            "i-0abc",
            "",
            "",
            port,
            secret,
            running=lambda: next(calls, False),
            deadline=time.monotonic() + default_timeout(),
        )
        server.join(default_timeout())
        assert not server.is_alive()
    assert token == ""
    assert all(secret.encode() not in chunk for chunk in got)


def _bare_path(tmp_path: Path) -> Path:
    """A ``PATH`` directory with the tools the script uses and no Python at all."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("base64", "readlink", "head", "dirname", "bash", "touch"):
        found = shutil.which(tool)
        assert found, tool
        os.symlink(found, bin_dir / tool)
    return bin_dir


def _python_found(snippet: str, path: Path, home: Path) -> str:
    result = _bash(
        snippet + 'printf "%s\\n" "$KCHO_PY"\n', env={"PATH": str(path), "HOME": str(home)}
    )
    assert result.ok, result.stderr
    return result.stdout.strip()


def _stub_python(path: Path) -> Path:
    """An executable that passes the script's version check without starting Python."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _venv_launcher(where: Path, interp: Path | None = None) -> Path:
    """A launcher whose ``#!`` line names *interp*, as a virtual environment's."""
    where.mkdir(parents=True)
    interp = _stub_python(interp or where / "interp")
    launcher = where / "kirocrew"
    launcher.write_text(f"#!{interp}\nimport sys\n", encoding="utf-8")
    launcher.chmod(0o755)
    return launcher


@POSIX_HOST
def test_python3_on_path_comes_first(tmp_path) -> None:
    bin_dir = _bare_path(tmp_path)
    _stub_python(bin_dir / "python3")
    _stub_python(bin_dir / "python3.11")
    assert _python_found(ho.find_python(("kirocrew",)), bin_dir, tmp_path) == str(
        bin_dir / "python3"
    )


@POSIX_HOST
def test_the_launchers_own_interpreter_is_found_from_its_first_line(tmp_path) -> None:
    bin_dir = _bare_path(tmp_path)
    launcher = _venv_launcher(tmp_path / "home" / "tool" / "bin")
    (tmp_path / "home" / ".local" / "bin").mkdir(parents=True)
    os.symlink(launcher, tmp_path / "home" / ".local" / "bin" / "kirocrew")
    launchers = ("kirocrew", "$HOME/.local/bin/kirocrew")
    found = _python_found(ho.find_python(launchers), bin_dir, tmp_path / "home")
    assert found == str(launcher.parent / "interp")


@POSIX_HOST
def test_a_launcher_path_with_a_space_is_found(tmp_path) -> None:
    """Every ``remote_bin`` the Instances layer accepts, spaces and ``~`` included."""
    bin_dir = _bare_path(tmp_path)
    interp = tmp_path / "py" / "bin" / "python3.12"
    _venv_launcher(tmp_path / "home" / "Kiro Tools~1" / "bin", interp)
    launchers = ("$HOME/Kiro Tools~1/bin/kirocrew",)
    found = _python_found(ho.find_python(launchers), bin_dir, tmp_path / "home")
    assert found == str(interp)


@POSIX_HOST
def test_the_gateways_run_marker_names_the_launcher(tmp_path) -> None:
    """With no Python on ``PATH``, the launcher the gateway on the port recorded is read."""
    bin_dir = _bare_path(tmp_path)
    home = tmp_path / "home"
    launcher = _venv_launcher(tmp_path / "elsewhere" / "venv" / "bin")
    run = home / CONFIG_DIR_NAME / "run"
    run.mkdir(parents=True)
    (run / "gateway-5476.bin").write_text(f"{launcher}\n", encoding="utf-8")
    assert _python_found(ho.find_python(("kirocrew",)), bin_dir, home) == ""
    found = _python_found(ho.find_python(("kirocrew",), marker_port=5476), bin_dir, home)
    assert found == str(launcher.parent / "interp")


@POSIX_HOST
def test_a_pointer_counts_only_as_the_token_commands_prelude_counts_it(tmp_path) -> None:
    """A ``.home`` pointer whose home lost its marker names no launcher."""
    bin_dir = _bare_path(tmp_path)
    home = tmp_path / "home"
    launcher = _venv_launcher(tmp_path / "other" / "venv" / "bin")
    pointed = tmp_path / "pointed-home"
    run = home / CONFIG_DIR_NAME / "run"
    run.mkdir(parents=True)
    (run / "gateway-5476.home").write_text(f"{pointed}\n{launcher}\n", encoding="utf-8")
    snippet = ho.find_python(("kirocrew",), marker_port=5476)
    assert _python_found(snippet, bin_dir, home) == ""
    (pointed / "run").mkdir(parents=True)
    (pointed / "run" / "gateway-5476.bin").write_text(f"{launcher}\n", encoding="utf-8")
    assert _python_found(snippet, bin_dir, home) == str(launcher.parent / "interp")


@POSIX_HOST
def test_a_python_beside_the_launcher_is_found(tmp_path) -> None:
    bin_dir = _bare_path(tmp_path)
    venv = tmp_path / "venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "kirocrew").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (venv / "kirocrew").chmod(0o755)
    _stub_python(venv / "python3")
    os.symlink(venv / "kirocrew", bin_dir / "kirocrew")
    found = _python_found(ho.find_python(("kirocrew",)), bin_dir, tmp_path)
    assert found == str(venv / "python3")


@POSIX_HOST
def test_an_env_shebang_names_the_interpreter_on_path(tmp_path) -> None:
    bin_dir = _bare_path(tmp_path)
    venv = tmp_path / "tool" / "bin"
    venv.mkdir(parents=True)
    (venv / "kirocrew").write_text("#!/usr/bin/env python -u\nimport sys\n", encoding="utf-8")
    (venv / "kirocrew").chmod(0o755)
    _stub_python(bin_dir / "python")
    found = _python_found(ho.find_python((str(venv / "kirocrew"),)), bin_dir, tmp_path)
    assert found == str(bin_dir / "python")


@POSIX_HOST
def test_a_versioned_python3_on_path_comes_last(tmp_path) -> None:
    bin_dir = _bare_path(tmp_path)
    _stub_python(bin_dir / "python3.11")
    found = _python_found(ho.find_python(ho.default_launchers()), bin_dir, tmp_path)
    assert found == str(bin_dir / "python3.11")


def test_the_instances_script_fits_a_windows_batch_command_line() -> None:
    """``aws.cmd`` runs through cmd.exe, whose command line stops at 8,191 characters."""
    from kiro_crew.instances import token_mint as tm

    command = tm.build_remote_command("", sm._token_subcommand("20h", 5476, 7777), marker_port=5476)
    text = ho.script(command, 49999, "0" * 64, wait=120, marker_port=5476)
    assert len(ssm._wrap_remote_command(text, "ec2-user")) < 7000


def test_a_launcher_name_off_its_charset_is_refused() -> None:
    for bad in ('kirocrew"; id; "', "$(id)", "a`id`", "$PATH/kirocrew", "", "a" * 513):
        with pytest.raises(ValueError):
            ho.find_python((bad,))


@POSIX_HOST
def test_a_host_with_no_python_fails_closed_and_never_runs_the_command(
    tmp_path, monkeypatch
) -> None:
    bin_dir = _bare_path(tmp_path)
    ran = tmp_path / "ran"
    command = f"touch {shlex.quote(str(ran))}; {COMMAND}"
    text = ho.script(command, 49123, "0" * 64)
    result = _bash(text, env={"PATH": str(bin_dir), "HOME": str(tmp_path)})
    assert result.exit_code == ho.NO_PYTHON_EXIT and not ran.exists()
    assert TOKEN not in result.stdout and TOKEN not in result.stderr
    assert ho.result_line(result.stdout) == {"code": ho.NO_PYTHON, "handed": False}
    monkeypatch.setattr(ssm, "run_command", lambda *a, **k: result)
    monkeypatch.setattr(ho, "take", lambda *a, **k: "")
    with pytest.raises(ho.NoPython) as caught:
        ho.mint("i-0abc", command)
    assert str(caught.value) == ho.NO_PYTHON_SENTENCE
    with pytest.raises(ho.NoPython):
        connect.mint_token("i-0abc", "dev")


def test_connect_reports_the_missing_python_and_opens_nothing(monkeypatch) -> None:
    monkeypatch.setattr(ssm, "require_session_manager_plugin", lambda: None)
    monkeypatch.setattr(ssm, "port_is_free", lambda *a, **k: True)
    monkeypatch.setattr(ssm, "open_port_forward", lambda *a, **k: _Proc())
    monkeypatch.setattr(ssm, "wait_for_local_port", lambda *a, **k: True)
    monkeypatch.setattr(connect, "_terminate", lambda _p: None)

    def _no_python(*_a: Any, **_k: Any) -> str:
        raise ho.NoPython()

    monkeypatch.setattr(connect, "mint_token", _no_python)
    conn = connect.connect("i-0abc", "dev", open_browser=False)
    assert not conn.ready and conn.url == "" and conn.error == ho.NO_PYTHON_SENTENCE


def test_the_instances_mint_reports_the_missing_python(monkeypatch) -> None:
    async def _call(*_a: Any, **_k: Any) -> ho.Handout:
        raise ho.NoPython()

    monkeypatch.setattr(sm, "_handout_over_ssm", _call)
    with pytest.raises(sm.TokenMintError) as caught:
        asyncio.run(sm.mint_remote_token_ssm("i-0123456789abcdef0"))
    assert str(caught.value).startswith(ho.NO_PYTHON_SENTENCE)


def test_the_instances_mint_looks_for_python_where_its_command_runs(monkeypatch) -> None:
    """A custom ``remote_bin`` alone; otherwise the port's run marker, then the candidates."""
    seen: dict[str, Any] = {}

    async def _call(*args: Any, **_k: Any) -> ho.Handout:
        seen["launchers"], seen["marker_port"] = args[-2], args[-1]
        return ho.Handout(TOKEN, ssm.CommandResult("Success", "", "", 0), True)

    monkeypatch.setattr(sm, "_handout_over_ssm", _call)
    asyncio.run(
        sm.mint_remote_token_ssm(
            "i-0123456789abcdef0", remote_bin="~/opt/Kiro Crew/kirocrew", remote_port=5480
        )
    )
    assert seen == {"launchers": ("$HOME/opt/Kiro Crew/kirocrew",), "marker_port": None}
    asyncio.run(sm.mint_remote_token_ssm("i-0123456789abcdef0", remote_port=5480))
    assert seen == {"launchers": ho.default_launchers(), "marker_port": 5480}


def test_the_instances_mint_fits_the_hand_over_in_its_budget(monkeypatch) -> None:
    """One budget for the whole hand-over, so a chained mint's budget still outlasts it."""
    seen: dict[str, Any] = {}

    def _mint(*_a: Any, **k: Any) -> ho.Handout:
        seen.update(k)
        return ho.Handout(TOKEN, ssm.CommandResult("Success", "", "", 0), True)

    monkeypatch.setattr(ho, "mint", _mint)
    asyncio.run(
        sm.mint_remote_token_ssm(  # flake-ok: a value passed through, nothing waits on it
            "i-0123456789abcdef0", timeout_secs=MINT_TIMEOUT_CEILING_SECS
        )
    )
    assert seen["total_wait"] == int(MINT_TIMEOUT_CEILING_SECS)
    assert MINT_TIMEOUT_CEILING_SECS + 15 <= DEFAULT_CHAINED_MINT_TIMEOUT_SECS


def test_the_mint_hands_its_budget_to_every_part(monkeypatch) -> None:
    seen: dict[str, Any] = {}

    def _run(_target: str, text: str, *_a: Any, **k: Any) -> ssm.CommandResult:
        seen["text"], seen["total_wait"] = text, k["total_wait"]
        return ssm.CommandResult("Success", ho.MARK + '{"code": 0, "handed": true}\n', "", 0)

    def _take(*_a: Any, deadline: float, **_k: Any) -> str:
        seen["deadline"] = deadline
        return TOKEN

    # The module's clock stands still, so the budget it hands on is exactly the one given.
    clock = types.SimpleNamespace(monotonic=lambda: 1000.0, time=time.time, sleep=time.sleep)
    monkeypatch.setattr(ho, "time", clock)
    monkeypatch.setattr(ssm, "run_command", _run)
    monkeypatch.setattr(ho, "take", _take)
    got = ho.mint("i-0abc", COMMAND, total_wait=117)
    assert got.token == TOKEN and seen["total_wait"] == 117 and seen["deadline"] == 1117.0
    assert " 117 " in seen["text"].rsplit("\n", 2)[-2]


def test_the_script_holds_a_digest_and_no_secret(monkeypatch) -> None:
    seen: dict[str, Any] = {}

    def _run(_target: str, text: str, *_a: Any, **_k: Any) -> ssm.CommandResult:
        seen["text"] = text
        return ssm.CommandResult("Success", ho.MARK + '{"code": 0, "handed": true}\n', "", 0)

    def _take(target, profile, region, port, secret, **_k) -> str:
        seen["secret"], seen["port"] = secret, port
        return TOKEN

    monkeypatch.setattr(ssm, "run_command", _run)
    monkeypatch.setattr(ho, "take", _take)
    got = ho.mint("i-0abc", COMMAND)
    assert got == ho.Handout(TOKEN, got.result, True)
    assert seen["secret"] not in seen["text"]
    assert hashlib.sha256(seen["secret"].encode()).hexdigest() in seen["text"]
    low, high = ho.HANDOUT_PORTS
    assert low <= seen["port"] <= high and str(seen["port"]) in seen["text"]


def test_a_taken_port_is_tried_again_with_a_new_secret(monkeypatch) -> None:
    busy = ssm.CommandResult("Failed", ho.MARK + '{"code": "port_busy", "handed": false}\n', "", 75)
    done = ssm.CommandResult("Success", ho.MARK + '{"code": 0, "handed": true}\n', "", 0)
    answers = [busy, done]
    secrets_seen: list[str] = []

    monkeypatch.setattr(ssm, "run_command", lambda *a, **k: answers.pop(0))

    def _take(target, profile, region, port, secret, **_k) -> str:
        secrets_seen.append(secret)
        return "" if len(secrets_seen) == 1 else TOKEN

    monkeypatch.setattr(ho, "take", _take)
    got = ho.mint("i-0abc", COMMAND)
    assert got.token == TOKEN and len(set(secrets_seen)) == 2 and not answers


def test_each_try_takes_a_port_not_tried_yet(monkeypatch) -> None:
    busy = ssm.CommandResult("Failed", ho.MARK + '{"code": "port_busy", "handed": false}\n', "", 75)
    ports: list[int] = []
    monkeypatch.setattr(ho, "HANDOUT_PORTS", (49100, 49102))
    monkeypatch.setattr(ssm, "run_command", lambda *a, **k: busy)

    def _take(target, profile, region, port, secret, **_k) -> str:
        ports.append(port)
        return ""

    monkeypatch.setattr(ho, "take", _take)
    assert ho.mint("i-0abc", COMMAND).token == ""
    assert sorted(ports) == [49100, 49101, 49102]


def test_a_reply_counts_only_when_the_host_says_it_handed_it(monkeypatch) -> None:
    out = ho.MARK + '{"code": 0, "handed": false}\n'
    monkeypatch.setattr(
        ssm, "run_command", lambda *a, **k: ssm.CommandResult("Success", out, "", 0)
    )
    monkeypatch.setattr(ho, "take", lambda *a, **k: TOKEN)
    assert ho.mint("i-0abc", COMMAND).token == ""


def test_connect_takes_the_handed_over_token_and_never_parses_output(monkeypatch) -> None:
    out = ho.MARK + '{"code": 0, "handed": false}\nhttp://x/?token=<handed-over>\n'
    monkeypatch.setattr(
        ho,
        "mint",
        lambda *a, **k: ho.Handout("", ssm.CommandResult("Success", out, "", 0), True),
    )
    assert connect.mint_token("i-0abc", "dev") == ""
    monkeypatch.setattr(
        ho,
        "mint",
        lambda *a, **k: ho.Handout(TOKEN, ssm.CommandResult("Success", out, "", 0), True),
    )
    assert connect.mint_token("i-0abc", "dev") == TOKEN


def _handout(got: ho.Handout):
    async def _call(*_a: Any, **_k: Any) -> ho.Handout:
        return got

    return _call


@pytest.mark.parametrize(
    ("got", "expected"),
    [
        (ho.Handout(TOKEN, ssm.CommandResult("Success", "", "", 0), True), TOKEN),
        (ho.Handout("", ssm.CommandResult("Success", f"?token={TOKEN}\n", "", 0), False), None),
        (ho.Handout(TOKEN, ssm.CommandResult("Failed", "", "boom", 3), True), None),
    ],
)
def test_the_instances_mint_takes_the_handed_over_token(monkeypatch, got, expected) -> None:
    """Only the hand-over's token counts, never one in the output, and never on a failed run."""
    monkeypatch.setattr(sm, "_handout_over_ssm", _handout(got))
    if expected is None:
        with pytest.raises(sm.TokenMintError):
            asyncio.run(sm.mint_remote_token_ssm("i-0123456789abcdef0"))
        return
    assert asyncio.run(sm.mint_remote_token_ssm("i-0123456789abcdef0")) == expected


def test_the_instances_mint_never_parses_a_hand_overs_output(monkeypatch) -> None:
    out = ho.MARK + '{"code": 0, "handed": false}\nhttp://x/?token=<handed-over>\n'
    got = ho.Handout("", ssm.CommandResult("Success", out, "", 0), True)
    monkeypatch.setattr(sm, "_handout_over_ssm", _handout(got))
    with pytest.raises(sm.TokenMintError):
        asyncio.run(sm.mint_remote_token_ssm("i-0123456789abcdef0"))


def test_the_program_is_plain_standard_library() -> None:
    compile(ho.PROGRAM, "<handout>", "exec")
    assert "kiro_crew" not in ho.PROGRAM
