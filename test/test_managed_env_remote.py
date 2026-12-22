"""ssh to a managed environment, its scripts, its ssh config block and the ProxyCommand."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
from email.message import Message
from typing import Any

import pytest

from conftest import host_abs
from kiro_crew.managed_env import install, machine, mint_and_attach, remote, ssh_config
from kiro_crew.managed_env.settings import Cell
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.usefixtures("keep_interpreter_signals")

HOST = "crew-sbx-env-001"


class Runner:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[tuple[list, str]] = []

    def __call__(self, argv, stdin, timeout):
        self.calls.append((argv, stdin))
        rc, out, err = self.answers.pop(0)
        return subprocess.CompletedProcess(argv, rc, out, err)


# ---- remote ------------------------------------------------------------------------------


def test_the_script_goes_on_stdin_and_the_alias_is_checked():
    run = Runner((0, "ok", "Warning: Permanently added x"))
    res = remote.run_script(
        HOST, "echo hi", timeout=FALLBACK_TIMEOUT_SECS, env={"EXAMPLE": "a b"}, runner=run
    )
    argv, stdin = run.calls[0]
    assert argv[-2:] == [HOST, "sh -s"] and "echo hi" in stdin and "export EXAMPLE='a b'" in stdin
    assert res.ok and res.stderr == ""
    with pytest.raises(ValueError):
        remote.run_script("other-host", "x", timeout=FALLBACK_TIMEOUT_SECS, runner=run)
    with pytest.raises(ValueError):
        remote.run_script(HOST, "x", timeout=FALLBACK_TIMEOUT_SECS, env={"PATH": "/x"}, runner=run)


@pytest.mark.skipif(sys.platform == "win32", reason="the scripts run in a POSIX sh")
def test_every_script_first_loads_the_environments_proxy_settings(tmp_path):
    run = Runner((0, "", ""))
    remote.run_script(HOST, "echo hi", timeout=FALLBACK_TIMEOUT_SECS, runner=run)
    _, stdin = run.calls[0]
    block = stdin.split("\nexport PATH=", 1)[0]
    assert "/proc/1/environ" in block
    assert stdin.startswith(block + "\nexport PATH=")
    proxies = {
        "https_proxy": "http://proxy.example:3128",
        "HTTPS_PROXY": "http://secure.example:3128",
        "http_proxy": "http://proxy.example:8080",
        "HTTP_PROXY": r"http://upper.example:8081/a\b?x=$literal&y='q'",
        "all_proxy": "socks5h://all.example:1080",
        "ALL_PROXY": r"socks5h://upper-all.example:1081/a\b?x=$all&y='q'",
        "no_proxy": "localhost, .example",
        "NO_PROXY": "",
    }
    environ = tmp_path / "environ"
    environ.write_bytes(
        b"PATH=/from-pid1\0PID1_ONLY=ignore\0"
        + b"".join(f"{key}={value}\0".encode() for key, value in proxies.items())
    )

    def sh(env, source=environ, probe="env"):
        script = block.replace("/proc/1/environ", shlex.quote(str(source)))
        res = subprocess.run(
            ["sh", "-s"],
            input="set -eu\n" + script + '\n[ "${_crew_proxy+set}" != set ]\n' + probe + "\n",
            env={"PATH": os.defpath, **env},
            cwd=tmp_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
            check=True,
        )
        assert res.stderr == ""
        return res.stdout

    def proxy_values(env):
        values = dict(line.split("=", 1) for line in sh(env).splitlines())
        assert values["PATH"] == os.defpath and "PID1_ONLY" not in values
        return {key: values[key] for key in proxies if key in values}

    assert proxy_values({}) == proxies
    assert proxy_values(dict.fromkeys(proxies, "")) == dict.fromkeys(proxies, "")
    # Any existing member keeps the entire shell configuration, including absent members.
    for key in proxies:
        assert proxy_values({key: "from-shell"}) == {key: "from-shell"}
        assert proxy_values({key: ""}) == {key: ""}
    # Embedded newlines never create records, and proxy values must be single-line.
    for record in (
        b"CONFIG=line1\nhttps_proxy=http://evil.example:1\0",
        b"https_proxy=http://proxy.example:1\nhttps_proxy=http://evil.example:1\0",
    ):
        environ.write_bytes(record)
        assert proxy_values({}) == {}
        environ.write_bytes(b"https_proxy=http://real.example:3128\0" + record)
        assert proxy_values({}) == {"https_proxy": "http://real.example:3128"}
    absent = "\n".join(f'[ "${{{key}+set}}" != set ]' for key in proxies)
    assert sh({}, source=tmp_path / "missing", probe=absent) == ""
    assert sh({}, source=tmp_path, probe=absent) == ""


@pytest.mark.parametrize(
    "first, retry, calls",
    [
        ((255, "", ""), True, 2),  # a lone 255 on an idempotent script: once more
        ((255, "", "mint-and-attach: Stopped."), True, 1),  # a failed mint: never again
        ((255, "", ""), False, 1),
        ((1, "", ""), True, 1),
    ],
)
def test_a_lone_255_is_tried_once_more(first, retry, calls):
    run = Runner(first, (0, "done", ""))
    remote.run_script(HOST, "x", timeout=FALLBACK_TIMEOUT_SECS, runner=run, retry=retry)
    assert len(run.calls) == calls


def test_a_transport_failure_is_a_255_result():
    def boom(argv, stdin, timeout):
        raise subprocess.TimeoutExpired(argv, timeout)

    res = remote.run_script(HOST, "x", timeout=FALLBACK_TIMEOUT_SECS, runner=boom)
    assert res.returncode == 255 and res.timed_out


def test_the_alias_round_trips():
    assert remote.sandbox_id_from_host(remote.ssh_host_for("env-001")) == "env-001"
    assert remote.sandbox_id_from_host("crew-sbx-../x") == ""
    with pytest.raises(ValueError):
        remote.ssh_host_for("a b")


# ---- install, hook, machine mode ----------------------------------------------------------


def test_the_hook_clears_credentials_before_it_starts_anything():
    text = install.hook_text(["EXAMPLE_TOKEN"])
    lines = text.splitlines()
    first = next(i for i, ln in enumerate(lines) if ln and not ln.startswith("#"))
    assert lines[first].startswith("unset ") and "AWS_SECRET_ACCESS_KEY" in lines[first]
    assert "EXAMPLE_TOKEN" in lines[first]
    assert text.index(machine.ROUTE_CHECK) < text.index("setsid nohup")
    with pytest.raises(install.InstallError):
        install.hook_text(["BAD NAME; rm -rf /"])


@pytest.mark.skipif(sys.platform == "win32", reason="runs the hook under sh")
def test_the_hook_starts_nothing_off_machine_mode(tmp_path):
    # A relative root, so a temp dir with a space never lands in the hook's unquoted paths.
    text = install.hook_text().replace(remote.ROOT, ".")
    (tmp_path / "hook").write_text(text, encoding="utf-8")
    res = subprocess.run(
        ["sh", "hook"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert res.returncode == install.LAUNCHER_FAILED_EXIT
    assert install.hook_state(res.returncode, res.stdout) == "failed"


def test_hook_states():
    for word in ("started", "alive", "not_machine", "needs_signin"):
        assert install.hook_state(0, f"{install.HOOK_NAME}: {word}\n") == word
    assert install.hook_state(1, "") == "failed"


def test_machine_mode_turns_on_last_and_quotes_every_value():
    cell = Cell("https://a.example", "https://b.example", "ex-test-1", "/t", ("A", "B"))
    keys = [k for k, _ in machine.config_args(cell)]
    assert keys[0] == "dashboard.feature_previews.crew_client" and keys[-1] == "agent.kas_auth"
    assert machine.config_script(cell).rstrip().endswith(f"echo '{machine.CONFIG_DONE}'")
    assert machine.account_type('noise\n{"accountType": "machine"}\n') == "machine"
    assert machine.account_type("not json") == ""


def test_the_install_script_uses_the_public_installer_on_projects():
    script = install.install_script()
    assert install.PUBLIC_URL in script and f"KIROCREW_HOME={install.CREW_HOME}" in script


def test_the_install_script_follows_this_crews_channel(monkeypatch, tmp_path):
    monkeypatch.setattr(install, "data_home", lambda: tmp_path)
    monkeypatch.setattr(install, "policy_release_channel", lambda: "")
    monkeypatch.setattr(install, "release_channel", lambda: "insider")
    (tmp_path / "channel").write_text("insider\n", encoding="utf-8")
    assert '"$cli" $sp --channel insider\n' in install.install_script()
    with pytest.raises(install.InstallError):
        install.install_script("nightly; id")


def test_a_source_checkout_with_no_channel_file_sends_the_box_to_nightly(monkeypatch, tmp_path):
    monkeypatch.setattr(install, "data_home", lambda: tmp_path)
    monkeypatch.setattr(install, "policy_release_channel", lambda: "")
    monkeypatch.setattr(install, "_runs_from_source_checkout", lambda _dir: True)
    assert install.box_channel() == "nightly"
    assert '"$cli" $sp --channel nightly\n' in install.install_script()


def test_a_wheel_install_with_no_channel_file_sends_the_box_to_its_own_channel(
    monkeypatch, tmp_path
):
    # A direct-wheel or ``uv tool install`` Crew writes no channel file; it follows stable.
    monkeypatch.setattr(install, "data_home", lambda: tmp_path)
    monkeypatch.setattr(install, "policy_release_channel", lambda: "")
    monkeypatch.setattr(install, "_runs_from_source_checkout", lambda _dir: False)
    monkeypatch.setattr(install, "release_channel", lambda: "stable")
    assert install.box_channel() == "stable"


def _run_install_head(tmp_path, curl_body: str, good: bool = True) -> subprocess.CompletedProcess:
    """Run the install step up to the installer, on a PATH of fakes only."""
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("mktemp", "rm", "mkdir", "sh", "timeout", "sed", "chmod"):
        (tools / name).symlink_to(shutil.which(name) or name)
    fakes = {
        tools / "curl": curl_body,
        tools / "python3.12": "exit 127",  # a version-manager shim that finds nothing
        tools / "python3": "exit 1",  # too old
    }
    # A quote and a command substitution in the path must neither break nor run.
    pyenv = tmp_path / "py'env $(touch pwned)"
    if good:  # the probe's output goes to /dev/null, so printing keeps it passing
        fakes[pyenv / "versions" / "3.12.9" / "bin" / "python3"] = 'echo "good-python $0 $*"'
    for path, body in fakes.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
    head = install.install_script("insider").split("printf %s ", 1)[0]
    return subprocess.run(
        ["/bin/sh", "-c", head.replace(remote.ROOT, shlex.quote(str(tmp_path)))],
        env={
            "PATH": str(tools),
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "PYENV_ROOT": str(pyenv),
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="runs the install step under sh")
def test_the_install_step_skips_a_shim_and_runs_the_installer_on_a_real_python(tmp_path):
    fake_cli = (
        'echo "args=$*"; echo "first=${PATH%%:*}"; '
        'for n in python3.12 python3.13 python3; do $n -m venv "a b"; done'
    )
    res = _run_install_head(tmp_path, f"printf '%s\\n' '{fake_cli}' > \"$3\"")
    good = tmp_path / "py'env $(touch pwned)" / "versions" / "3.12.9" / "bin" / "python3"
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    first = lines[2].removeprefix("first=")
    assert lines == [
        f"python={good}",
        "args=--system-python --channel insider",
        f"first={first}",
        f"good-python {good} -m venv a b",
        f"good-python {good} -m venv a b",
        f"good-python {good} -m venv a b",
    ]
    # Each by-name wrapper shadows the shim in tools and execs the real path. The folder is
    # on /projects and outlives the step, so the path venv and pipx record stays live.
    pybin = tmp_path / ".crew" / "python-bin"
    assert first == str(pybin) and pybin.is_dir()
    quoted = "'" + str(good).replace("'", "'\"'\"'") + "'"
    for n in ("python3.12", "python3.13", "python3"):
        wrapper = pybin / n
        assert wrapper.read_text(encoding="utf-8") == f'#!/bin/sh\nexec {quoted} "$@"\n'
        assert os.access(wrapper, os.X_OK)
    assert not (tmp_path / "pwned").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="runs the install step under sh")
def test_with_no_usable_python_the_installer_runs_its_own_default(tmp_path):
    fake_cli = 'echo "args=$*"'
    res = _run_install_head(tmp_path, f"printf '%s\\n' '{fake_cli}' > \"$3\"", good=False)
    assert res.returncode == 0, res.stderr
    assert res.stdout.splitlines() == ["args=--channel insider"]


@pytest.mark.skipif(sys.platform == "win32", reason="runs the install step under sh")
def test_a_failed_download_stops_the_step_with_curls_own_exit(tmp_path):
    res = _run_install_head(tmp_path, "echo 'curl: (22) error: 403' >&2; exit 22")
    assert res.returncode == 22
    assert "args=" not in res.stdout and "curl: (22)" in res.stderr


# ---- ssh config ---------------------------------------------------------------------------


def test_the_ssh_block_is_idempotent_and_keeps_the_rest(tmp_path):
    cfg = tmp_path / "config"
    cfg.write_text("Host other\n  User me\n", encoding="utf-8")
    assert ssh_config.ensure_block(cfg, sys.executable) is True
    assert ssh_config.ensure_block(cfg, sys.executable) is False
    text = cfg.read_text(encoding="utf-8")
    assert text.endswith("Host other\n  User me\n") and text.count(ssh_config.BEGIN) == 1


def test_the_ssh_block_escapes_interpreter_percent_tokens():
    block = ssh_config.render_block(host_abs("opt", "crew%", "bin", "python"))
    proxy = next(line for line in block.splitlines() if line.startswith("  ProxyCommand "))
    assert host_abs("opt", "crew%%", "bin", "python") in proxy
    assert proxy.endswith(" %n")


@pytest.mark.parametrize("os_name, quote", [("nt", '"'), ("posix", "'")])
def test_the_ssh_block_quotes_the_interpreter_for_the_hosts_ssh(monkeypatch, os_name, quote):
    # Windows OpenSSH starts the ProxyCommand with CreateProcessW, which reads no single quotes.
    python, written = host_abs("crew test%", "python"), host_abs("crew test%%", "python")
    monkeypatch.setattr(ssh_config.os, "name", os_name)
    block = ssh_config.render_block(python)
    assert f"  ProxyCommand {quote}{written}{quote} -P -m {ssh_config._MODULE} %n\n" in block


def test_a_percent_interpreter_block_is_current_and_idempotent(tmp_path):
    cfg = tmp_path / "config"
    python = host_abs("opt", "crew%", "bin", "python")
    assert ssh_config.ensure_block(cfg, python)
    assert host_abs("opt", "crew%%", "bin", "python") in cfg.read_text(encoding="utf-8")
    assert ssh_config.block_current(cfg, python)
    assert not ssh_config.ensure_block(cfg, python)


def test_a_damaged_ssh_block_is_refused(tmp_path):
    cfg = tmp_path / "config"
    cfg.write_text(ssh_config.BEGIN + "\n", encoding="utf-8")
    with pytest.raises(ssh_config.SshConfigError):
        ssh_config.ensure_block(cfg, sys.executable)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_a_new_ssh_config_is_0600(tmp_path):
    cfg = tmp_path / "ssh" / "config"
    ssh_config.ensure_block(cfg, sys.executable)
    assert stat.S_IMODE(os.stat(cfg).st_mode) == 0o600


# ---- the ProxyCommand ----------------------------------------------------------------------


def test_the_proxy_command_asks_only_a_loopback_dashboard():
    with pytest.raises(mint_and_attach.MintError):
        mint_and_attach.mint_tuple("env-001", {"KIROCREW_SBX_DASHBOARD": "http://example.com:5476"})
    with pytest.raises(mint_and_attach.MintError):
        mint_and_attach.mint_tuple("env-001", {})


def test_the_plugin_gets_the_session_in_its_env_and_no_dashboard_url(monkeypatch):
    monkeypatch.setenv("KIROCREW_SBX_DASHBOARD", "http://127.0.0.1:5476")
    tup = {"ssmSessionId": "s", "streamUrl": "wss://x", "tokenValue": "tv"}
    argv, env = mint_and_attach.plugin_env_and_argv(tup, "plugin", "ex-test-1")
    assert argv == ["plugin", mint_and_attach.PLUGIN_ENV_VAR, "ex-test-1", "StartSession"]
    assert "tv" not in " ".join(argv) and "KIROCREW_SBX_DASHBOARD" not in env
    assert json.loads(env[mint_and_attach.PLUGIN_ENV_VAR])["TokenValue"] == "tv"


def test_ssh_config_refuses_a_relative_python_and_markers_out_of_order(tmp_path):
    with pytest.raises(ssh_config.SshConfigError):
        ssh_config.render_block("python3")
    cfg = tmp_path / "config"
    cfg.write_text(f"{ssh_config.END}\n{ssh_config.BEGIN}\n", encoding="utf-8")
    with pytest.raises(ssh_config.SshConfigError):
        ssh_config.ensure_block(cfg, sys.executable)


@pytest.mark.parametrize(
    "begin, end",
    [
        (f"{ssh_config.BEGIN}\n", f"{ssh_config.END} (installed by Crew)\n"),
        (f"{ssh_config.BEGIN} note\n", f"{ssh_config.END}\n"),
        (f"x {ssh_config.BEGIN}\n", f"{ssh_config.END}\n"),
        (f"{ssh_config.BEGIN}\n", f"  {ssh_config.END}\n"),
    ],
)
def test_a_marker_with_text_beside_it_is_refused_and_the_file_left_alone(tmp_path, begin, end):
    cfg = tmp_path / "config"
    text = "Host work\n  User me\n\n" + begin + "Host crew-sbx-*\n" + end + "Host *\n  Port 22\n"
    cfg.write_text(text, encoding="utf-8")
    with pytest.raises(ssh_config.SshConfigError):
        ssh_config.ensure_block(cfg, sys.executable)
    assert cfg.read_text(encoding="utf-8") == text
    assert not ssh_config.block_current(cfg, sys.executable)


def test_moving_an_old_block_up_keeps_the_lines_after_it_global(tmp_path):
    cfg = tmp_path / "config"
    old = ssh_config.render_block(host_abs("x", "python"))
    cfg.write_text("Host work\n  User me\n\n" + old + "ServerAliveInterval 47\n", encoding="utf-8")
    ssh_config.ensure_block(cfg, sys.executable)
    text = cfg.read_text(encoding="utf-8")
    assert text.startswith(ssh_config.BEGIN)
    # the user's global line still follows a Host *, not Host work
    tail = text.split(ssh_config.END, 1)[1]
    assert "Host work\n  User me\n\nHost *\nServerAliveInterval 47\n" in tail
    # a block that was first in the file needs no extra boundary
    cfg.write_text(old + "ServerAliveInterval 47\n", encoding="utf-8")
    ssh_config.ensure_block(cfg, sys.executable)
    assert cfg.read_text(encoding="utf-8").count("Host *") == 1


def test_a_crlf_config_keeps_its_block_replaceable(tmp_path):
    cfg = tmp_path / "config"
    old = ssh_config.render_block(host_abs("x", "python")).replace("\n", "\r\n")
    cfg.write_bytes(("Host work\r\n  User me\r\n\r\n" + old + "Host *\r\n  Port 22\r\n").encode())
    assert ssh_config.ensure_block(cfg, sys.executable)
    text = cfg.read_bytes().decode()
    assert text.count(ssh_config.BEGIN) == 1 and host_abs("x", "python") not in text
    assert text.endswith("Host *\r\n  Port 22\r\n") and "Host work\r\n  User me\r\n" in text


# ---- the ProxyCommand, against a fake dashboard --------------------------------------------


class _Resp:
    def __init__(self, body: bytes):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Opener:
    def __init__(self, answer):
        self.answer = answer
        self.urls: list[str] = []

    def open(self, req, timeout):
        self.urls.append(req.full_url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return _Resp(json.dumps(self.answer).encode())


ENV = {"KIROCREW_BOUND_PORT": "5476"}
TUPLE = {"ssmSessionId": "s", "streamUrl": "wss://x", "tokenValue": "tv", "region": "ex-test-1"}


def _http_error(code: int, body: dict):
    import io
    import urllib.error

    return urllib.error.HTTPError("u", code, "x", Message(), io.BytesIO(json.dumps(body).encode()))


def test_the_proxy_command_mints_through_the_loopback_route():
    opener = _Opener(TUPLE)
    got = mint_and_attach.mint_tuple("env-001", ENV, opener=opener, token_source=lambda b, e: "own")
    assert got == TUPLE
    assert opener.urls[0].startswith(
        "http://127.0.0.1:5476/api/managed-environments/env-001/ssh-session"
    )


@pytest.mark.parametrize(
    "answer, text",
    [
        (_http_error(409, {"code": "not_ready"}), mint_and_attach.TEXT_STOPPED),
        (_http_error(409, {"code": "not_signed_in"}), mint_and_attach.TEXT_SIGN_IN),
        (_http_error(409, {"code": "not_configured", "error": "set x"}), "set x"),
        (_http_error(403, {}), "HTTP 403"),
        (_http_error(502, {"error": "down"}), "HTTP 502: down"),
        (OSError("refused"), mint_and_attach.TEXT_NO_DASHBOARD),
        ({"ssmSessionId": "s"}, "no ssh tuple"),
    ],
)
def test_each_failure_is_one_plain_line(answer, text):
    with pytest.raises(mint_and_attach.MintError) as ei:
        mint_and_attach.mint_tuple(
            "env-001", ENV, opener=_Opener(answer), token_source=lambda b, e: "own"
        )
    assert text in str(ei.value) and "tv" not in str(ei.value)


def test_the_session_post_goes_only_to_a_proven_gateway(monkeypatch):
    """The owner token rides only a connection whose peer is proven to be this gateway."""
    from kiro_crew import cli_server

    seen: dict[str, object] = {}

    def proven(req, port, timeout, *, operation):
        seen.update(port=port, operation=operation, url=req.full_url)
        return _Resp(json.dumps(TUPLE).encode())

    monkeypatch.setattr(cli_server, "_owner_verified_secret_urlopen", proven)
    assert mint_and_attach.mint_tuple("env-001", ENV, token_source=lambda b, e: "own") == TUPLE
    assert seen["port"] == 5476 and seen["operation"] == "managed_env_ssh_session"

    def refused(req, port, timeout, *, operation):
        raise cli_server._GatewayPeerRefused("foreign listener")

    monkeypatch.setattr(cli_server, "_owner_verified_secret_urlopen", refused)
    with pytest.raises(mint_and_attach.MintError) as ei:
        mint_and_attach.mint_tuple("env-001", ENV, token_source=lambda b, e: "own")
    assert str(ei.value) == mint_and_attach.TEXT_NOT_THIS_GATEWAY


def test_the_owner_token_comes_from_kirocrew_token():
    def run(argv, **kw):
        assert argv[1:5] == ["-P", "-m", "kiro_crew", "token"]
        assert argv[argv.index("--ttl") + 1] == "1m"  # a short-lived link, never 20h
        return subprocess.CompletedProcess(argv, 0, "http://127.0.0.1:5476/?token=abc\n", "")

    assert mint_and_attach.mint_owner_token("http://127.0.0.1:5476", {}, run=run) == "abc"

    def fails(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, "", "")

    with pytest.raises(mint_and_attach.MintError):
        mint_and_attach.mint_owner_token("http://127.0.0.1:5476", {}, run=fails)
    with pytest.raises(mint_and_attach.MintError):
        mint_and_attach.mint_owner_token("http://127.0.0.1", {}, run=run)


def test_main_execs_the_plugin_with_the_session(monkeypatch):
    monkeypatch.setattr(mint_and_attach, "mint_tuple", lambda sid: TUPLE)
    # the core's resolver, so a minimal launchd PATH still finds the plugin
    monkeypatch.setattr(
        "kiro_crew.deploy.engine.resolve_aws_tool_bin", lambda name: f"/opt/aws/{name}"
    )
    seen: dict[str, Any] = {}

    def execvpe(file, args, env):
        seen.update(file=file, args=args, env=env)

    mint_and_attach.main(["x", "crew-sbx-env-001"], execvpe=execvpe)
    assert seen["file"] == "/opt/aws/session-manager-plugin"
    assert seen["args"][2] == "ex-test-1"
    with pytest.raises(SystemExit) as ei:
        mint_and_attach.main(["x", "not-an-alias"], execvpe=execvpe)
    assert ei.value.code == 255


def test_main_resets_the_interpreter_ignores_just_before_the_exec(monkeypatch):
    monkeypatch.setattr(mint_and_attach, "mint_tuple", lambda sid: TUPLE)
    monkeypatch.setattr(
        "kiro_crew.deploy.engine.resolve_aws_tool_bin", lambda name: f"/opt/aws/{name}"
    )
    order: list[str] = []
    monkeypatch.setattr(
        mint_and_attach.inherited_signal_ignores,
        "default_interpreter_ignores",
        lambda: order.append("reset"),
    )
    mint_and_attach.main(["x", "crew-sbx-env-001"], execvpe=lambda *_a: order.append("exec"))
    assert order == ["reset", "exec"]


def test_the_ssh_block_goes_first_so_a_wildcard_default_cannot_override_it(tmp_path):
    cfg = tmp_path / "config"
    cfg.write_text("Host *\n  ProxyJump bastion\n", encoding="utf-8")
    ssh_config.ensure_block(cfg, sys.executable)
    text = cfg.read_text(encoding="utf-8")
    assert text.startswith(ssh_config.BEGIN) and text.endswith("Host *\n  ProxyJump bastion\n")
    assert ssh_config.block_current(cfg, sys.executable)
    # an older block below the wildcard moves to the top too
    cfg.write_text(
        "Host *\n  ProxyJump bastion\n\n" + ssh_config.render_block(host_abs("x", "python")),
        encoding="utf-8",
    )
    ssh_config.ensure_block(cfg, sys.executable)
    assert cfg.read_text(encoding="utf-8").startswith(ssh_config.BEGIN)
    assert not ssh_config.block_current(tmp_path / "none", sys.executable)


def test_a_block_for_another_interpreter_is_not_current(tmp_path):
    """An update can prune the tree a block names; the block then reads as missing."""
    cfg = tmp_path / "config"
    old, new = host_abs("old", "tree", "bin", "python"), host_abs("new", "tree", "bin", "python")
    ssh_config.ensure_block(cfg, old)
    assert ssh_config.block_current(cfg, old)
    assert not ssh_config.block_current(cfg, new)


def test_a_managed_venv_names_its_stable_link(tmp_path, monkeypatch):
    from kiro_crew.platform import wheel_engine

    legacy = tmp_path / "crew-venv"
    layout = wheel_engine.ManagedVenvLayout(
        legacy=legacy, stable_link=tmp_path / "crew-venv-current"
    )
    (tmp_path / "crew-venv-current" / "bin").mkdir(parents=True)
    (tmp_path / "crew-venv-current" / "bin" / "python").write_text("", encoding="utf-8")
    monkeypatch.setattr(wheel_engine, "managed_venv_layout", lambda: layout)
    monkeypatch.setattr(wheel_engine, "running_from_managed_venv", lambda layout=None: True)
    assert ssh_config.gateway_python() == str(tmp_path / "crew-venv-current" / "bin" / "python")
    monkeypatch.setattr(wheel_engine, "running_from_managed_venv", lambda layout=None: False)
    assert ssh_config.gateway_python() == sys.executable  # pipx, a dev venv, a system Python


def test_the_installer_may_take_either_of_its_branches():
    script = install.install_script()
    assert (
        f"PIPX_HOME={install.PIPX_HOME}" in script and f"PIPX_BIN_DIR={install.PIPX_BIN}" in script
    )
    launcher = install.launcher_text()
    assert install.CREW_VENV in launcher and install.PIPX_HOME in launcher
    assert f"export PIPX_HOME={install.PIPX_HOME}\n" in launcher
    assert f"export PIPX_BIN_DIR={install.PIPX_BIN}\n" in launcher
    # an in-app update repoints the -current link; the original venv stays behind
    order = launcher.split("for bin in ", 1)[1].split(";", 1)[0].split()
    assert order[0] == f"{install.CREW_VENV}-current/bin/kirocrew"
    assert order[1] == f"{install.CREW_VENV}/bin/kirocrew"


def _run_launcher(tmp_path, venv: str, body: str) -> subprocess.CompletedProcess:
    """Run the launcher with one fake pipx install in *venv*."""
    binary = tmp_path / ".crew" / "pipx" / "venvs" / venv / "bin" / "kirocrew"
    binary.parent.mkdir(parents=True)
    binary.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    binary.chmod(0o755)
    launcher = install.launcher_text().replace(remote.ROOT, ".")
    return subprocess.run(
        ["/bin/sh", "-c", launcher],
        cwd=tmp_path,
        env={"PIPX_HOME": "wrong-home", "PIPX_BIN_DIR": "wrong-bin", "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="runs the launcher under sh")
@pytest.mark.parametrize("venv", ["kirocrew", "kirocrew-lts"])  # an LTS Crew's pipx venv
def test_the_launcher_exports_the_installers_pipx_paths(tmp_path, venv):
    res = _run_launcher(tmp_path, venv, 'printf "%s\\n" "$PIPX_HOME" "$PIPX_BIN_DIR"')
    assert res.returncode == 0, res.stderr
    assert res.stdout.splitlines() == [
        install.PIPX_HOME.replace(remote.ROOT, "."),
        install.PIPX_BIN.replace(remote.ROOT, "."),
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="runs the launcher under sh")
def test_a_later_update_finds_the_python_the_install_step_chose(tmp_path):
    # ``kirocrew update`` reruns the installer, which looks Python up by name only.
    res = _run_launcher(tmp_path, "kirocrew", 'printf "%s\\n" "${PATH%%:*}"')
    assert res.returncode == 0, res.stderr
    assert res.stdout.splitlines() == [install.PYTHON_BIN.replace(remote.ROOT, ".")]


def test_global_lines_that_began_the_file_keep_applying_to_every_host(tmp_path):
    cfg = tmp_path / "config"
    cfg.write_text("User example-deploy\nServerAliveInterval 47\n", encoding="utf-8")
    ssh_config.ensure_block(cfg, sys.executable)
    lines = cfg.read_text(encoding="utf-8").splitlines()
    end = lines.index(ssh_config.END)
    assert lines[end - 1] == "Host *" and lines[end + 2] == "User example-deploy"


@pytest.mark.skipif(sys.platform == "win32", reason="runs the hook under sh")
@pytest.mark.parametrize(
    "identity, returncode",
    [
        ('{"accountType":"personal"}', 0),
        ('{"accountType" : "user"}', 0),
        ("{}", 0),
        ("not json", 0),
        ('{"accountType":"machine"}', 1),
    ],
)
def test_the_hook_starts_nothing_without_a_successful_machine_identity(
    tmp_path, identity, returncode
):
    import shlex

    wrapper = tmp_path / ".crew" / "bin" / "kirocrew"
    wrapper.parent.mkdir(parents=True)
    wrapper.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        "  --version) exit 0 ;;\n"
        "  'kas route') echo kas-bundle ;;\n"
        "  'kas whoami'|'kas whoami --format json')\n"
        f"    printf '%s\\n' {shlex.quote(identity)}; exit {returncode} ;;\n"
        "  *) exit 0 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    (tmp_path / "hook").write_text(install.hook_text().replace(remote.ROOT, "."), encoding="utf-8")
    res = subprocess.run(
        ["/bin/sh", "hook"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert res.returncode == install.NEEDS_SIGNIN_EXIT
    assert install.hook_state(res.returncode, res.stdout) == "needs_signin"
    assert not (tmp_path / ".sandbox" / "run" / f"{install.HOOK_NAME}.pid").exists()
    assert not (tmp_path / ".sandbox" / "gateway.log").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="runs the machine gate under sh")
@pytest.mark.parametrize("identity", ['{"accountType":"machine"}', '{"accountType" : "machine"}'])
def test_the_machine_identity_gate_accepts_json_spacing(tmp_path, identity):
    import shlex

    wrapper = tmp_path / "kirocrew"
    wrapper.write_text(f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(identity)}\n", encoding="utf-8")
    wrapper.chmod(0o755)
    res = subprocess.run(
        ["/bin/sh", "-c", machine.WHOAMI_CHECK.replace(remote.WRAPPER, "./kirocrew")],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )
    assert res.returncode == 0 and res.stdout == ""


def test_a_launch_probe_loop_keeps_the_owners_pending_link(monkeypatch):
    """Every ssh run mints one link; at ``MINT_TTL`` a whole health probe leaves few live
    nonces, so an unopened owner link minted before the launch is never pushed out."""
    from kiro_crew.dashboard import token_auth
    from kiro_crew.dashboard import token_auth_tokens as tat
    from kiro_crew.managed_env import remote

    state = tat.TokenStateManager(max_concurrent_nonces=tat.MAX_CONCURRENT_NONCES)
    monkeypatch.setattr(token_auth, "_state", state)  # the facade patches every holder
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, tat)
    tat.generate_token("owner", tat.MAX_SESSION_TTL_SECS)  # e.g. a pending Slack link
    pending = next(iter(state._nonces))
    ttl = tat.parse_duration(mint_and_attach.MINT_TTL)
    peak = 0
    for _ in range(remote.PROBE_UP_TO_SECS // remote.PROBE_EVERY_SECS):
        tat.generate_token("owner", ttl)
        peak = max(peak, len(state._nonces))
        clock.advance(remote.PROBE_EVERY_SECS)
    assert pending in state._nonces
    assert peak <= ttl // remote.PROBE_EVERY_SECS + 2 < tat.MAX_CONCURRENT_NONCES
