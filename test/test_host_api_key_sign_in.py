"""A new host signs in with this computer's saved Kiro API key, with no device code.

What is pinned:

* the seal (``cloud/api_key_seal.py``) opens only with the receive key it was made for;
* the hand-over (``cloud/api_key_handoff.py``) sends AWS a public key and a sealed
  payload, never the key, and the two box-side flags it runs
  (``kirocrew kas login --api-key-receive`` / ``--api-key-sealed``) save the key on the
  host as the Settings form does;
* the launch's sign-in step in ``api_key`` mode reads the key from this computer's
  ``.env`` and never puts it on the job, in a log, in an audit row or in an answer;
* ``POST /api/cloud/launch`` and ``ctx.hosts.launch`` take ``sign_in`` and refuse
  ``no_saved_key`` / ``api_key_sign_in_unsupported`` with nothing created;
* ``kirocrew kas login --api-key-stdin`` reads one line, never echoes it, and refuses an
  empty read;
* the device-code and skip paths are unchanged.

No AWS call: ``ssm.run_command`` and the launch engine are fakes.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import re
import shlex
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import cli_kas_api_key
from kiro_crew.apps import hosts_attach
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud import api_key_handoff, api_key_seal, aws, launch_api_key
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud import ssm
from kiro_crew.cloud.launch_engine import RealLaunchEngine
from kiro_crew.cloud.login_target import KiroLoginTarget
from kiro_crew.config.sections_app_hosts import AppHostsConfig
from kiro_crew.dashboard import handlers_cloud as hc
from kiro_crew.dashboard.handlers import agents
from kiro_crew.deploy import profiles
from kiro_crew.testing.synthetic_credentials import synth
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The placeholder key every test plants and then searches every output for.
KEY = "ksk_test_only_" + synth(24)
INSTANCE = "i-0abc123456789def0"


@pytest.fixture(autouse=True, name="_home")
def home_fixture(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data home of its own, no inherited key, an installable engine, a POSIX host."""
    from kiro_crew.agent_sdk import kas_bundle

    home = tmp_path / "home"
    home.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    _floor_monkeypatch.delenv("KIRO_API_KEY", raising=False)
    _floor_monkeypatch.delenv("_KIROCREW_LAUNCH_CRED_KEYS", raising=False)
    _floor_monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **_kw: None)
    _floor_monkeypatch.setattr(kas_bundle, "host_platform_key", lambda *_a: "linux-x64")
    _floor_monkeypatch.setattr(kas_bundle, "host_node_key", lambda *_a: "linux-x64")
    _floor_monkeypatch.setattr("kiro_crew.constants._host_glibc_version", lambda: (2, 28))
    _floor_monkeypatch.delenv("KIROCREW_KAS_VERSION", raising=False)
    _floor_monkeypatch.setattr(agents, "_config_lock", asyncio.Lock())
    _floor_monkeypatch.setattr(hc.sys, "platform", "linux")
    _floor_monkeypatch.setattr(aws, "_in_agent_session", lambda: False)
    # An installed app has a gateway secret; a launch is refused without its identity.
    _floor_monkeypatch.setattr(hosts_attach, "current_install", lambda _app: "install-one")
    return home


def _save_key_here(home: Path, key: str = KEY) -> None:
    (home / ".env").write_text(f"KIRO_API_KEY={key}\n", encoding="utf-8")


def _no_key(*texts: Any) -> None:
    for text in texts:
        assert KEY not in str(text), "the Kiro API key leaked"


# ── the seal ──────────────────────────────────────────────────────────────────


def test_a_sealed_key_opens_only_with_its_own_receive_key() -> None:
    private, public = api_key_seal.new_receiver()
    payload = api_key_seal.seal(KEY, public)
    _no_key(payload)
    assert re.fullmatch(r"[A-Za-z0-9_-]+", payload)
    assert api_key_seal.open_sealed(payload, private) == KEY
    other, _ = api_key_seal.new_receiver()
    with pytest.raises(api_key_seal.SealError) as caught:
        api_key_seal.open_sealed(payload, other)
    _no_key(caught.value)


def test_a_damaged_payload_or_public_key_is_refused() -> None:
    private, public = api_key_seal.new_receiver()
    payload = api_key_seal.seal(KEY, public)
    flipped = payload[:-2] + ("A" if payload[-2] != "A" else "B") + payload[-1]
    for bad in (flipped, "", "not base64!", "A" * 20):
        with pytest.raises(api_key_seal.SealError):
            api_key_seal.open_sealed(bad, private)
    with pytest.raises(api_key_seal.SealError):
        api_key_seal.seal(KEY, "short")
    assert api_key_seal.parse_receive_line("noise\napi-key-receive: nope\n") == ""
    assert api_key_seal.parse_receive_line(f"x\n{api_key_seal.RECEIVE_PREFIX}{public}\n") == public


# ── the box-side flags ────────────────────────────────────────────────────────


def _cli(func: Any, stdin: str = "") -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    old = sys.stdin
    sys.stdin = io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = func()
    finally:
        sys.stdin = old
    return code, out.getvalue(), err.getvalue()


def _saved(home: Path) -> tuple[str, dict]:
    env = (home / ".env").read_text(encoding="utf-8") if (home / ".env").exists() else ""
    cfg = json.loads((home / "config.json").read_text(encoding="utf-8"))
    return env, cfg.get("agent", {})


def test_api_key_stdin_saves_the_key_as_the_settings_form_does(_home: Path) -> None:
    code, out, err = _cli(cli_kas_api_key._from_stdin, KEY + "\n")
    assert code == 0, err
    assert cli_kas_api_key.SAVED_SENTINEL in out
    _no_key(out, err)
    env, agent = _saved(_home)
    assert f"KIRO_API_KEY={KEY}" in env
    # The host that saves it is POSIX; Windows keeps no such mode bits.
    assert os.name == "nt" or stat.S_IMODE((_home / ".env").stat().st_mode) == 0o600
    assert agent["kas_api_key_sign_in"] is True and agent["kas_bundle"] is True
    assert agent["acp_backend"] == "kas"


def test_api_key_stdin_refuses_an_empty_read_and_a_bad_key(_home: Path) -> None:
    code, out, err = _cli(cli_kas_api_key._from_stdin, "")
    assert code == 2 and "no key on standard input" in err
    code, out, err = _cli(cli_kas_api_key._from_stdin, "has space in it\n")
    assert code == 2 and "invalid_key" in err
    assert not (_home / ".env").exists()


def test_api_key_stdin_on_a_terminal_reads_without_echo(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts: list[str] = []

    class _Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    def _getpass(prompt: str = "") -> str:
        prompts.append(prompt)
        return KEY

    monkeypatch.setattr(cli_kas_api_key.getpass, "getpass", _getpass)
    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdin", _Tty(""))
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        assert cli_kas_api_key._from_stdin() == 0
    assert prompts == ["Kiro API key: "]
    _no_key(out.getvalue(), err.getvalue())


def test_a_terminal_that_cannot_hide_input_is_refused_before_any_read(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where echo cannot be turned off, ``getpass`` warns and reads with echo: refused."""
    import getpass

    class _Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    def _no_hide(prompt: str = "", stream: Any = None) -> str:
        return getpass.fallback_getpass(prompt, stream=io.StringIO())

    monkeypatch.setattr(cli_kas_api_key.getpass, "getpass", _no_hide)
    monkeypatch.setattr(sys, "stdin", _Tty(KEY + "\n"))
    saved: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.kas_api_key_save.save_key", lambda k: saved.append(k)
    )
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        assert cli_kas_api_key._from_stdin() == 2
    assert saved == [] and "cannot hide input" in err.getvalue()
    _no_key(out.getvalue(), err.getvalue())


def test_a_saved_key_the_engine_does_not_use_is_not_called_a_sign_in(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_sdk import engine_sign_in as esi

    monkeypatch.setattr(esi, "engine_sign_in", lambda **_k: esi.EngineSignIn(esi.LOGIN))
    code, out, err = _cli(cli_kas_api_key._from_stdin, KEY + "\n")
    assert code == 0, err
    assert cli_kas_api_key.SAVED_LINE not in out and "the stored sign-in" in out
    lines = out.splitlines()
    assert cli_kas_api_key.SAVED_NOT_USED_SENTINEL in lines
    assert cli_kas_api_key.SAVED_SENTINEL not in lines
    monkeypatch.setattr(esi, "engine_sign_in", lambda **_k: esi.EngineSignIn(esi.API_KEY))
    code, out, _err = _cli(cli_kas_api_key._from_stdin, KEY + "\n")
    assert code == 0 and cli_kas_api_key.SAVED_LINE in out
    lines = out.splitlines()
    assert cli_kas_api_key.SAVED_SENTINEL in lines
    assert cli_kas_api_key.SAVED_NOT_USED_SENTINEL not in lines


def test_the_receive_key_is_written_owner_only_on_every_platform(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``mode`` does nothing on Windows; the owner-only ACL is ``restrict_to_owner``."""
    from kiro_crew import atomic_write as aw

    calls: list[dict] = []
    real = aw.atomic_write

    def _record(path: Any, data: Any, **kw: Any) -> Any:
        calls.append(kw)
        return real(path, data, **kw)

    monkeypatch.setattr(aw, "atomic_write", _record)
    code, out, err = _cli(cli_kas_api_key._receive)
    assert code == 0, err
    assert calls and calls[0].get("restrict_to_owner") is True and calls[0].get("mode") == 0o600


def test_the_flags_parse_on_kas_login_and_exclude_each_other() -> None:
    import argparse

    from kiro_crew.cli_kas_login import add_kas_login_parsers

    parser = argparse.ArgumentParser()
    add_kas_login_parsers(parser.add_subparsers(dest="kas_action"))
    args = parser.parse_args(["login", "--api-key-stdin"])
    assert args.api_key_stdin is True and args.api_key_sealed is False
    with pytest.raises(SystemExit):
        parser.parse_args(["login", "--api-key-stdin", "--api-key-sealed"])


def test_sealed_without_a_receive_key_saves_nothing(_home: Path) -> None:
    _, public = api_key_seal.new_receiver()
    code, _, err = _cli(cli_kas_api_key._sealed, api_key_seal.seal(KEY, public) + "\n")
    assert code == 1 and "--api-key-receive" in err
    assert not (_home / ".env").exists()


# ── the hand-over, against the box-side flags ─────────────────────────────────


class _Box:
    """``ssm.run_command`` that runs the box's two flags in this process."""

    def __init__(self) -> None:
        self.commands: list[str] = []
        self.results: list[ssm.CommandResult] = []

    def __call__(self, instance_id: str, command: str, profile: str = "", region: str = "", **_kw):
        self.commands.append(command)
        if "--api-key-receive" in command:
            code, out, err = _cli(cli_kas_api_key._receive)
        else:
            match = re.search(r"printf '%s\\n' (\S+) \|", command)
            assert match, command
            [payload] = shlex.split(match.group(1))
            code, out, err = _cli(cli_kas_api_key._sealed, payload + "\n")
        res = ssm.CommandResult(
            status="Success" if code == 0 else "Failed", stdout=out, stderr=err, exit_code=code
        )
        self.results.append(res)
        return res


def test_the_hand_over_saves_the_key_on_the_box_and_aws_never_sees_it(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = _Box()
    monkeypatch.setattr(ssm, "run_command", box)
    result = api_key_handoff.hand_over(INSTANCE, "dev", "us-east-1", KEY)
    assert result.ok is True, result.detail
    assert len(box.commands) == 2
    # Everything AWS would keep: both scripts and both outputs.
    _no_key(*box.commands, *(r.stdout + r.stderr for r in box.results))
    env, agent = _saved(_home)
    assert f"KIRO_API_KEY={KEY}" in env and agent["kas_api_key_sign_in"] is True
    # The receive key is deleted, so the payload kept in AWS's history cannot be opened.
    assert cli_kas_api_key.pending_receive_keys() == []


def test_a_box_too_old_for_the_flag_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    old = ssm.CommandResult(
        status="Failed", stdout="", stderr="error: unrecognized arguments", exit_code=2
    )
    monkeypatch.setattr(ssm, "run_command", lambda *a, **k: old)
    assert api_key_handoff.hand_over(INSTANCE, "", "", KEY) == (
        False,
        api_key_handoff.TOO_OLD,
        False,
        False,
    )


def test_a_saved_key_the_host_does_not_use_is_not_handed_back_as_its_sign_in(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_sdk import engine_sign_in as esi

    # The host's stored sign-in still comes first, so the key is saved but not used.
    monkeypatch.setattr(esi, "engine_sign_in", lambda **_k: esi.EngineSignIn(esi.LOGIN))
    monkeypatch.setattr(ssm, "run_command", _Box())
    result = api_key_handoff.hand_over(INSTANCE, "", "", KEY)
    assert result == (True, api_key_handoff.NOT_USED, False, True)
    # The host that does sign in with the key answers as before.
    monkeypatch.setattr(esi, "engine_sign_in", lambda **_k: esi.EngineSignIn(esi.API_KEY))
    monkeypatch.setattr(ssm, "run_command", _Box())
    assert api_key_handoff.hand_over(INSTANCE, "", "", KEY) == (True, "", False, False)


def test_an_older_host_that_prints_only_the_saved_marker_reads_as_signed_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, public = api_key_seal.new_receiver()
    answers = iter(
        [
            ssm.CommandResult("Success", f"{api_key_seal.RECEIVE_PREFIX}{public}\n", "", 0),
            ssm.CommandResult("Success", f"{api_key_handoff.SAVED_SENTINEL}\n", "", 0),
        ]
    )
    monkeypatch.setattr(ssm, "run_command", lambda *a, **k: next(answers))
    assert api_key_handoff.hand_over(INSTANCE, "", "", KEY) == (True, "", False, False)


def test_a_box_refusal_is_quoted_with_the_key_taken_out(monkeypatch: pytest.MonkeyPatch) -> None:
    _, public = api_key_seal.new_receiver()
    answers = iter(
        [
            ssm.CommandResult("Success", f"{api_key_seal.RECEIVE_PREFIX}{public}\n", "", 0),
            ssm.CommandResult("Failed", "", f"❌ refused {KEY} (locked)\n", 1),
        ]
    )
    monkeypatch.setattr(ssm, "run_command", lambda *a, **k: next(answers))
    result = api_key_handoff.hand_over(INSTANCE, "", "", KEY)
    assert result.ok is False and "(locked)" in result.detail
    _no_key(result.detail)


def test_the_hand_over_is_refused_from_an_agent_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(aws, "_in_agent_session", lambda: True)
    monkeypatch.setattr(ssm, "run_command", lambda *a, **k: pytest.fail("no SSM call"))
    with pytest.raises(aws.CloudActionDenied):
        api_key_handoff.hand_over(INSTANCE, "", "", KEY)


# ── the launch's sign-in step ─────────────────────────────────────────────────


class _Engine:
    def __init__(self, *, result: Any = None, exc: Exception | None = None) -> None:
        self.calls: list[str] = []
        self.keys: list[str] = []
        self.result = result if result is not None else api_key_handoff.Handoff(True)
        self.exc = exc

    def preflight(self, profile: str, region: str) -> None:
        self.calls.append("preflight")

    def provision(self, *, tag: str, size_key: str, profile: str, region: str) -> str:
        self.calls.append("provision")
        return INSTANCE

    def begin_signin(self, *, instance_id: str, profile: str, region: str) -> Any:
        self.calls.append("begin_signin")
        return SimpleNamespace(
            already_logged_in=True,
            url="",
            code="",
            ports=[],
            error="",
            wait=lambda _c: True,
            close=lambda: None,
            abort=lambda: True,
        )

    def sign_in_with_api_key(self, *, instance_id: str, profile: str, region: str, api_key: str):
        self.calls.append("sign_in_with_api_key")
        self.keys.append(api_key)
        if self.exc is not None:
            raise self.exc
        return self.result

    def register(self, *, instance_id: str, tag: str, profile: str, region: str) -> None:
        self.calls.append("register")

    def teardown(self, *, tag: str, profile: str, region: str) -> bool:
        return True


class _DeviceOnly(_Engine):
    sign_in_with_api_key = None  # type: ignore[assignment]


def _store(tmp_path: Path) -> lj.LaunchJobStore:
    return lj.LaunchJobStore(root=tmp_path / "launch-jobs")


def _job_files(tmp_path: Path) -> str:
    return "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "launch-jobs").glob("*"))


def test_an_api_key_launch_signs_in_with_no_device_code(
    tmp_path: Path, _home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _save_key_here(_home)
    caplog.set_level(logging.DEBUG)
    store = _store(tmp_path)
    job = store.create(
        profile="dev", region="us-east-1", size_key="balanced", signin_mode="api_key"
    )
    eng = _Engine()
    out = lj.run_launch(job, store, eng)
    assert eng.calls == ["preflight", "provision", "sign_in_with_api_key", "register"]
    assert eng.keys == [KEY]
    assert out.status == lj.DONE and out.error == ""
    assert out.signin_detected is True and out.signin is None
    step = out.step(lj.STEP_SIGNIN)
    assert step.state == lj.STEP_DONE and step.detail == launch_api_key.SIGNED_IN_DETAIL
    assert out.step(lj.STEP_CONNECT).detail == "Added to My Crews."
    assert store.get(job.id).signin_mode == "api_key"
    _no_key(_job_files(tmp_path), json.dumps(out.to_dict()), caplog.text)


def test_a_skip_is_refused_once_the_key_is_on_its_way(tmp_path: Path, _home: Path) -> None:
    from kiro_crew.cloud.launch_signin_skip import SigninSkip

    _save_key_here(_home)
    store = _store(tmp_path)
    job = store.create(
        profile="dev", region="us-east-1", size_key="balanced", signin_mode="api_key"
    )
    skip = SigninSkip()
    late: list[bool] = []

    class _SkipDuringHandOver(_Engine):
        def sign_in_with_api_key(self, **kwargs: Any):
            late.append(skip.request())
            return super().sign_in_with_api_key(**kwargs)

    eng = _SkipDuringHandOver()
    out = lj.run_launch(job, store, eng, skip_signin=skip)
    # The route answers 409 to a skip that arrives after the step began sending the key.
    assert late == [False] and eng.keys == [KEY]
    assert out.step(lj.STEP_SIGNIN).detail == launch_api_key.SIGNED_IN_DETAIL


def test_a_skip_before_the_step_sends_no_key(tmp_path: Path, _home: Path) -> None:
    from kiro_crew.cloud.launch_signin_skip import SigninSkip

    _save_key_here(_home)
    store = _store(tmp_path)
    job = store.create(
        profile="dev", region="us-east-1", size_key="balanced", signin_mode="api_key"
    )
    skip = SigninSkip()

    class _SkipDuringProvision(_Engine):
        def provision(self, **kwargs: Any) -> str:
            assert skip.request() is True
            return super().provision(**kwargs)

    eng = _SkipDuringProvision()
    out = lj.run_launch(job, store, eng, skip_signin=skip)
    assert eng.keys == [] and "sign_in_with_api_key" not in eng.calls
    assert out.status == lj.DONE


def test_a_hand_over_that_fails_still_registers_and_names_why(
    tmp_path: Path, _home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _save_key_here(_home)
    caplog.set_level(logging.DEBUG)
    store = _store(tmp_path)
    for eng, detail in (
        (_Engine(result=api_key_handoff.Handoff(False, api_key_handoff.TOO_OLD)), None),
        (_Engine(exc=RuntimeError(f"boom {KEY}")), launch_api_key.FAILED_DETAIL),
    ):
        job = store.create(
            profile="dev", region="us-east-1", size_key="balanced", signin_mode="api_key"
        )
        out = lj.run_launch(job, store, eng)
        expected = detail or api_key_handoff.TOO_OLD
        assert eng.calls[-1] == "register"
        assert out.status == lj.DONE and out.signin_detected is False
        assert out.step(lj.STEP_SIGNIN).state == lj.STEP_FAILED
        assert out.step(lj.STEP_SIGNIN).detail == expected and out.error == expected
    _no_key(_job_files(tmp_path), caplog.text)


def test_a_key_the_host_saved_but_does_not_use_does_not_finish_the_sign_in(
    tmp_path: Path, _home: Path
) -> None:
    _save_key_here(_home)
    store = _store(tmp_path)
    job = store.create(
        profile="dev", region="us-east-1", size_key="balanced", signin_mode="api_key"
    )
    not_used = api_key_handoff.Handoff(True, api_key_handoff.NOT_USED, not_used=True)
    out = lj.run_launch(job, store, _Engine(result=not_used))
    assert out.status == lj.DONE and out.signin_detected is False
    step = out.step(lj.STEP_SIGNIN)
    assert step.state == lj.STEP_FAILED and step.detail == api_key_handoff.NOT_USED
    assert launch_api_key.SIGNED_IN_DETAIL not in (step.detail, out.error)


def test_a_key_removed_before_the_step_is_named(tmp_path: Path) -> None:
    store = _store(tmp_path)
    job = store.create(
        profile="dev", region="us-east-1", size_key="balanced", signin_mode="api_key"
    )
    eng = _Engine()
    out = lj.run_launch(job, store, eng)
    assert "sign_in_with_api_key" not in eng.calls
    assert out.step(lj.STEP_SIGNIN).detail == launch_api_key.NO_SAVED_KEY_TEXT
    assert out.status == lj.DONE


def test_device_code_and_skip_are_unchanged(tmp_path: Path, _home: Path) -> None:
    _save_key_here(_home)
    store = _store(tmp_path)
    eng = _Engine()
    out = lj.run_launch(
        store.create(profile="dev", region="us-east-1", size_key="balanced"), store, eng
    )
    assert "begin_signin" in eng.calls and "sign_in_with_api_key" not in eng.calls
    assert out.signin_mode == "device_code" and out.signin_detected is True
    eng = _Engine()
    skipped = store.create(
        profile="dev",
        region="us-east-1",
        size_key="balanced",
        skip_signin=True,
        signin_mode="api_key",
    )
    out = lj.run_launch(skipped, store, eng)
    assert eng.calls == ["preflight", "provision", "register"]
    assert out.step(lj.STEP_SIGNIN).state == lj.STEP_SKIPPED


class _SsmEngine(_Engine):
    """The EC2 engine's own hand-over over a fake ``ssm.run_command``."""

    sign_in_with_api_key = RealLaunchEngine.sign_in_with_api_key  # type: ignore[assignment]


def test_an_old_or_unknown_mode_reads_as_device_code() -> None:
    job = lj.LaunchJob(id="0" * 12, profile="", region="", size_key="balanced")
    d = job.to_dict()
    d.pop("signin_mode")
    assert lj.LaunchJob.from_dict(d).signin_mode == "device_code"
    d["signin_mode"] = "telepathy"
    assert lj.LaunchJob.from_dict(d).signin_mode == "device_code"


# ── POST /api/cloud/launch ────────────────────────────────────────────────────


def _state(tmp_path: Path, engine: Any) -> SimpleNamespace:
    return SimpleNamespace(
        owner_id="owner-1",
        cloud_launch_sync=True,
        cloud_launch_engine=engine,
        cloud_launch_store=_store(tmp_path),
    )


def _req(state: Any, body: dict) -> web.Request:
    app = web.Application()
    app["state"] = state
    req = make_mocked_request("POST", "/api/cloud/launch", app=app)
    req["user"] = "owner-1"
    req["app"] = ""

    async def _json() -> dict:
        return body

    req.json = _json  # type: ignore[assignment]
    return req


BODY = {"profile": "dev", "region": "us-east-1", "size_key": "balanced"}


@pytest.fixture()
def audit(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    seen: list[dict] = []

    def _audit(operation: str, outcome: str, **kw: Any) -> None:
        seen.append({"operation": operation, "outcome": outcome, **kw})

    monkeypatch.setattr(hc, "_audit", _audit)
    return seen


@pytest.mark.asyncio
async def test_the_route_launches_with_the_saved_key(tmp_path: Path, _home: Path, audit) -> None:
    _save_key_here(_home)
    eng = _Engine()
    state = _state(tmp_path, eng)
    resp = await hc.api_cloud_launch_create(_req(state, {**BODY, "sign_in": "api_key"}))
    assert resp.status == 202
    answer = json.loads(resp.body.decode("utf-8"))
    assert answer["signin_mode"] == "api_key"
    job = state.cloud_launch_store.get(answer["id"])
    assert job.status == lj.DONE and job.signin_detected is True
    assert eng.keys == [KEY]
    _no_key(resp.body.decode("utf-8"), json.dumps(audit), _job_files(tmp_path))


@pytest.mark.asyncio
async def test_the_route_refuses_with_nothing_created(tmp_path: Path, _home: Path, audit) -> None:
    state = _state(tmp_path, _Engine())
    resp = await hc.api_cloud_launch_create(_req(state, {**BODY, "sign_in": "api_key"}))
    assert resp.status == 409
    assert json.loads(resp.body.decode("utf-8"))["code"] == "no_saved_key"
    _save_key_here(_home)
    state = _state(tmp_path, _DeviceOnly())
    resp = await hc.api_cloud_launch_create(_req(state, {**BODY, "sign_in": "api_key"}))
    assert json.loads(resp.body.decode("utf-8"))["code"] == "api_key_sign_in_unsupported"
    for body in (
        {**BODY, "sign_in": "telepathy"},
        {**BODY, "sign_in": "skip"},
        {**BODY, "sign_in": "device_code"},
    ):
        resp = await hc.api_cloud_launch_create(_req(state, body))
        assert (
            resp.status == 400 and json.loads(resp.body.decode("utf-8"))["code"] == "invalid_body"
        )
    target = KiroLoginTarget.from_fields(
        license="pro", start_url="https://d-1234567890.awsapps.com/start", region="us-east-1"
    ).to_dict()
    resp = await hc.api_cloud_launch_create(
        _req(state, {**BODY, "sign_in": "api_key", "login_target": target})
    )
    assert json.loads(resp.body.decode("utf-8"))["code"] == "invalid_login_target"
    assert state.cloud_launch_store.list() == []


@pytest.mark.asyncio
async def test_the_route_keeps_device_code_and_skip(tmp_path: Path, _home: Path, audit) -> None:
    _save_key_here(_home)
    for i, (body, skipped, mode) in enumerate(
        (
            ({**BODY, "skip_signin": True}, True, "device_code"),
            (BODY, False, "device_code"),
            # sign_in="api_key" decides; skip_signin does not refuse it.
            ({**BODY, "sign_in": "api_key", "skip_signin": True}, False, "api_key"),
        )
    ):
        eng = _Engine()
        state = _state(tmp_path / str(i), eng)
        resp = await hc.api_cloud_launch_create(_req(state, body))
        assert resp.status == 202
        job = state.cloud_launch_store.get(json.loads(resp.body.decode("utf-8"))["id"])
        assert job.signin_skipped is skipped and job.signin_mode == mode
        assert ("begin_signin" in eng.calls) is (mode == "device_code" and not skipped)


# ── ctx.hosts.launch(sign_in="api_key") ───────────────────────────────────────


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


@pytest.fixture(name="seam")
def seam_fixture(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    rows: list[dict] = []

    class _Rows:
        def log_api_access(self, **kw: Any) -> None:
            rows.append(kw)

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Rows())
    monkeypatch.setattr(hosts, "grant_refusal", lambda _app: "")
    monkeypatch.setattr(hosts, "_limits", lambda: AppHostsConfig())
    profiles.save_registry(
        {"profiles": [profiles.make_entry("dev", "us-west-2")], "default": "dev"}
    )
    return rows


def test_an_app_launches_a_host_signed_in_with_the_saved_key(
    tmp_path: Path, _home: Path, seam: list[dict]
) -> None:
    eng = _Engine()
    state = _state(tmp_path, eng)
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": state})
    with pytest.raises(hosts.AppHostRefused) as caught:
        _run(sdk.launch("aws_ec2", "dev", size_key="light", sign_in="api_key"))
    assert caught.value.code == hosts.NO_SAVED_KEY
    assert state.cloud_launch_store.list() == []
    for word in ("telepathy", "skip", "device_code"):
        with pytest.raises(hosts.AppHostRefused) as caught:
            _run(sdk.launch("aws_ec2", "dev", size_key="light", sign_in=word))
        assert caught.value.code == hosts.INVALID_ARGUMENT
    _save_key_here(_home)
    host = _run(sdk.launch("aws_ec2", "dev", size_key="light", sign_in="api_key"))
    assert host["sign_in"] == "api_key" and host["status"] == lj.DONE
    assert eng.keys == [KEY]
    assert seam[-1]["resources"].endswith("sign_in=api_key")
    _no_key(json.dumps(host), json.dumps(seam), _job_files(tmp_path))


def test_the_seam_keeps_its_old_skip_default(tmp_path: Path, seam: list[dict]) -> None:
    eng = _Engine()
    state = _state(tmp_path, eng)
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": state})
    host = _run(sdk.launch("aws_ec2", "dev", size_key="light"))
    assert host["sign_in"] == "skip" and "sign_in_with_api_key" not in eng.calls
    host = _run(sdk.launch("aws_ec2", "dev", size_key="light", skip_signin=False))
    assert host["sign_in"] == "device_code" and "begin_signin" in eng.calls


# ── what ctx.hosts publishes, by the launch's own checks ──────────────────────


def _refusal_code(sdk: hosts.AppHostsSDK) -> str:
    try:
        _run(sdk.launch("aws_ec2", "dev", size_key="light", sign_in="api_key"))
    except hosts.AppHostRefused as refused:
        return refused.code
    return ""


@pytest.mark.parametrize("engine", ["takes_key", "device_only", "real"])
def test_a_lanes_api_key_flag_matches_what_its_launch_does(
    tmp_path: Path, seam: list[dict], engine: str
) -> None:
    # No saved key: a lane that passes the lane check is refused no_saved_key instead,
    # so no launch starts and no AWS call is made, whichever engine runs the lane.
    injected = {"takes_key": _Engine(), "device_only": _DeviceOnly(), "real": None}[engine]
    state = _state(tmp_path, injected)
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": state})
    [lane] = [p for p in _run(sdk.providers()) if p["id"] == "aws_ec2"]
    code = _refusal_code(sdk)
    assert code in (hosts.NO_SAVED_KEY, hosts.API_KEY_SIGN_IN_UNSUPPORTED)
    assert lane["api_key_sign_in"] is (code != hosts.API_KEY_SIGN_IN_UNSUPPORTED)
    assert lane["api_key_sign_in"] is (engine != "device_only")
    assert state.cloud_launch_store.list() == []


def test_providers_without_a_launcher_offer_no_key_sign_in(seam: list[dict]) -> None:
    sdk = hosts.AppHostsSDK("host-app", http_app={})
    assert all(p["api_key_sign_in"] is False for p in _run(sdk.providers()))


def test_has_saved_key_matches_what_a_launch_does_and_says_nothing_else(
    tmp_path: Path, _home: Path, seam: list[dict]
) -> None:
    state = _state(tmp_path, _Engine())
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": state})
    for saved in ("", "short", KEY):
        if saved:
            _save_key_here(_home, saved)
        answer = _run(sdk.limits())
        code = _refusal_code(sdk)
        assert answer["has_saved_key"] is (code != hosts.NO_SAVED_KEY), saved
        assert answer["has_saved_key"] is (saved == KEY)
        text = json.dumps(answer) + json.dumps(seam)
        _no_key(text)
        assert ".env" not in text and str(len(KEY)) not in json.dumps(answer)


def test_a_failed_hand_over_reads_apart_from_a_skip_without_the_error_text(
    tmp_path: Path, _home: Path, seam: list[dict]
) -> None:
    _save_key_here(_home)
    eng = _Engine(result=api_key_handoff.Handoff(False, api_key_handoff.TOO_OLD))
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": _state(tmp_path, eng)})
    failed = _run(sdk.launch("aws_ec2", "dev", size_key="light", sign_in="api_key"))
    skipped = _run(sdk.launch("aws_ec2", "dev", size_key="light"))

    def _signin(host: dict) -> str:
        return next(s["state"] for s in host["steps"] if s["key"] == lj.STEP_SIGNIN)

    assert failed["status"] == skipped["status"] == lj.DONE
    assert (failed["sign_in"], failed["signin_skipped"], _signin(failed)) == (
        "api_key",
        False,
        lj.STEP_FAILED,
    )
    assert (skipped["sign_in"], skipped["signin_skipped"], _signin(skipped)) == (
        "skip",
        True,
        lj.STEP_SKIPPED,
    )


# ── a launch a restart stopped (KH3, KH4, KH5) ────────────────────────────────


class _KeepsStackIds(_Engine):
    """An engine that keeps the id of the stack it creates, as the built-in one does."""

    def provision(self, *, tag: str, size_key: str, profile: str, region: str, on_stack_id: Any):
        on_stack_id("arn:stack/" + tag)
        return super().provision(tag=tag, size_key=size_key, profile=profile, region=region)

    def resume_provision(self, *, tag: str, profile: str, region: str, on_progress: Any = None):
        self.calls.append("resume_provision")
        return INSTANCE


def _stopped_mid_provision(store: lj.LaunchJobStore) -> lj.LaunchJob:
    job = store.create(
        profile="dev", region="us-east-1", size_key="balanced", signin_mode="api_key"
    )
    job.tag = "kc-resume1"
    job.step(lj.STEP_PREFLIGHT).state = lj.STEP_DONE
    job.step(lj.STEP_PROVISION).state = lj.STEP_ACTIVE
    store.save(job)
    return job


def test_a_launch_that_kept_its_stack_id_hands_the_key_over(tmp_path: Path, _home: Path) -> None:
    _save_key_here(_home)
    store = _store(tmp_path)
    eng = _KeepsStackIds()
    out = lj.run_launch(
        store.create(profile="dev", region="us-east-1", size_key="balanced", signin_mode="api_key"),
        store,
        eng,
    )
    assert out.stack_id and eng.keys == [KEY]
    assert out.step(lj.STEP_SIGNIN).state == lj.STEP_DONE


def test_a_resume_by_name_does_not_hand_the_key_over(tmp_path: Path, _home: Path) -> None:
    _save_key_here(_home)
    store = _store(tmp_path)
    job = _stopped_mid_provision(store)
    eng = _KeepsStackIds()
    out = lj.run_launch(job, lj.LaunchJobStore(root=tmp_path / "launch-jobs"), eng)
    assert "resume_provision" in eng.calls and eng.keys == []
    step = out.step(lj.STEP_SIGNIN)
    assert step.state == lj.STEP_FAILED and step.detail == launch_api_key.BY_NAME_DETAIL
    assert out.status == lj.DONE and out.error == launch_api_key.BY_NAME_DETAIL


def test_a_hand_over_done_before_a_restart_is_not_repeated(tmp_path: Path, _home: Path) -> None:
    _save_key_here(_home)
    store = _store(tmp_path)
    job = store.create(
        profile="dev", region="us-east-1", size_key="balanced", signin_mode="api_key"
    )
    job.tag = "kc-resume1"
    job.instance_id = INSTANCE
    job.signin_detected = True
    for key in (lj.STEP_PREFLIGHT, lj.STEP_PROVISION, lj.STEP_SIGNIN):
        job.step(key).state = lj.STEP_DONE
    job.step(lj.STEP_SIGNIN).detail = launch_api_key.SIGNED_IN_DETAIL
    job.step(lj.STEP_CONNECT).state = lj.STEP_ACTIVE
    store.save(job)
    eng = _Engine()
    out = lj.run_launch(job, lj.LaunchJobStore(root=tmp_path / "launch-jobs"), eng)
    assert eng.calls == ["register"] and eng.keys == []
    step = out.step(lj.STEP_SIGNIN)
    assert step.state == lj.STEP_DONE and step.detail == launch_api_key.SIGNED_IN_DETAIL
    assert out.status == lj.DONE and out.signin_detected is True


def test_a_restart_after_a_failed_hand_over_keeps_the_host_launched(tmp_path: Path) -> None:
    store = _store(tmp_path)
    job = store.create(
        profile="dev", region="us-east-1", size_key="balanced", signin_mode="api_key"
    )
    job.status = lj.RUNNING
    for key in (lj.STEP_PREFLIGHT, lj.STEP_PROVISION, lj.STEP_CONNECT):
        job.step(key).state = lj.STEP_DONE
    job.step(lj.STEP_SIGNIN).state = lj.STEP_FAILED
    job.step(lj.STEP_SIGNIN).detail = api_key_handoff.TOO_OLD
    store.save(job)
    restarted = lj.LaunchJobStore(root=tmp_path / "launch-jobs")
    assert restarted.reap_orphans() == [job.id]
    out = restarted.get(job.id)
    assert out.status == lj.DONE and out.error == api_key_handoff.TOO_OLD
    assert out.step(lj.STEP_SIGNIN).state == lj.STEP_FAILED


def test_a_key_a_container_launch_wrote_is_not_handed_over_after_a_recreate(
    _home: Path,
) -> None:
    from kiro_crew.config import launch_cred_keys
    from kiro_crew.dashboard.messaging_api.channel_config_writes import _write_env_updates

    _save_key_here(_home)
    assert launch_api_key.saved_key() == KEY
    # An earlier start of the container wrote the line; this one sets no key.
    (_home / launch_cred_keys.FILE_NAME).write_text("SLACK_BOT_TOKEN\nKIRO_API_KEY\n")
    assert launch_api_key.saved_key() == "" and not launch_api_key.has_saved_key()
    # The owner saving it in Settings makes the line theirs.
    _write_env_updates({"KIRO_API_KEY": KEY})
    assert launch_api_key.saved_key() == KEY
    assert (_home / launch_cred_keys.FILE_NAME).read_text() == "SLACK_BOT_TOKEN\n"


def test_a_record_write_cut_short_keeps_the_other_launch_names(_home: Path, monkeypatch) -> None:
    from kiro_crew.config import launch_cred_keys

    record = _home / launch_cred_keys.FILE_NAME
    record.write_text("SLACK_BOT_TOKEN\nKIRO_API_KEY\n", encoding="utf-8")

    def cut_short(*_a: object, **_k: object) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(os, "replace", cut_short)
    launch_cred_keys.forget(["KIRO_API_KEY"])
    assert record.read_text(encoding="utf-8") == "SLACK_BOT_TOKEN\nKIRO_API_KEY\n"
