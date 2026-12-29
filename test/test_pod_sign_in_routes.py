"""``/api/pods/sign-in``: the owner saves the pods' Kiro API key; a granted app changes the mode only.

No response, refusal or audit row carries the key.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
from types import SimpleNamespace

import pytest

from kiro_crew.apps import core_route_grants
from kiro_crew.config.loader_credentials import CRED_POD_KIRO_API_KEY
from kiro_crew.dashboard.handlers import agents, kas_login
from kiro_crew.dashboard.handlers import pod_sign_in as handler
from kiro_crew.testing.synthetic_credentials import synth

_KEY = "ksk_" + synth(40)
_OTHER_KEY = "ksk_" + synth(40, seed=5)


class _Request:
    """A dashboard request: the machine owner's by default, an app token's with *app*."""

    def __init__(self, body=None, *, app="", user="local-app", path="/api/pods/sign-in"):
        self.app = {"state": SimpleNamespace(owner_id="")}
        self._body = body
        self.path = path
        self._items = {"app": app, "user": user}

    def __getitem__(self, key):
        return self._items[key]

    def __contains__(self, key):
        return key in self._items

    def get(self, key, default=""):
        return self._items.get(key, default)

    async def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


@pytest.fixture
def home(monkeypatch, tmp_path):
    """A data home of its own, a recorded audit log, and one app holding the grant."""
    crew = tmp_path / "crew"
    crew.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.delenv(CRED_POD_KIRO_API_KEY, raising=False)
    # A runner the container entrypoint started may carry the launch-ownership marker.
    monkeypatch.delenv("_KIROCREW_LAUNCH_CRED_KEYS", raising=False)
    monkeypatch.setattr(agents, "_config_lock", asyncio.Lock())
    rows: list[dict] = []

    class _Sel:
        def log_api_access(self, **kwargs):
            rows.append(kwargs)

    monkeypatch.setattr(kas_login, "sel", lambda: _Sel())
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Sel())
    monkeypatch.setattr(handler, "_app_holds", lambda app, path: app == "dev-fleet")
    crew_rows = SimpleNamespace(path=crew, rows=rows)
    yield crew_rows
    # Saving a key puts it in this process's environment, as every .env credential.
    os.environ.pop(CRED_POD_KIRO_API_KEY, None)


def _env(crew) -> str:
    path = crew / ".env"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _mode(crew) -> str | None:
    path = crew / "config.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8")).get("pods", {}).get("sign_in")


def _part(resp, expected: dict) -> bool:
    """Whether *resp*'s JSON holds *expected* (the reply also carries the lend facts)."""
    body = json.loads(resp.text)
    return {k: body.get(k) for k in expected} == expected


def _no_key_anywhere(resp, rows) -> None:
    assert _KEY not in resp.text and _OTHER_KEY not in resp.text
    assert _KEY not in repr(rows) and _OTHER_KEY not in repr(rows)


@pytest.mark.asyncio
async def test_the_owner_saves_the_key_and_the_mode(home):
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": f" {_KEY} "}))
    assert resp.status == 200, resp.text
    assert _part(resp, {"ok": True, "mode": "api_key", "has_key": True})
    assert f"{CRED_POD_KIRO_API_KEY}={_KEY}\n" in _env(home.path)
    assert "KIRO_API_KEY=" not in _env(home.path).replace(CRED_POD_KIRO_API_KEY, "")
    assert _mode(home.path) == "api_key"
    if os.name == "posix":
        assert stat.S_IMODE((home.path / ".env").stat().st_mode) == 0o600
    _no_key_anywhere(resp, home.rows)
    got = await handler.api_pod_sign_in_get(_Request())
    assert _part(got, {"mode": "api_key", "has_key": True})
    _no_key_anywhere(got, home.rows)


@pytest.mark.asyncio
async def test_a_replaced_key_leaves_one_line(home):
    await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _OTHER_KEY}))
    assert resp.status == 200, resp.text
    assert _env(home.path).count(CRED_POD_KIRO_API_KEY) == 1
    assert _OTHER_KEY in _env(home.path) and _KEY not in _env(home.path)
    _no_key_anywhere(resp, home.rows)


@pytest.mark.asyncio
async def test_api_key_with_no_key_saved_is_refused(home):
    for request in (_Request({"mode": "api_key"}), _Request({"mode": "api_key"}, app="dev-fleet")):
        resp = await handler.api_pod_sign_in_save(request)
        assert resp.status == 409
        assert json.loads(resp.text)["code"] == "no_key"
    assert _mode(home.path) is None


@pytest.mark.asyncio
async def test_a_granted_app_changes_the_mode_only(home):
    await handler.api_pod_sign_in_save(_Request({"mode": "host", "key": _KEY}))
    app = "dev-fleet"
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key"}, app=app))
    assert resp.status == 200, resp.text
    assert _part(resp, {"ok": True, "mode": "api_key", "has_key": True})
    resp = await handler.api_pod_sign_in_save(
        _Request({"mode": "api_key", "key": _OTHER_KEY}, app=app)
    )
    assert resp.status == 403
    assert json.loads(resp.text)["code"] == "key_needs_owner"
    assert _KEY in _env(home.path) and _OTHER_KEY not in _env(home.path)
    path = "/api/pods/sign-in/remove"
    resp = await handler.api_pod_sign_in_remove(_Request({}, app=app, path=path))
    assert resp.status == 403
    assert json.loads(resp.text)["code"] == "key_needs_owner"
    assert _KEY in _env(home.path)
    got = await handler.api_pod_sign_in_get(_Request(app=app))
    assert _part(got, {"mode": "api_key", "has_key": True})
    _no_key_anywhere(got, home.rows)
    assert any(row.get("caller") == "app:dev-fleet" for row in home.rows)


@pytest.mark.asyncio
async def test_an_app_without_the_grant_and_a_teammate_are_refused(home):
    resp = await handler.api_pod_sign_in_get(_Request(app="other-app"))
    assert resp.status == 403
    assert json.loads(resp.text)["code"] == "app_not_granted"
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "host"}, app="other-app"))
    assert resp.status == 403
    request = _Request({"mode": "host", "key": _KEY}, user="teammate@example.com")
    request.app["state"].owner_id = "owner@example.com"
    resp = await handler.api_pod_sign_in_save(request)
    assert resp.status == 403
    assert _env(home.path) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body,code",
    [
        ({"mode": "api"}, "invalid_mode"),
        ({}, "invalid_mode"),
        ({"mode": "api_key", "key": 7}, "invalid_key"),
        ({"mode": "api_key", "key": "has space in it"}, "invalid_key"),
    ],
)
async def test_a_bad_body_is_refused_without_writing(home, body, code):
    resp = await handler.api_pod_sign_in_save(_Request(body))
    assert resp.status == 400
    assert json.loads(resp.text)["code"] == code
    assert _env(home.path) == "" and _mode(home.path) is None


@pytest.mark.asyncio
async def test_remove_deletes_the_key_and_goes_back_to_host(home):
    await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    path = "/api/pods/sign-in/remove"
    resp = await handler.api_pod_sign_in_remove(_Request({}, path=path))
    assert resp.status == 200, resp.text
    assert _part(resp, {"ok": True, "mode": "host", "has_key": False})
    assert CRED_POD_KIRO_API_KEY not in _env(home.path)
    assert _mode(home.path) == "host"


@pytest.mark.asyncio
async def test_a_failed_env_write_puts_the_mode_back(home, monkeypatch):
    async def _fail(env, rollback):
        await rollback()
        raise OSError("disk full")

    monkeypatch.setattr("kiro_crew.dashboard.handlers.messaging._write_env_or_roll_back", _fail)
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    assert resp.status == 500
    assert json.loads(resp.text)["code"] == "env_write_failed"
    assert _mode(home.path) is None
    _no_key_anywhere(resp, home.rows)


@pytest.mark.asyncio
async def test_a_failed_env_write_leaves_a_newer_value_another_writer_saved(home, monkeypatch):
    from kiro_crew.config.loader import update_config_locked

    def _cli_set(doc):
        doc["pods"]["sign_in"] = "host_login"
        return doc

    async def _fail(env, rollback):
        # `kirocrew config set pods.sign_in host_login` lands between the two writes.
        await asyncio.to_thread(update_config_locked, mutate=_cli_set)
        await rollback()
        raise OSError("disk full")

    monkeypatch.setattr("kiro_crew.dashboard.handlers.messaging._write_env_or_roll_back", _fail)
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    assert resp.status == 500
    assert _mode(home.path) == "host_login"


@pytest.mark.asyncio
async def test_a_failed_env_write_keeps_a_newer_value_that_only_compares_equal(home, monkeypatch):
    from kiro_crew.config.loader import update_config_locked

    (home.path / "config.json").write_text(
        json.dumps({"pods": {"host_login_allowed": True}}), encoding="utf-8"
    )

    def _cli_set(doc):
        doc["pods"]["host_login_allowed"] = 0  # a whole-file import keeps the JSON type
        return doc

    async def _fail(env, rollback):
        await asyncio.to_thread(update_config_locked, mutate=_cli_set)
        await rollback()
        raise OSError("disk full")

    monkeypatch.setattr("kiro_crew.dashboard.handlers.messaging._write_env_or_roll_back", _fail)
    resp = await handler.api_pod_sign_in_save(
        _Request({"mode": "api_key", "key": _KEY, "host_login_allowed": False})
    )
    assert resp.status == 500
    doc = json.loads((home.path / "config.json").read_text(encoding="utf-8"))
    assert doc["pods"]["host_login_allowed"] == 0
    assert doc["pods"]["host_login_allowed"] is not True


@pytest.mark.asyncio
async def test_a_config_edit_waiting_for_review_answers_409_and_writes_nothing(home, monkeypatch):
    from kiro_crew.config.loader_document import PendingEditBlocksSave

    def _pending(values):
        raise PendingEditBlocksSave("config.json")

    monkeypatch.setattr(handler, "_write_pods", _pending)
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    assert resp.status == 409, resp.text
    assert json.loads(resp.text)["code"] == PendingEditBlocksSave("config.json").code
    assert _mode(home.path) is None and _KEY not in _env(home.path)
    _no_key_anywhere(resp, home.rows)


@pytest.mark.asyncio
async def test_an_unreadable_env_file_reads_as_not_known_not_as_no_key(home, monkeypatch):
    await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))

    def _unreadable(definitive=None):
        if definitive is not None:
            definitive.append(False)
        return ""

    monkeypatch.setattr(handler, "_saved_key", _unreadable)
    body = json.loads((await handler.api_pod_sign_in_get(_Request())).text)
    assert body["has_key"] is None and body["usable"]["api_key"] is False


@pytest.mark.asyncio
async def test_choosing_api_key_resolves_the_value_it_read_once(home, monkeypatch):
    await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    assert (await handler.api_pod_sign_in_save(_Request({"mode": "host"}))).status == 200
    reads: list[int] = []
    real = handler._saved_key

    def _then_unreadable(definitive=None):
        # The first read finds the key; any later one hits a sharing violation.
        reads.append(1)
        if len(reads) == 1:
            return real(definitive)
        if definitive is not None:
            definitive.append(False)
        return ""

    monkeypatch.setattr(handler, "_saved_key", _then_unreadable)
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key"}))
    assert resp.status == 200, resp.text
    assert _mode(home.path) == "api_key"


@pytest.mark.asyncio
async def test_a_failed_mode_write_writes_no_key(home, monkeypatch):
    def _fail(values):
        raise OSError("disk full")

    monkeypatch.setattr(handler, "_write_pods", _fail)
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    assert resp.status == 500 and json.loads(resp.text)["code"] == "config_write_failed"
    assert _mode(home.path) is None and _KEY not in _env(home.path)
    assert [r["outcome"] for r in home.rows] == ["failed"]
    _no_key_anywhere(resp, home.rows)


@pytest.mark.asyncio
async def test_a_cancelled_request_still_writes_both_and_its_audit_row(home, monkeypatch):
    from kiro_crew.dashboard.handlers import messaging

    started, release = asyncio.Event(), asyncio.Event()
    real = messaging._write_env_or_roll_back

    async def _slow(env, rollback):
        started.set()
        await release.wait()
        return await real(env, rollback=rollback)

    monkeypatch.setattr(messaging, "_write_env_or_roll_back", _slow)
    done = asyncio.Event()
    commit = handler._commit_and_audit

    async def _commit_and_audit(*a, **k):
        try:
            return await commit(*a, **k)
        finally:
            done.set()

    monkeypatch.setattr(handler, "_commit_and_audit", _commit_and_audit)
    task = asyncio.ensure_future(
        handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    )
    try:
        barrier = asyncio.ensure_future(started.wait())
        await asyncio.wait({barrier, task}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
        assert barrier.done() and not task.done(), "the save never reached its .env write"
        # The client goes away mid-write: the mode is on disk, the key not yet.
        task.cancel()
        for _ in range(5):
            await asyncio.sleep(0)
        # The request keeps the config lock until its write is done, so no later
        # request reads or writes in between.
        assert not task.done() and agents._config_lock.locked()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=30)
    assert done.is_set() and not agents._config_lock.locked()
    assert _mode(home.path) == "api_key" and _KEY in _env(home.path)
    assert [r["outcome"] for r in home.rows] == ["success"]


def test_an_app_holds_the_route_only_inside_its_namespace(monkeypatch):
    seen: list[tuple[str, str, str]] = []

    def _answer(name, path, namespace):
        seen.append((name, path, namespace))
        return core_route_grants._HOLDS

    monkeypatch.setattr(core_route_grants, "_app_answer", _answer)
    ns = "/api/pods/sign-in"
    assert core_route_grants.app_holds_route("dev-fleet", ns, ns) is True
    assert core_route_grants.app_holds_route("dev-fleet", ns + "/remove", ns) is True
    assert (
        core_route_grants.app_holds_route("dev-fleet", "/api/pods/host-sign-in/token", ns) is False
    )
    assert core_route_grants.app_holds_route("../escape", ns, ns) is False
    assert core_route_grants.app_holds_route("", ns, ns) is False
    assert len(seen) == 2


@pytest.mark.asyncio
async def test_a_launch_set_key_is_neither_replaced_nor_removed(home, monkeypatch):
    # A container entrypoint writes a launch key back at every start.
    monkeypatch.setenv("_KIROCREW_LAUNCH_CRED_KEYS", f"KIRO_API_KEY {CRED_POD_KIRO_API_KEY}")
    (home.path / ".env").write_text(f"{CRED_POD_KIRO_API_KEY}={_KEY}\n", encoding="utf-8")
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _OTHER_KEY}))
    assert resp.status == 409 and json.loads(resp.text)["code"] == "launch_key"
    resp = await handler.api_pod_sign_in_remove(_Request({}, path="/api/pods/sign-in/remove"))
    assert resp.status == 409 and json.loads(resp.text)["code"] == "launch_key"
    assert _env(home.path) == f"{CRED_POD_KIRO_API_KEY}={_KEY}\n"
    # The mode alone still changes.
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key"}))
    assert resp.status == 200, resp.text
    _no_key_anywhere(resp, home.rows)


@pytest.mark.asyncio
async def test_remove_deletes_a_key_line_an_empty_later_line_shadows(home):
    (home.path / ".env").write_text(
        f"{CRED_POD_KIRO_API_KEY}={_KEY}\nOTHER=1\n{CRED_POD_KIRO_API_KEY}=\n", encoding="utf-8"
    )
    resp = await handler.api_pod_sign_in_remove(_Request({}, path="/api/pods/sign-in/remove"))
    assert resp.status == 200, resp.text
    assert _KEY not in _env(home.path) and "OTHER=1" in _env(home.path)


@pytest.mark.asyncio
async def test_an_override_refuses_only_a_request_that_writes_its_key(home):
    (home.path / "config.local.json").write_text(
        json.dumps({"pods": {"host_login_allowed": False}}), encoding="utf-8"
    )
    # Replacing and removing the key write no pods.host_login_allowed.
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    assert resp.status == 200, resp.text
    resp = await handler.api_pod_sign_in_remove(_Request({}, path="/api/pods/sign-in/remove"))
    assert resp.status == 200, resp.text
    assert _KEY not in _env(home.path)
    # Withdrawing a consent the override already holds off changes nothing, so it
    # writes nothing and the override has nothing to refuse.
    before = (home.path / "config.json").read_bytes()
    resp = await handler.api_pod_sign_in_save(
        _Request({"mode": "host", "host_login_allowed": False})
    )
    assert resp.status == 200, resp.text
    assert (home.path / "config.json").read_bytes() == before


@pytest.mark.asyncio
async def test_an_override_still_refuses_a_request_that_would_change_its_key(home, monkeypatch):
    from kiro_crew import pod_host_sign_in as phs

    monkeypatch.setattr(phs, "host_can_lend", lambda: True)
    monkeypatch.setattr(handler, "state", lambda: {"host_signed_in": True})
    (home.path / "config.local.json").write_text(
        json.dumps({"pods": {"host_login_allowed": False}}), encoding="utf-8"
    )
    # host_login writes host_login_allowed=true, which the pinned false would hide.
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "host_login"}))
    assert resp.status == 409 and json.loads(resp.text)["code"] == "local_override"
    assert _mode(home.path) is None


@pytest.mark.asyncio
async def test_a_key_reference_that_resolves_to_nothing_is_no_usable_key(home):
    (home.path / ".env").write_text(f"{CRED_POD_KIRO_API_KEY}=secret://gone\n", encoding="utf-8")
    got = json.loads((await handler.api_pod_sign_in_get(_Request())).text)
    assert got["has_key"] is True and got["usable"]["api_key"] is False
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key"}))
    assert resp.status == 409 and json.loads(resp.text)["code"] == "no_key"


@pytest.mark.asyncio
async def test_the_status_route_reports_the_boots_own_decision(home, monkeypatch):
    from kiro_crew import pod_host_sign_in as phs
    from kiro_crew.pod import sign_in as pod_sign_in

    monkeypatch.setattr(phs, "host_can_lend", lambda: True)
    monkeypatch.setattr(phs, "lend_grant_held", lambda: True)
    monkeypatch.setattr(phs, "preview_on", lambda cfg: True)
    # No dashboard socket: a Windows gateway, or one serving TCP only.
    monkeypatch.setattr(phs, "host_socket_for_pod", lambda port, cfg=None, host_login=False: None)
    body = json.loads((await handler.api_pod_sign_in_get(_Request())).text)
    assert body["lend_usable"] is False
    assert body["usable"] == {"host": False, "api_key": False, "host_login": False}
    # Each mode reads what the boot's decision says, and nothing else.
    seen = []

    def offers(cfg, live_port, key):
        seen.append(key)
        return {"host": True, "api_key": False, "host_login": True}

    monkeypatch.setattr(pod_sign_in, "offers", offers)
    body = json.loads((await handler.api_pod_sign_in_get(_Request())).text)
    assert body["usable"] == {"host": True, "api_key": False, "host_login": True}
    assert seen == [""] and body["lend_usable"] is True


@pytest.mark.asyncio
async def test_a_supplied_reference_to_a_value_that_is_no_key_keeps_the_saved_key(
    home, monkeypatch
):
    await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    # The vault entry the reference names holds a one-character placeholder.
    monkeypatch.setattr(
        "kiro_crew.config.loader_credentials.resolve_env_credential",
        lambda name, value, home=None: "x",
    )
    resp = await handler.api_pod_sign_in_save(
        _Request({"mode": "api_key", "key": "secret://short"})
    )
    assert resp.status == 409 and json.loads(resp.text)["code"] == "no_key"
    assert f"{CRED_POD_KIRO_API_KEY}={_KEY}\n" in _env(home.path)


@pytest.mark.asyncio
async def test_a_supplied_reference_that_resolves_to_nothing_keeps_the_saved_key(home):
    await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    resp = await handler.api_pod_sign_in_save(
        _Request({"mode": "api_key", "key": "secret://no-such-entry"})
    )
    assert resp.status == 409 and json.loads(resp.text)["code"] == "no_key"
    assert f"{CRED_POD_KIRO_API_KEY}={_KEY}\n" in _env(home.path)


@pytest.mark.asyncio
async def test_a_pinned_mode_does_not_stop_withdrawing_the_consent(home, monkeypatch):
    (home.path / "config.json").write_text(
        json.dumps({"pods": {"sign_in": "api_key"}}), encoding="utf-8"
    )
    (home.path / "config.local.json").write_text(
        json.dumps({"pods": {"sign_in": "host"}}), encoding="utf-8"
    )
    resp = await handler.api_pod_sign_in_save(
        _Request({"mode": "host", "host_login_allowed": False})
    )
    assert resp.status == 200, resp.text
    # The value under the override stays as the owner wrote it.
    assert _mode(home.path) == "api_key"
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    assert resp.status == 409 and json.loads(resp.text)["code"] == "local_override"


@pytest.mark.asyncio
async def test_choosing_host_login_with_the_consent_pinned_on_writes_only_the_mode(
    home, monkeypatch
):
    from kiro_crew import pod_host_sign_in as phs

    monkeypatch.setattr(phs, "host_can_lend", lambda: True)
    (home.path / "config.local.json").write_text(
        json.dumps({"pods": {"host_login_allowed": True}}), encoding="utf-8"
    )
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "host_login"}))
    assert resp.status == 200, resp.text
    assert _mode(home.path) == "host_login"
    doc = json.loads((home.path / "config.json").read_text(encoding="utf-8"))
    assert "host_login_allowed" not in doc["pods"]


@pytest.mark.asyncio
async def test_the_save_and_the_removal_hold_the_lock_a_terminal_save_takes(home, monkeypatch):
    from test_key_save_txn import held_elsewhere

    seen = []
    for name in ("_saved_pods", "_write_pods"):

        def spy(*args, _real=getattr(handler, name), _name=name, **kwargs):
            seen.append((_name, held_elsewhere(home.path)))
            return _real(*args, **kwargs)

        monkeypatch.setattr(handler, name, spy)
    resp = await handler.api_pod_sign_in_save(_Request({"mode": "api_key", "key": _KEY}))
    assert resp.status == 200, resp.text
    resp = await handler.api_pod_sign_in_remove(_Request())
    assert resp.status == 200, resp.text
    # Each decision's read and its write; an earlier read that decides nothing may come first.
    assert seen[-4:] == [("_saved_pods", True), ("_write_pods", True)] * 2
    assert not held_elsewhere(home.path)
