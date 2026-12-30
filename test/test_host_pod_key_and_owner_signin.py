"""A new host's two sign-ins: the saved Kiro API key (with the pod key), and the owner's code.

What is pinned:

* when ``pods.sign_in`` is ``api_key`` and a pod key is saved, the ``api_key`` hand-over
  carries the pod key and the mode in the same sealed payload, and the new host saves
  them as its own ``POST /api/pods/sign-in`` would; AWS-kept text, the job file, the
  host view, the answers and the logs hold neither key;
* a host without the pod sign-in still saves the engine key, and the host view's
  ``pod_key_sent`` says the host saved no pod key;
* ``limits().has_saved_pod_key`` is the same check the hand-over makes, and
  ``providers()[*].api_key_sign_in`` and ``limits().has_saved_key`` do not move with it;
* an app's ``skip_signin=False`` launch says it waits for the owner, and since when,
  without the code; the owner's own requests read the code, restart and skip it, and an
  app token gets none; a wait nobody answers ends, and the next launch is admitted.

The pod sign-in code itself (``dashboard/handlers/pod_sign_in.py``) is reached only
through ``cloud/pod_key_seam._pod_sign_in``. Where this build has none, those tests use a
stand-in of that one seam; the last test runs the real one where it exists.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import stat
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from test_host_api_key_sign_in import (  # noqa: F401 - the two fixtures are used by name
    INSTANCE,
    KEY,
    _cli,
    _Engine,
    _job_files,
    _no_key,
    _run,
    _save_key_here,
    _state,
    home_fixture,
    seam_fixture,
)

from kiro_crew import cli_kas_api_key
from kiro_crew.apps import hosts_sdk as hosts
from kiro_crew.cloud import api_key_handoff, api_key_seal
from kiro_crew.cloud import launch_job as lj
from kiro_crew.cloud import pod_key_seam, ssm
from kiro_crew.dashboard import handlers_cloud as hc
from kiro_crew.dashboard import handlers_cloud_signin_skip as skip_route
from kiro_crew.testing.synthetic_credentials import synth

#: The host that saves the key is POSIX; a Windows runner keeps no such mode bits.
_POSIX_MODES = os.name != "nt"

#: The pod key every test plants and then searches every output for.
POD_KEY = "ksk_pod_test_only_" + synth(24)
POD_KEY_NAME = "POD_KIRO_API_KEY"


def _no_secret(*texts: Any) -> None:
    _no_key(*texts)
    for text in texts:
        assert POD_KEY not in str(text), "the pod key leaked"


# ── a stand-in of the one seam: config mode in memory, the key in the real .env ──


class _PodsStandIn:
    def __init__(self) -> None:
        self.mode = "host"
        self.rows: list[tuple] = []
        self.locked = False
        self.launch_key = False
        self.writes: list[str] = []
        self.checked: list[tuple] = []

    def binding(self) -> pod_key_seam.PodSignIn:
        from kiro_crew.config.loader import read_env_file_credential
        from kiro_crew.pod.sign_in import usable_key

        def _refusal(names: tuple) -> Any:
            self.checked.append(tuple(names))
            if not self.locked:
                return None
            return web.json_response({"error": "held", "code": "locked"}, status=409)

        def _write(mode: str) -> str:
            self.writes.append(mode)
            before, self.mode = self.mode, mode
            return before

        def _pods_key() -> str:
            # As ``pod/sign_in.resolve`` decides it, with the mode held here.
            saved = usable_key(read_env_file_credential(POD_KEY_NAME))
            return saved if self.mode == "api_key" else ""

        def _restore(before: str, written: dict) -> None:
            # As the route's ``_restore_pods``: only a mode still holding what was written.
            if self.mode == written.get("sign_in"):
                self.mode = before

        return pod_key_seam.PodSignIn(
            key_name=POD_KEY_NAME,
            modes=("host", "api_key"),
            pods_key=_pods_key,
            usable_key=usable_key,
            saved_mode=lambda: self.mode,
            launch_owns_key=lambda: self.launch_key,
            mode_refusal=_refusal,
            write_mode=_write,
            restore_mode=_restore,
            audit=lambda *row: self.rows.append(row),
        )


@pytest.fixture()
def pods(monkeypatch: pytest.MonkeyPatch) -> _PodsStandIn:
    stand_in = _PodsStandIn()
    monkeypatch.setattr(pod_key_seam, "_pod_sign_in", stand_in.binding)
    return stand_in


def _save_pod_key_here(home: Path, key: str = POD_KEY) -> None:
    env = home / ".env"
    text = env.read_text(encoding="utf-8") if env.exists() else ""
    env.write_text(text + f"{POD_KEY_NAME}={key}\n", encoding="utf-8")


def test_the_pod_key_goes_only_with_api_key_mode_and_a_usable_key(_home: Path, pods) -> None:
    assert pod_key_seam.pod_key_to_send() == ""
    _save_pod_key_here(_home)
    assert pod_key_seam.pod_key_to_send() == "", "mode host keeps the pod key home"
    pods.mode = "api_key"
    assert pod_key_seam.pod_key_to_send() == POD_KEY
    (_home / ".env").write_text(f"{POD_KEY_NAME}=has space\n", encoding="utf-8")
    assert pod_key_seam.pod_key_to_send() == ""
    _save_pod_key_here(_home)
    # A line an earlier start of a container launch wrote is not the owner's.
    (_home / ".env-launch-keys").write_text(f"{POD_KEY_NAME}\n", encoding="utf-8")
    assert pod_key_seam.pod_key_to_send() == ""


def test_a_build_without_the_pod_sign_in_sends_none_and_saves_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pod_key_seam, "_pod_sign_in", lambda: None)
    assert pod_key_seam.pod_key_to_send() == ""
    assert pod_key_seam.save_pod_key_here(POD_KEY, "api_key")[0] == pod_key_seam.UNSUPPORTED


def test_the_host_save_refuses_and_puts_the_mode_back(
    _home: Path, pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert pod_key_seam.save_pod_key_here(POD_KEY, "sideways")[0] == "invalid_mode"
    assert pod_key_seam.save_pod_key_here("has space", "api_key")[0] == "invalid_key"
    pods.locked = True
    assert pod_key_seam.save_pod_key_here(POD_KEY, "api_key")[0] == "locked"
    pods.locked = False

    def _fail(_updates: dict) -> None:
        raise OSError("disk")

    monkeypatch.setattr("kiro_crew.dashboard.handlers.messaging._write_env_updates", _fail)
    code, message = pod_key_seam.save_pod_key_here(POD_KEY, "api_key")
    assert code == "env_write_failed" and pods.mode == "host"
    assert pods.rows == []
    _no_secret(message, pods.rows)


def test_the_host_save_refuses_before_any_write_and_writes_only_a_change(
    _home: Path, pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    env: list[dict] = []
    monkeypatch.setattr("kiro_crew.dashboard.handlers.messaging._write_env_updates", env.append)
    pods.launch_key = True
    assert pod_key_seam.save_pod_key_here(POD_KEY, "api_key")[0] == "launch_key"
    pods.launch_key = False
    pods.locked = True
    assert pod_key_seam.save_pod_key_here(POD_KEY, "api_key")[0] == "locked"
    assert (pods.writes, env, pods.rows) == ([], [], []), "a refusal came after a write"
    pods.locked = False
    # The mode already in effect is neither written nor checked against an override.
    pods.mode = "api_key"
    pods.checked.clear()
    assert pod_key_seam.save_pod_key_here(POD_KEY, "api_key") == ("", "")
    assert pods.writes == [] and pods.checked == [()]
    assert env == [{POD_KEY_NAME: POD_KEY}]


def test_the_real_seam_sends_what_the_pods_decision_gives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.pod import sign_in as pod_sign_in

    asked: list[tuple] = []

    def _resolve(env_data: Any, host_home: str, **_kw: Any) -> Any:
        asked.append((dict(env_data), host_home))
        return pod_sign_in.PodSignIn(pod_sign_in.MODE_API_KEY, POD_KEY)

    monkeypatch.setattr(pod_sign_in, "resolve", _resolve)
    assert pod_key_seam.pod_key_to_send() == POD_KEY
    assert asked and asked[0][0] == {}, "a new host's pods record no choice of their own"
    monkeypatch.setattr(
        pod_sign_in, "resolve", lambda *_a, **_k: pod_sign_in.PodSignIn(pod_sign_in.MODE_HOST)
    )
    assert pod_key_seam.pod_key_to_send() == ""


# ── the hand-over, gateway home to host home ──────────────────────────────────


class _Box:
    """``ssm.run_command`` running the host's flags in this process, in the host's home."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, host_home: Path) -> None:
        self.monkeypatch = monkeypatch
        self.host_home = host_home
        self.kept: list[str] = []

    def __call__(self, instance_id: str, command: str, profile: str = "", region: str = "", **_):
        import os

        gateway_home = os.environ["KIROCREW_HOME"]
        self.monkeypatch.setenv("KIROCREW_HOME", str(self.host_home))
        try:
            if "--api-key-receive" in command:
                code, out, err = _cli(cli_kas_api_key._receive)
            else:
                match = re.search(r"printf '%s\\n' (\S+) \|", command)
                assert match, command
                [payload] = shlex.split(match.group(1))
                code, out, err = _cli(cli_kas_api_key._sealed, payload + "\n")
        finally:
            self.monkeypatch.setenv("KIROCREW_HOME", gateway_home)
        self.kept += [command, out, err]
        return ssm.CommandResult("Success" if code == 0 else "Failed", out, err, code)


@pytest.fixture()
def host_home(tmp_path: Path) -> Path:
    home = tmp_path / "new-host"
    home.mkdir()
    return home


def test_the_pod_key_rides_the_same_sealed_payload_and_lands_as_the_route_saves_it(
    _home: Path, host_home: Path, pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = _Box(monkeypatch, host_home)
    monkeypatch.setattr(ssm, "run_command", box)
    result = api_key_handoff.hand_over(INSTANCE, "dev", "us-east-1", KEY, POD_KEY, "api_key")
    assert result == (True, "", True, False)
    env = (host_home / ".env").read_text(encoding="utf-8")
    assert f"KIRO_API_KEY={KEY}" in env and f"{POD_KEY_NAME}={POD_KEY}" in env
    assert not _POSIX_MODES or stat.S_IMODE((host_home / ".env").stat().st_mode) == 0o600
    assert pods.mode == "api_key"
    assert pods.rows == [("cloud_launch", "save", "success", "mode=api_key key=replaced")]
    # Everything AWS keeps: both scripts and both outputs.
    _no_secret(*box.kept)


def test_a_host_without_the_pod_sign_in_still_takes_the_engine_key(
    _home: Path, host_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pod_key_seam, "_pod_sign_in", lambda: None)
    box = _Box(monkeypatch, host_home)
    monkeypatch.setattr(ssm, "run_command", box)
    result = api_key_handoff.hand_over(INSTANCE, "", "", KEY, POD_KEY, "api_key")
    assert result.ok is True and result.pod_key is False
    env = (host_home / ".env").read_text(encoding="utf-8")
    assert f"KIRO_API_KEY={KEY}" in env and POD_KEY_NAME not in env
    _no_secret(*box.kept)


def test_a_bundle_without_a_pod_key_is_the_bare_key() -> None:
    assert api_key_seal.bundle(KEY) == KEY
    assert api_key_seal.unbundle(KEY) == (KEY, "", "")
    assert api_key_seal.unbundle(api_key_seal.bundle(KEY, POD_KEY, "api_key")) == (
        KEY,
        POD_KEY,
        "api_key",
    )
    with pytest.raises(api_key_seal.SealError):
        api_key_seal.unbundle('{"kiro_api_key": 1}')


# ── the launch and the host view ──────────────────────────────────────────────


class _PodEngine(_Engine):
    def __init__(self, *, saved: bool = True) -> None:
        super().__init__()
        self.pod_keys: list[str] = []
        self.saved = saved

    def sign_in_with_api_key(
        self, *, instance_id, profile, region, api_key, pod_key="", pod_mode=""
    ):
        self.calls.append("sign_in_with_api_key")
        self.keys.append(api_key)
        self.pod_keys.append(pod_key)
        return api_key_handoff.Handoff(True, "", bool(pod_key) and self.saved)


def test_an_app_host_signed_in_with_the_key_reports_whether_the_pod_key_went(
    tmp_path: Path, _home: Path, pods, seam, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    _save_key_here(_home)
    _save_pod_key_here(_home)
    pods.mode = "api_key"
    eng = _PodEngine()
    state = _state(tmp_path, eng)
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": state})
    limits = _run(sdk.limits())
    assert limits["has_saved_key"] is True and limits["has_saved_pod_key"] is True
    host = _run(sdk.launch("aws_ec2", "dev", size_key="light", sign_in="api_key"))
    assert eng.pod_keys == [POD_KEY]
    assert host["signed_in"] is True and host["pod_key_sent"] is True
    # An engine from before the pod key keyword gets the engine key alone.
    plain = _Engine()
    state = _state(tmp_path / "plain", plain)
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": state})
    host2 = _run(sdk.launch("aws_ec2", "dev", size_key="light", sign_in="api_key"))
    assert plain.keys == [KEY] and host2["pod_key_sent"] is False
    _no_secret(
        json.dumps(host),
        json.dumps(host2),
        json.dumps(limits),
        json.dumps(seam),
        _job_files(tmp_path),
        _job_files(tmp_path / "plain"),
        caplog.text,
    )


def test_the_pod_key_does_not_move_the_api_key_answers(
    tmp_path: Path, _home: Path, pods, seam
) -> None:
    _save_key_here(_home)
    state = _state(tmp_path, _PodEngine())
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": state})

    def _answers() -> tuple:
        limits = _run(sdk.limits())
        lanes = {p["id"]: p["api_key_sign_in"] for p in _run(sdk.providers())}
        return limits["has_saved_key"], lanes, limits["has_saved_pod_key"]

    before = _answers()
    _save_pod_key_here(_home)
    pods.mode = "api_key"
    after = _answers()
    assert before[:2] == after[:2]
    assert (before[2], after[2]) == (False, True)
    assert after[2] is bool(pod_key_seam.pod_key_to_send())


# ── the device-code sign-in of an app's host ──────────────────────────────────


class _CodeHandle:
    already_logged_in = False
    url = "https://device.example/?user_code=WXYZ-9876"
    code = "WXYZ-9876"
    ports: list = []
    error = ""

    def __init__(self, on_wait: Any = None, signed: bool = False) -> None:
        self.on_wait = on_wait
        self.signed = signed

    def wait(self, cancel: Any) -> bool:
        if self.on_wait is not None:
            self.on_wait()
        return self.signed

    def close(self) -> None:
        pass

    def abort(self) -> bool:
        return True


class _CodeEngine(_Engine):
    def __init__(self, handle: _CodeHandle) -> None:
        super().__init__()
        self.handle = handle

    def begin_signin(self, *, instance_id: str, profile: str, region: str) -> Any:
        self.calls.append("begin_signin")
        return self.handle


def _req(state: Any, path: str, job_id: str, *, app: str = "") -> web.Request:
    http = web.Application()
    http["state"] = state
    req = make_mocked_request("POST", path, app=http, match_info={"id": job_id})
    req["user"] = "owner-1"
    req["app"] = app
    return req


def _body(resp: web.Response) -> dict:
    return json.loads(resp.body.decode("utf-8"))


def test_an_app_device_code_launch_waits_for_the_owner_and_never_shows_the_code(
    tmp_path: Path, seam
) -> None:
    seen: dict = {}
    handle = _CodeHandle()
    eng = _CodeEngine(handle)
    state = _state(tmp_path, eng)

    def _during() -> None:
        [job] = state.cloud_launch_store.list()
        seen["view"] = hosts.host_view(job)

    handle.on_wait = _during
    sdk = hosts.AppHostsSDK("host-app", http_app={"state": state})
    host = _run(sdk.launch("aws_ec2", "dev", size_key="light", skip_signin=False))

    waiting = seen["view"]
    assert waiting["status"] == lj.AWAITING_SIGNIN and waiting["awaiting_owner_signin"] is True
    assert waiting["signin_waiting_since"] > 0 and waiting["signed_in"] is False
    assert "WXYZ-9876" not in json.dumps(waiting)
    # Nobody approved: the wait ended, the host is up, not signed in, not skipped.
    assert host["status"] == lj.DONE and host["awaiting_owner_signin"] is False
    assert host["signin_waiting_since"] == 0.0 and host["signed_in"] is False
    assert host["signin_skipped"] is False and host["sign_in"] == "device_code"
    signin = next(s for s in host["steps"] if s["key"] == lj.STEP_SIGNIN)
    assert signin["state"] == lj.STEP_SKIPPED
    assert "WXYZ-9876" not in json.dumps(host) + json.dumps(seam)
    # The one-launch lock is free again: the next launch is admitted.
    second = _run(sdk.launch("aws_ec2", "dev", size_key="light"))
    assert second["status"] == lj.DONE


@pytest.mark.asyncio
async def test_the_owner_reads_restarts_and_skips_an_app_hosts_code_and_an_app_cannot(
    tmp_path: Path,
) -> None:
    handle = _CodeHandle(signed=True)
    state = _state(tmp_path, _CodeEngine(handle))
    store = state.cloud_launch_store
    job = store.create(profile="dev", region="us-east-1", size_key="light", launched_by="host-app")
    job.status, job.instance_id, job.tag = lj.AWAITING_SIGNIN, INSTANCE, "kc-app"
    for key in (lj.STEP_PREFLIGHT, lj.STEP_PROVISION):
        job.step(key).state = lj.STEP_DONE
    job.step(lj.STEP_SIGNIN).state = lj.STEP_ACTIVE
    job.signin = lj.SigninPrompt(url=handle.url, code=handle.code, shown_at=1.0)
    store.save(job)

    path = f"/api/cloud/launch/{job.id}/signin"
    owner = await hc.api_cloud_launch_signin(_req(state, path, job.id))
    assert owner.status == 200 and _body(owner)["signin"]["code"] == "WXYZ-9876"
    for route, sub in (
        (hc.api_cloud_launch_signin, ""),
        (hc.api_cloud_launch_signin_restart, "/restart"),
        (skip_route.api_cloud_launch_signin_skip, "/skip"),
    ):
        refused = await route(_req(state, path + sub, job.id, app="host-app"))
        assert refused.status == 403, sub
        assert "WXYZ-9876" not in refused.body.decode("utf-8")

    # The wait ran out: the owner starts it over, and the new code is approved.
    job.status = lj.DONE
    job.step(lj.STEP_SIGNIN).state = lj.STEP_SKIPPED
    job.step(lj.STEP_CONNECT).state = lj.STEP_DONE
    store.save(job)
    restarted = await hc.api_cloud_launch_signin_restart(_req(state, path + "/restart", job.id))
    assert restarted.status in (200, 202)
    view = hosts.host_view(store.get(job.id))
    assert view["signed_in"] is True and view["awaiting_owner_signin"] is False


def test_the_real_pod_sign_in_seam_reads_and_saves_as_the_route_does(
    _home: Path, host_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("kiro_crew.dashboard.handlers.pod_sign_in")
    rows: list[dict] = []

    class _Sel:
        def log_api_access(self, **kw: Any) -> None:
            rows.append(kw)

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Sel())
    (_home / "config.json").write_text(json.dumps({"pods": {"sign_in": "api_key"}}))
    # The host's owner chose host_login before: the hand-over sets the mode and keeps that.
    (host_home / "config.json").write_text(
        json.dumps({"pods": {"sign_in": "host_login", "host_login_allowed": True}})
    )
    _save_pod_key_here(_home)
    assert pod_key_seam.pod_key_to_send() == POD_KEY
    monkeypatch.setenv("KIROCREW_HOME", str(host_home))
    assert pod_key_seam.save_pod_key_here(POD_KEY, "api_key") == ("", "")
    from kiro_crew.dashboard.handlers import pod_sign_in

    got = pod_sign_in.state()
    assert (got["mode"], got["has_key"]) == ("api_key", True)
    assert got["host_login_allowed"] is True
    saved = json.loads((host_home / "config.json").read_text())["pods"]
    assert saved == {"sign_in": "api_key", "host_login_allowed": True}
    assert not _POSIX_MODES or stat.S_IMODE((host_home / ".env").stat().st_mode) == 0o600
    _no_secret(json.dumps(rows, default=str))
    import os

    assert POD_KEY not in os.environ.values()


def test_the_real_seam_puts_the_mode_back_when_the_key_cannot_be_written(
    host_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route's own undo takes what was written too; the host's mode stays ``host``."""
    pytest.importorskip("kiro_crew.dashboard.handlers.pod_sign_in")
    rows: list[dict] = []

    class _Sel:
        def log_api_access(self, **kw: Any) -> None:
            rows.append(kw)

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Sel())
    (host_home / "config.json").write_text(json.dumps({"pods": {"sign_in": "host"}}))
    monkeypatch.setenv("KIROCREW_HOME", str(host_home))

    def _fail(_updates: dict) -> None:
        raise OSError("disk")

    monkeypatch.setattr("kiro_crew.dashboard.handlers.messaging._write_env_updates", _fail)
    assert pod_key_seam.save_pod_key_here(POD_KEY, "api_key")[0] == "env_write_failed"
    from kiro_crew.config.loader import KiroCrewConfig

    assert KiroCrewConfig.load().pods.sign_in == "host"
    assert rows == []
    _no_secret(json.dumps(rows, default=str))
