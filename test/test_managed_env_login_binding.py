"""A Delete's 404 marks a row under the sign-in id or the login nonce it was created under.

The credential here is the lane's real :func:`core_signin.vault_credential`, fed a stored
token shape: a refresh that rotates the refresh token keeps ``extra``, so the login nonce
stays while the sign-in id changes. The row keeps both (``signIn``, ``login``).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from managed_env_fake_box import FakeBox, FakeRegistry
from managed_env_fake_service import FakeService

from kiro_crew.managed_env import core_signin
from kiro_crew.managed_env import guard as guard_mod
from kiro_crew.managed_env import settings as lane_settings
from kiro_crew.managed_env.client import Credential, GuardRefused, SandboxClient, SandboxError
from kiro_crew.managed_env.engine import SandboxEngineError, SandboxLaunchEngine
from kiro_crew.managed_env.guard import SandboxGuard
from kiro_crew.managed_env.settings import LaneSettings

START = "https://start.example.com/start"
ARN = "arn:aws:codewhisperer:ex-test-1:000000000000:profile/EXAMPLE"
TAG = "kc-0a1b2c"
#: ``auth.store.LOGIN_NONCE_EXTRA_KEY``, spelled out so the stored shape reads plainly.
NONCE = "login_nonce"
NOT_FOUND = {"__type": "x#ResourceNotFoundException"}


def _token(refresh: str, nonce: str = "") -> SimpleNamespace:
    extra = {"start_url": START + "/", **({NONCE: nonce} if nonce else {})}
    return SimpleNamespace(
        identity="identity_center",
        extra=extra,
        access_token="tok",
        refresh_token=refresh,
        client_id="c",
        profile_arn=ARN,
    )


@pytest.fixture
def svc():
    f = FakeService()
    yield f
    f.close()


@pytest.fixture
def vault(monkeypatch):
    """The stored token ``vault_credential`` reads (``vault["token"]``)."""
    import kiro_crew.lts_sign_in as lts

    cfg = SimpleNamespace(
        dashboard=SimpleNamespace(feature_previews={"crew_client": True}),
        instances=SimpleNamespace(managed_env_start_url=START, managed_env_profile_arn=ARN),
    )
    monkeypatch.setattr(lane_settings, "_config", lambda c: c if c is not None else cfg)
    state = {"token": _token("refresh-a1", "login-a")}
    monkeypatch.setattr(lts, "run_coroutine", lambda coro: (coro.close(), state["token"])[1])
    monkeypatch.setattr("kiro_crew.auth.provider.kas_profile_arn", lambda t: t.profile_arn)
    return state


@pytest.fixture
def client(svc, vault, tmp_path):
    return SandboxClient(
        core_signin.vault_credential,
        SandboxGuard(tmp_path / "state"),
        settings=lambda: LaneSettings(endpoint=svc.endpoint),
        sleep=lambda s: None,
    )


def _marked(client, sid) -> bool:
    return any(r["execEnvironmentId"] == sid and "deletedAt" in r for r in client._guard.ledger())


def test_a_refresh_that_rotates_the_token_keeps_the_creators_404(client, svc, vault):
    sid = client.create_sandbox("crew-a")["execEnvironmentId"]
    vault["token"] = _token("refresh-a2", "login-a")  # a refresh rotated the refresh token
    del svc.sandboxes[sid]  # deleted elsewhere
    assert client.delete_sandbox(sid)["gone"] is True
    assert _marked(client, sid)


@pytest.mark.parametrize(
    "token",
    [_token("refresh-a3", "login-a2"), _token("refresh-b1", "login-b")],
    ids=["new-sign-in", "other-person"],
)
def test_a_404_under_another_login_marks_nothing(client, svc, vault, token):
    sid = client.create_sandbox("crew-a")["execEnvironmentId"]
    vault["token"] = token
    svc.answer("DeleteSandbox", 404, NOT_FOUND)
    with pytest.raises(GuardRefused) as ei:
        client.delete_sandbox(sid)
    assert ei.value.reason == "not_found_unconfirmed" and not _marked(client, sid)
    for value in ("login-a", "login-a2", "login-b", "refresh-a1", "refresh-b1"):
        assert value not in ei.value.message
    vault["token"] = _token("refresh-a1", "login-a")
    assert client.stop_sandbox(sid)["status"] == "STOPPING"


@pytest.mark.parametrize(
    "after, marked",
    [(_token("refresh-a1", "login-new"), True), (_token("refresh-a2", "login-new"), False)],
    ids=["first-refresh-keeps-token", "first-refresh-rotates"],
)
def test_a_row_made_before_an_old_tokens_first_refresh(client, svc, vault, after, marked):
    """A token stored before login nonces: its row binds the sign-in id, and the nonce its
    first refresh adds does not stand in for it (row B2 / B2r)."""
    vault["token"] = _token("refresh-a1")
    sid = client.create_sandbox("crew-a")["execEnvironmentId"]
    vault["token"] = after
    del svc.sandboxes[sid]
    if marked:
        assert client.delete_sandbox(sid)["gone"] is True
    else:
        with pytest.raises(GuardRefused):
            client.delete_sandbox(sid)
    assert _marked(client, sid) is marked


def test_a_nonce_changed_after_the_create_still_confirms_under_the_sign_in_id(client, svc, vault):
    sid = client.create_sandbox("crew-a")["execEnvironmentId"]
    vault["token"] = _token("refresh-a1", "login-other")  # same refresh token, other nonce
    del svc.sandboxes[sid]
    assert client.delete_sandbox(sid)["gone"] is True
    assert _marked(client, sid)


@pytest.mark.parametrize(
    "damaged",
    [None, "", "other", 5, 0, True, False, [], ["x"], {}, {"a": 1}],
    ids=repr,
)
def test_a_row_whose_ids_are_damaged_confirms_nothing_and_raises_nothing(
    client, svc, vault, damaged
):
    sid = client.create_sandbox("crew-a")["execEnvironmentId"]
    rows = client._guard.ledger()
    rows[0]["signIn"] = rows[0]["login"] = damaged
    client._guard._write(guard_mod.LEDGER_NAME, {"sandboxes": rows})
    del svc.sandboxes[sid]
    with pytest.raises(GuardRefused) as ei:
        client.delete_sandbox(sid)
    assert ei.value.reason == "not_found_unconfirmed" and not _marked(client, sid)


@pytest.mark.parametrize("row_ids", ["absent", "empty"])
def test_no_login_and_no_sign_in_id_confirm_nothing(svc, tmp_path, row_ids):
    """An empty id matches nothing: a row made with neither, or with both empty, is not
    marked by a 404 under a credential that has neither."""
    client = SandboxClient(
        lambda: Credential("tok"),
        SandboxGuard(tmp_path / "state"),
        settings=lambda: LaneSettings(endpoint=svc.endpoint),
    )
    sid = client.create_sandbox("crew-a")["execEnvironmentId"]
    rows = client._guard.ledger()
    assert "signIn" not in rows[0] and "login" not in rows[0]
    if row_ids == "empty":
        rows[0]["signIn"] = rows[0]["login"] = ""
        client._guard._write(guard_mod.LEDGER_NAME, {"sandboxes": rows})
    del svc.sandboxes[sid]
    with pytest.raises(GuardRefused):
        client.delete_sandbox(sid)
    assert svc.ops()[-1] == "DeleteSandbox" and not _marked(client, sid)


@pytest.mark.parametrize("stored", [5, True, ["x"], {"a": 1}], ids=repr)
def test_a_stored_nonce_that_is_not_a_string_is_no_login(client, svc, vault, stored):
    token = _token("refresh-a1")
    token.extra[NONCE] = stored
    vault["token"] = token
    assert core_signin.vault_credential().login == ""
    client.create_sandbox("crew-a")
    assert "login" not in client._guard.ledger()[0]


def test_a_rotation_still_ends_the_backoff(client, svc, vault):
    """The backoff reads the sign-in id, as on main: a rotated token is a new sign-in id."""
    svc.answer("ListSandboxes", 503, {})
    with pytest.raises(SandboxError):
        client.list_sandboxes()
    with pytest.raises(GuardRefused) as ei:
        client.list_sandboxes()
    assert ei.value.reason == "backoff"
    vault["token"] = _token("refresh-a2", "login-a")
    client.list_sandboxes()
    assert svc.ops() == ["ListSandboxes", "ListSandboxes"]


# ---- the launch's own cleanup after a rotation (rows Lrg, Lcrg) --------------------------


@pytest.fixture
def engine(client, svc):
    return SandboxLaunchEngine(
        client=client,
        registry_factory=FakeRegistry,
        run=FakeBox(),
        settings=lambda: LaneSettings(
            endpoint=svc.endpoint,
            ssh_region="ex-test-1",
            kas_endpoint="https://runtime.example.com",
            kas_control_plane_endpoint="https://control.example.com",
            kas_region="ex-test-1",
            box_token_path="/var/example/token",
            box_env_drop=("EXAMPLE_TOKEN",),
        ),
        sleep=lambda s: None,
        machine_shipped=lambda: True,
        ssh_block=lambda: True,
    )


def _rotate_and_lose(svc, vault):
    vault["token"] = _token("refresh-a2", "login-a")
    svc.sandboxes.pop("env-001", None)


def test_a_failed_launch_after_a_rotation_confirms_an_env_gone_elsewhere(engine, svc, vault):
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    box = engine._run
    real = box.__call__

    def run(host, script, **kw):
        if box.step_of(script) == "install":
            _rotate_and_lose(svc, vault)
        return real(host, script, **kw)

    engine._run = run
    box.fail.add("install")
    with pytest.raises(SandboxEngineError):
        engine.provision(tag=TAG, profile="crew-a")
    assert _marked(engine.client, "env-001")
    assert engine.teardown(tag=TAG, profile="crew-a", region="") is True


def test_a_cancel_after_a_rotation_confirms_an_env_gone_elsewhere(engine, svc, vault):
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    engine.provision(tag=TAG, profile="crew-a")
    _rotate_and_lose(svc, vault)
    assert engine.teardown(tag=TAG, profile="crew-a", region="") is True
    assert _marked(engine.client, "env-001")
