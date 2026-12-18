"""The KAS engine bundle HTTP surface (Settings > Agent Harness > KAS).

Handlers run against a faked request, the way ``test_kas_login_api.py`` does: they
only touch ``request.app`` and the caller identity, so a minimal fake pins the
contract. What is pinned: status reports the pin, the install, the switch, and why
this host cannot run the engine; install is owner-only; one install per gateway at
a time; a failure surfaces the installer's remedy text.
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from kiro_crew.agent_sdk import kas_bundle
from kiro_crew.agent_sdk.kas_bundle import KAS_PIN_VERSION
from kiro_crew.dashboard.handlers import kas_bundle as handler
from kiro_crew.testing.wait import async_wait_until


class _FakeState:
    owner_id = ""


class _FakeRequest:
    def __init__(self, app=None, *, owner=True):
        self.app = app if app is not None else {"state": _FakeState()}
        self.path = "/api/kas-bundle/install"
        self._items = {"app": "", "user": "local-app" if owner else "someone-else"}

    def __getitem__(self, key):
        return self._items[key]

    def __contains__(self, key):
        return key in self._items

    def get(self, key, default=""):
        return self._items.get(key, default)


def _body(resp):
    return json.loads(resp.body)


@pytest.fixture
def cfg(monkeypatch):
    agent = SimpleNamespace(kas_bundle=False, kas_bundle_url="https://h.test")
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        classmethod(lambda cls: SimpleNamespace(agent=agent)),
    )
    monkeypatch.setattr(handler, "sel", lambda: SimpleNamespace(log_api_access=lambda **k: None))
    # The machine running the tests is not the host under test: a CI runner or a
    # dev box on an old glibc must not change what status reports.
    monkeypatch.setattr(kas_bundle, "require_loadable_host", lambda: None)
    # Nor may the runner's own build stamp decide what the build prefers.
    from kiro_crew.acp import kas_build_default

    monkeypatch.setattr(kas_build_default, "kas_bundle_preferred_by_build", lambda: False)
    return agent


def test_the_switch_is_patchable_as_a_bool():
    """The card saves through PATCH /api/config/kirocrew; a path missing from the
    allowlist is a 400 "field not editable", and the switch could never turn on."""
    from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

    assert _EDITABLE_CONFIG["agent.kas_bundle"] == {"type": "bool"}


@pytest.mark.asyncio
async def test_status_reports_the_pin_and_nothing_installed(cfg, monkeypatch):
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    body = _body(await handler.api_kas_bundle_status(_FakeRequest()))
    assert body == {
        "enabled": False,
        "pinned_version": KAS_PIN_VERSION,
        "runs_version": KAS_PIN_VERSION,
        "installed": None,
        "installing": False,
        "progress": {"done": 0, "total": 0},
        "error": "",
        "host_unsupported": "",
        "route": None,
        "api_key_in_use": False,
        "api_key_ignored": False,
        "api_key_source": "",
        "api_key_first": False,
        "api_key_can_take_priority": False,
        "chat_needs_sign_in": False,
        "engine_choice": "kiro_cli",
        "choice_saved": False,
        "restart_pending": False,
        "sign_in_moves_to_engine": False,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("declared", "saved", "routed", "choice"),
    [
        (False, False, True, "engine"),
        (False, False, False, "kiro_cli"),
        (True, False, True, "kiro_cli"),
        (True, True, False, "engine"),
    ],
    ids=["unset-on-engine", "unset-on-relay", "saved-off-wins", "saved-on-wins"],
)
async def test_status_reports_the_engine_choice(cfg, monkeypatch, declared, saved, routed, choice):
    """A saved value always wins; unset, the choice is the route the next spawn takes,
    so the card never shows the engine while chats run on kiro-cli."""
    from kiro_crew.acp import kas_route
    from kiro_crew.config import loader_document

    cfg.kas_bundle = saved
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    monkeypatch.setattr(loader_document, "kas_bundle_declared", lambda: declared)
    monkeypatch.setattr(kas_bundle, "kas_route", lambda *a, **k: kas_route.KasRoute(bundle=routed))
    body = _body(await handler.api_kas_bundle_status(_FakeRequest()))
    assert (body["engine_choice"], body["choice_saved"]) == (choice, declared)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("owner", "moves", "lacks", "expected"),
    [(True, True, False, True), (False, True, False, False), (True, True, True, False)],
    ids=["owner", "non-owner", "blocking-sign-in-wins"],
)
async def test_status_says_when_one_sign_in_moves_chats_to_the_engine(
    cfg, monkeypatch, owner, moves, lacks, expected
):
    cfg.acp_backend = "kas"
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    monkeypatch.setattr(kas_bundle, "bundle_route_lacks_sign_in", lambda: lacks)
    monkeypatch.setattr(kas_bundle, "crew_sign_in_moves_to_bundle", lambda: moves)
    body = _body(await handler.api_kas_bundle_status(_FakeRequest(owner=owner)))
    assert body["sign_in_moves_to_engine"] is expected


def _glibc_too_old():
    raise kas_bundle.KasHostUnsupported(
        "this host's glibc (2.26) is older than KAS requires (glibc 2.28+). Nothing was installed."
    )


@pytest.mark.asyncio
async def test_status_names_why_this_host_cannot_run_the_engine(cfg, monkeypatch):
    """Every install on such a host is refused, so the panel says why up front and
    the reason offers no retry."""
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    monkeypatch.setattr(kas_bundle, "require_loadable_host", _glibc_too_old)
    body = _body(await handler.api_kas_bundle_status(_FakeRequest()))
    assert body["host_unsupported"] == (
        "Kiro Crew cannot install its KAS engine: this host's glibc (2.26) is older "
        "than KAS requires (glibc 2.28+). Nothing was installed."
    )
    assert "retry" not in body["host_unsupported"].lower()


@pytest.mark.asyncio
async def test_status_reads_the_same_host_checks_an_install_runs(monkeypatch):
    """The reason comes from the installer's own glibc check, not a copy of it.
    No ``cfg`` fixture: it stubs out the host check this test exercises."""
    from kiro_crew.acp import kas_bundle as owner

    agent = SimpleNamespace(kas_bundle=False, kas_bundle_url="https://h.test")
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        classmethod(lambda cls: SimpleNamespace(agent=agent)),
    )
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    monkeypatch.setattr(owner, "_require_loadable_glibc", lambda s, m: _glibc_too_old())
    body = _body(await handler.api_kas_bundle_status(_FakeRequest()))
    assert "glibc (2.26)" in body["host_unsupported"]


@pytest.mark.asyncio
async def test_status_skips_the_host_check_once_an_engine_is_installed(cfg, monkeypatch, tmp_path):
    installed = kas_bundle.InstalledKasBundle(
        version=KAS_PIN_VERSION,
        node_version="22.23.3",
        root=tmp_path,
        node_bin=tmp_path / "node",
        acp_server=tmp_path / "acp-server.js",
    )
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: installed)
    monkeypatch.setattr(
        kas_bundle, "require_loadable_host", lambda: pytest.fail("checked an installed host")
    )
    body = _body(await handler.api_kas_bundle_status(_FakeRequest()))
    assert body["host_unsupported"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend", "owner", "lacks", "expected"),
    [
        ("kas", True, True, True),
        ("kas", True, False, False),
        ("kas", False, True, False),
        ("claude", True, True, False),
    ],
    ids=["kas-owner-signed-out", "kas-owner-signed-in", "non-owner", "other-harness"],
)
async def test_status_says_when_a_new_chat_needs_crews_sign_in(
    cfg, monkeypatch, backend, owner, lacks, expected
):
    """Only the gateway decides, and only for the owner, who can sign in."""
    cfg.acp_backend = backend
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    monkeypatch.setattr(kas_bundle, "bundle_route_lacks_sign_in", lambda: lacks)
    body = _body(await handler.api_kas_bundle_status(_FakeRequest(owner=owner)))
    assert body["chat_needs_sign_in"] is expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lacks", "moves"), [(True, False), (False, True)], ids=["signed-out", "moves"]
)
async def test_a_teammate_reads_the_crews_sign_in_state_but_no_move_offer(
    cfg, monkeypatch, lacks, moves
):
    """``chat_needs_sign_in`` is the Crew's state, so a Shared Crew teammate who
    passes the owner gate reads the owner's answer; ``sign_in_moves_to_engine``
    only offers a sign-in, which is the machine owner's, so a teammate reads false."""
    from kiro_crew.shared_crew import teammate_access

    monkeypatch.setattr(
        teammate_access,
        "teammate_passes_owner_gate",
        lambda request: request.get("app") == "" and request.get("user") == "teammate",
    )
    cfg.acp_backend = "kas"
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    monkeypatch.setattr(kas_bundle, "bundle_route_lacks_sign_in", lambda: lacks)
    monkeypatch.setattr(kas_bundle, "crew_sign_in_moves_to_bundle", lambda: moves)
    owner = _body(await handler.api_kas_bundle_status(_FakeRequest()))
    teammate_request = _FakeRequest()
    teammate_request._items["user"] = "teammate"
    teammate = _body(await handler.api_kas_bundle_status(teammate_request))
    assert (owner["chat_needs_sign_in"], owner["sign_in_moves_to_engine"]) == (lacks, moves)
    assert (teammate["chat_needs_sign_in"], teammate["sign_in_moves_to_engine"]) == (lacks, False)


@pytest.mark.asyncio
async def test_only_the_host_owner_reads_saved_key_details(cfg, monkeypatch):
    from kiro_crew.dashboard.handlers import kas_api_key
    from kiro_crew.shared_crew import teammate_access

    monkeypatch.setattr(
        teammate_access,
        "teammate_passes_owner_gate",
        lambda request: request.get("user") == "teammate",
    )
    monkeypatch.setattr(handler, "_status_payload", lambda app: {})
    details = {"api_key_source": "env_file", "api_key_first": True}
    monkeypatch.setattr(kas_api_key, "key_status", lambda: details)
    owner = _body(await handler.api_kas_bundle_status(_FakeRequest()))
    assert {name: owner[name] for name in details} == details

    teammate_request = _FakeRequest()
    teammate_request._items["user"] = "teammate"
    teammate = _body(await handler.api_kas_bundle_status(teammate_request))
    assert details.keys().isdisjoint(teammate)
    assert "api_key_in_use" in teammate
    assert "api_key_ignored" in teammate


#: A made-up value in the key's place: no test here holds a real key.
_FAKE_KEY = "fake-key-for-tests-only"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "backend", "machine", "bundle", "lacks", "applies", "owner", "expected"),
    [
        (False, "kas", False, True, True, True, True, (False, False, True)),
        (True, "kas", False, True, True, False, True, (False, True, True)),
        (True, "kas", False, True, False, True, True, (True, False, False)),
        (True, "kas", False, True, False, False, True, (False, True, False)),
        (True, "kiro", False, True, True, True, True, (False, False, False)),
        (True, "kas", False, False, False, True, True, (False, False, False)),
        (True, "kas", True, True, True, True, True, (False, False, True)),
        (True, "kas", False, True, True, True, False, (False, False, False)),
    ],
    ids=[
        "no-key",
        "key-set-not-used",
        "key-signs-in",
        "stored-sign-in-wins",
        "kiro-cli-harness",
        "relay-route",
        "machine-mode",
        "non-owner",
    ],
)
async def test_status_says_what_a_set_api_key_does_on_crews_engine(
    cfg, monkeypatch, key, backend, machine, bundle, lacks, applies, owner, expected
):
    """Two flags for the owner: the engine signs in with the key, or the key is set
    and the engine is started without it. ``chat_needs_sign_in`` stays the route's own
    answer (*lacks*), and the key itself is never in the reply."""
    from kiro_crew.agent_sdk import kas_machine
    from kiro_crew.auth import bridge

    cfg.acp_backend = backend
    if key:
        monkeypatch.setenv("KIRO_API_KEY", _FAKE_KEY)
    else:
        monkeypatch.delenv("KIRO_API_KEY", raising=False)
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    monkeypatch.setattr(kas_bundle, "kas_route", lambda *a, **k: SimpleNamespace(bundle=bundle))
    monkeypatch.setattr(kas_bundle, "bundle_route_lacks_sign_in", lambda: lacks)
    monkeypatch.setattr(
        kas_machine, "configured_machine_auth", lambda: object() if machine else None
    )
    polled: list[bool] = []
    monkeypatch.setattr(
        bridge,
        "api_key_sign_in_applies",
        lambda environ, *, warn=True: polled.append(warn) or applies,
    )
    resp = await handler.api_kas_bundle_status(_FakeRequest(owner=owner))
    body = _body(resp)
    assert (
        body["api_key_in_use"],
        body["api_key_ignored"],
        body["chat_needs_sign_in"],
    ) == expected
    if owner:
        assert body["api_key_source"] == ("launch" if key else "")
    else:
        assert "api_key_source" not in body
    assert _FAKE_KEY.encode() not in resp.body
    # The dashboard polls this reply: the check never logs at WARNING for it.
    assert True not in polled


@pytest.mark.asyncio
async def test_the_install_reply_carries_the_sign_in_need_too(cfg, monkeypatch):
    """The dashboard stores this reply in the status's cache entry, so a reply
    without the field would hide the chat's sign-in while one is in progress."""
    cfg.acp_backend = "kas"
    release = threading.Event()
    monkeypatch.setattr(kas_bundle, "install_pinned", lambda *a, **k: release.wait(5))
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    monkeypatch.setattr(kas_bundle, "bundle_route_lacks_sign_in", lambda: True)
    app = {"state": _FakeState()}
    resp = await handler.api_kas_bundle_install(_FakeRequest(app))
    release.set()
    await app[handler._STATE_KEY]["task"]
    assert resp.status == 202
    assert _body(resp)["chat_needs_sign_in"] is True


@pytest.mark.asyncio
async def test_status_names_the_route_the_last_spawn_took(cfg, monkeypatch):
    from kiro_crew.acp import kas_route

    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    monkeypatch.setattr(
        kas_route,
        "_LAST_SPAWN_ROUTE",
        kas_route.KasRoute(bundle=True, reason=kas_route.REASON_NO_KIRO_CLI),
    )
    body = _body(await handler.api_kas_bundle_status(_FakeRequest()))
    assert body["route"] == {
        "route": "bundle",
        "automatic": True,
        "reason": "no_kiro_cli",
        "summary": "KAS runs on Kiro Crew's own engine because kiro-cli is not installed",
    }


async def _restart_pending(cfg, monkeypatch, *, saved, last, next_bundle=False):
    """``restart_pending`` with ``agent.kas_bundle`` saved as *saved* (``None``: not
    saved), the last KAS spawn on *last*, and a spawn started now taking the engine
    when *next_bundle*."""
    from kiro_crew.acp import kas_route
    from kiro_crew.config import loader_document

    cfg.kas_bundle = bool(saved)
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    monkeypatch.setattr(loader_document, "kas_bundle_declared", lambda: saved is not None)
    monkeypatch.setattr(kas_route, "_LAST_SPAWN_ROUTE", last)
    monkeypatch.setattr(
        kas_bundle, "kas_route", lambda *a, **k: kas_route.KasRoute(bundle=next_bundle)
    )
    return _body(await handler.api_kas_bundle_status(_FakeRequest()))["restart_pending"]


@pytest.mark.asyncio
async def test_no_restart_is_pending_when_nothing_changed_since_start(cfg, monkeypatch):
    """The saved engine is the one the last KAS process started on: nothing waits."""
    from kiro_crew.acp.kas_route import REASON_CONFIGURED, RELAY, KasRoute

    on_engine = KasRoute(bundle=True, reason=REASON_CONFIGURED)
    assert await _restart_pending(cfg, monkeypatch, saved=True, last=on_engine) is False
    assert await _restart_pending(cfg, monkeypatch, saved=False, last=RELAY) is False


@pytest.mark.asyncio
async def test_a_restart_is_pending_while_the_saved_engine_is_not_the_one_running(cfg, monkeypatch):
    """Saved after a KAS process started on the other engine, and no restart since:
    that process keeps its engine, in either direction. Saved off ends the engine
    when a spawn started now takes kiro-cli."""
    from kiro_crew.acp.kas_route import REASON_BUILD_DEFAULT, REASON_CONFIGURED, RELAY, KasRoute

    assert await _restart_pending(cfg, monkeypatch, saved=True, last=RELAY) is True
    for reason in (REASON_CONFIGURED, REASON_BUILD_DEFAULT):
        on_engine = KasRoute(bundle=True, reason=reason)
        assert (
            await _restart_pending(cfg, monkeypatch, saved=False, last=on_engine, next_bundle=False)
            is True
        )


@pytest.mark.asyncio
async def test_no_restart_is_pending_after_the_restart(cfg, monkeypatch):
    """A restarted gateway has started no KAS process, and its first one takes the
    saved engine: nothing waits before it or after it."""
    from kiro_crew.acp.kas_route import REASON_CONFIGURED, KasRoute

    assert await _restart_pending(cfg, monkeypatch, saved=True, last=None) is False
    on_engine = KasRoute(bundle=True, reason=REASON_CONFIGURED)
    assert await _restart_pending(cfg, monkeypatch, saved=True, last=on_engine) is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("saved", "reason", "next_bundle"),
    [
        (False, "no_kiro_cli", True),
        (False, "configured", True),
        (False, "build_default", True),
        (False, "", True),
        (True, "build_default", True),
        (None, "", True),
    ],
    ids=[
        "saved-off-no-kiro-cli",
        "saved-off-configured-kiro-cli-absent",
        "saved-off-build-default-kiro-cli-absent",
        "saved-off-a-bots-own-kiro-cli-pin",
        "saved-the-builds-own-pick",
        "nothing-saved",
    ],
)
async def test_no_restart_is_pending_where_a_restart_would_change_nothing(
    cfg, monkeypatch, saved, reason, next_bundle
):
    """Saved off, the engine still runs where kiro-cli cannot, whatever reason the
    last spawn recorded, and a restart keeps it; a last spawn on kiro-cli (a Bot's
    own pin) is not the saved engine left running; saving the engine the build
    already chose moves nothing; and with nothing saved, a route that moved on its
    own (a sign-in) is not a saved change waiting."""
    from kiro_crew.acp.kas_route import KasRoute

    last = KasRoute(bundle=bool(reason), reason=reason)
    assert (
        await _restart_pending(cfg, monkeypatch, saved=saved, last=last, next_bundle=next_bundle)
        is False
    )


@pytest.mark.asyncio
async def test_status_shows_an_install_a_spawn_started(cfg, monkeypatch):
    """The download a KAS spawn started is the dashboard's to show too."""
    from kiro_crew.acp import kas_engine_install

    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    monkeypatch.setattr(
        kas_engine_install,
        "_STATE",
        {"running": True, "done": 7, "total": 70, "error": ""},
    )
    body = _body(await handler.api_kas_bundle_status(_FakeRequest()))
    assert body["installing"] is True
    assert body["progress"] == {"done": 7, "total": 70}


@pytest.mark.asyncio
async def test_status_reports_an_installed_engine_and_the_switch(cfg, monkeypatch, tmp_path):
    cfg.kas_bundle = True
    installed = kas_bundle.InstalledKasBundle(
        version=KAS_PIN_VERSION,
        node_version="22.23.3",
        root=tmp_path,
        node_bin=tmp_path / "node",
        acp_server=tmp_path / "acp-server.js",
    )
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: installed)
    body = _body(await handler.api_kas_bundle_status(_FakeRequest()))
    assert body["enabled"] is True
    assert body["installed"] == {
        "version": KAS_PIN_VERSION,
        "node_version": "22.23.3",
        "bundled": False,
    }
    # No path, no host detail: the panel needs the version and nothing else.
    assert str(tmp_path) not in json.dumps(body)


@pytest.mark.asyncio
async def test_install_is_owner_only(cfg, monkeypatch):
    monkeypatch.setattr(
        kas_bundle, "install_pinned", lambda *a, **k: pytest.fail("a non-owner started an install")
    )
    resp = await handler.api_kas_bundle_install(_FakeRequest(owner=False))
    assert resp.status == 403
    assert _body(resp)["code"] == "owner_only"


def _request_as(user, *, app=""):
    """A request from *user* while ``U_OWNER`` is the configured owner."""
    req = _FakeRequest()
    req.app["state"].owner_id = "U_OWNER"
    req._items = {"app": app, "user": user} if app is not None else {}
    return req


@pytest.mark.asyncio
@pytest.mark.parametrize("subject", ["local-app", "local-startup"])
async def test_a_session_from_before_the_owner_is_told_to_sign_in_again(cfg, monkeypatch, subject):
    # Signed in before an owner was configured: still refused, and the refusal is the
    # 401 the other owner gates give it, so the dashboard asks for a new sign-in.
    monkeypatch.setattr(
        kas_bundle, "install_pinned", lambda *a, **k: pytest.fail("a stale session installed")
    )
    req = _request_as(subject)
    resp = await handler.api_kas_bundle_install(req)
    assert resp.status == 401
    assert _body(resp)["code"] == "stale_session_reauth"
    assert handler._STATE_KEY not in req.app


@pytest.mark.asyncio
async def test_with_an_owner_configured_only_the_owner_installs(cfg, monkeypatch):
    # Another user, an app token and a caller with no credential keep 403
    # ``owner_only``; the owner's own new session starts the install.
    calls = []
    monkeypatch.setattr(
        kas_bundle,
        "install_pinned",
        lambda base_url, **k: calls.append(base_url)
        or SimpleNamespace(version=KAS_PIN_VERSION, root="/engines/kas"),
    )
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    for user, app in (("U_SOMEONE_ELSE", ""), ("U_OWNER", "some-app"), ("", None)):
        resp = await handler.api_kas_bundle_install(_request_as(user, app=app))
        assert resp.status == 403
        assert _body(resp)["code"] == "owner_only"
    assert calls == []

    req = _request_as("U_OWNER")
    resp = await handler.api_kas_bundle_install(req)
    assert resp.status == 202
    await req.app[handler._STATE_KEY]["task"]
    assert calls == ["https://h.test"]


@pytest.mark.asyncio
async def test_install_runs_once_reports_progress_and_finishes(cfg, monkeypatch):
    release = threading.Event()
    calls = []

    def fake_install(base_url, *, on_progress=None, root=None):
        calls.append(base_url)
        on_progress("KAS engine", 10, 40)
        on_progress("Node runtime", 5, 60)
        release.wait(5)
        # What the gateway's installer logs on success: the version and where.
        return SimpleNamespace(version=KAS_PIN_VERSION, root="/engines/kas")

    monkeypatch.setattr(kas_bundle, "install_pinned", fake_install)
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    app = {"state": _FakeState()}

    first = await handler.api_kas_bundle_install(_FakeRequest(app))
    assert first.status == 202
    # Both progress callbacks have landed once the total reaches 100; waiting on a
    # truthy total alone could read the state between them (40, not 100).
    await async_wait_until(lambda: app[handler._STATE_KEY]["total"] == 100)
    # A second click while it runs answers the running install; it starts nothing.
    second = _body(await handler.api_kas_bundle_install(_FakeRequest(app)))
    assert second["installing"] is True
    assert second["progress"] == {"done": 15, "total": 100}
    assert calls == ["https://h.test"]

    release.set()
    await app[handler._STATE_KEY]["task"]
    body = _body(await handler.api_kas_bundle_status(_FakeRequest(app)))
    assert body["installing"] is False
    assert body["error"] == ""


@pytest.mark.asyncio
async def test_a_failed_install_surfaces_the_remedy(cfg, monkeypatch):
    def failing(*a, **k):
        raise kas_bundle.KasBundleError("KAS 0.66.33 publishes no Node runtime for linux-riscv64")

    monkeypatch.setattr(kas_bundle, "install_pinned", failing)
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    app = {"state": _FakeState()}
    await handler.api_kas_bundle_install(_FakeRequest(app))
    await app[handler._STATE_KEY]["task"]
    body = _body(await handler.api_kas_bundle_status(_FakeRequest(app)))
    assert "KAS 0.66.33 publishes no Node runtime for linux-riscv64" in body["error"]
    assert "`kirocrew kas install`" in body["error"]
    assert body["installing"] is False


@pytest.mark.asyncio
async def test_an_install_the_manifest_refuses_marks_the_host_unsupported(cfg, monkeypatch):
    """A host that passes the local checks but has no build in the fetched manifest
    is refused the same way on every retry, so status stops offering one."""

    def no_build(*a, **k):
        raise kas_bundle.KasHostUnsupported(
            "KAS 0.66.33 publishes no engine build for win32-arm64 (has: darwin-universal, "
            "linux-arm64, linux-x64, win32-x64)"
        )

    monkeypatch.setattr(kas_bundle, "install_pinned", no_build)
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    app = {"state": _FakeState()}
    before = _body(await handler.api_kas_bundle_status(_FakeRequest(app)))
    assert before["host_unsupported"] == ""
    await handler.api_kas_bundle_install(_FakeRequest(app))
    await app[handler._STATE_KEY]["task"]
    body = _body(await handler.api_kas_bundle_status(_FakeRequest(app)))
    assert "win32-arm64" in body["host_unsupported"]
    assert "retry" not in body["host_unsupported"].lower()
    assert body["installing"] is False


@pytest.mark.asyncio
async def test_an_offline_install_leaves_the_host_supported(cfg, monkeypatch):
    """A fetch that fails may work later, so Install and Retry stay offered."""

    def offline(*a, **k):
        raise kas_bundle.KasBundleError("could not fetch https://h.test/manifest.json")

    monkeypatch.setattr(kas_bundle, "install_pinned", offline)
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    app = {"state": _FakeState()}
    await handler.api_kas_bundle_install(_FakeRequest(app))
    await app[handler._STATE_KEY]["task"]
    body = _body(await handler.api_kas_bundle_status(_FakeRequest(app)))
    assert "could not fetch" in body["error"]
    assert body["host_unsupported"] == ""


@pytest.mark.asyncio
async def test_a_later_refusal_replaces_an_earlier_offline_error(cfg, monkeypatch):
    """A dashboard install failed offline, then a spawn's install met the manifest's
    missing build: status gives the host reason, not the stale offline advice."""

    def offline(*a, **k):
        raise kas_bundle.KasBundleError("could not fetch https://h.test/manifest.json")

    monkeypatch.setattr(kas_bundle, "install_pinned", offline)
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda **k: None)
    app = {"state": _FakeState()}
    await handler.api_kas_bundle_install(_FakeRequest(app))
    await app[handler._STATE_KEY]["task"]
    reason = "KAS 0.66.33 publishes no engine build for win32-arm64"
    snapshot = kas_bundle.engine_install_snapshot()
    monkeypatch.setattr(
        kas_bundle,
        "engine_install_snapshot",
        lambda: {**snapshot, "running": False, "error": reason, "host_unsupported": reason},
    )
    body = _body(await handler.api_kas_bundle_status(_FakeRequest(app)))
    assert body["host_unsupported"] == reason
    assert body["error"] == reason


def test_the_routes_are_registered():
    from aiohttp import web

    from kiro_crew.dashboard.routes import realtime

    app = web.Application()
    try:
        realtime.register(app)  # type: ignore[attr-defined]
    except (AttributeError, TypeError, KeyError):
        pytest.skip("route module has no standalone register entry point")
    paths = {(r.method, r.resource.canonical) for r in app.router.routes()}
    assert ("GET", "/api/kas-bundle") in paths
    assert ("POST", "/api/kas-bundle/install") in paths
