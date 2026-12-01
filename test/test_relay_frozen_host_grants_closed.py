"""The relay refusal reads a deleted copy's frozen host grants on use, fail-closed.

app-kit-platform.md § 34 and dashboard-token-auth.md "Remote limits". A pin row's frozen
``relay_credential_paths`` join the relay's local credential refusal. The frozen read
caches only a read that succeeded, and ``kiro_relay.limits`` asks the seam on each call,
so neither a read that failed nor the moment the relay's module was imported decides
the refusal. While the read fails, the relay refuses every path a frozen row could name
(the own namespace of an app this build ships no copy of), with the relay's own denial
row, and nothing else.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from builtin_adoption_helpers import NAME, pin_row
from pin_table_helpers import install_pins

from kiro_crew.apps import builtin_adoption_pins as pins_mod
from kiro_crew.apps import builtin_host_grants as seam
from kiro_crew.apps import builtins
from kiro_crew.apps.manifest_names import RESERVED_APP_PATH_SEGMENTS, app_name_error
from kiro_crew.dashboard.kiro_relay import limits
from kiro_crew.dashboard.kiro_relay.caller import CrewKind, HostBinding
from kiro_crew.dashboard.kiro_relay.ingress import (
    RELAY_INGRESS_APP_KEY,
    RelayIngress,
    relay_ingress_middleware,
)
from kiro_crew.shared_crew.teammate_access import is_owner_only_for_teammates

OWNER = "kiro-user.owner-0001"
#: The one credential mint the fixture app's deleted copy froze.
MINT = f"/apps/{NAME}/api/pod/token"
#: A path in the same namespace that the row does not name.
OTHER = f"/apps/{NAME}/api/pod/list"
_UNREADABLE = "frozen host grants unreadable"


@pytest.fixture(autouse=True)
def _fresh_reads():
    """Each test reads its own table. The shared floor (``conftest_floor_restores``'
    ``_clear_adoption_pin_caches``) re-fills the frozen read from the shipped table
    after the test, and ``conftest_resets_host_grants`` gives each test the failed
    read's warning afresh."""
    seam._read_frozen_host_grants.cache_clear()


def _pin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Pin the fixture app, which ships no wheel copy, with one frozen relay mint."""
    copy = {
        "permissions": {},
        "grants": {},
        pins_mod.HOST_GRANTS_KEY: {"app": NAME, "relay_credential_paths": [MINT]},
    }
    row = pin_row("a" * 40, "b" * 64, "c" * 64, deletedCopy=copy)
    install_pins(monkeypatch, tmp_path / "adoption-pins.json", [row])
    seam._read_frozen_host_grants.cache_clear()


def _circular() -> dict:
    """The pin loader as a read during a circular import meets it."""
    raise ImportError(
        f"cannot import name 'load_adoption_pins' from partially initialized module"
        f" {pins_mod.__name__!r} (most likely due to a circular import)"
    )


def _a_shipped_copy() -> str:
    """A built-in whose wheel copy this build ships, read from the tree."""
    root = Path(builtins.__file__).parent
    for package in builtins.BUILTIN_NAMES:
        if (root / package / "app.json").is_file():
            return package.replace("_", "-")
    pytest.skip("this build ships no built-in copy")


def _shipped_mints() -> frozenset[str]:
    return frozenset(p for g in seam.builtin_host_grants() for p in g.relay_credential_paths)


def _relay_app() -> web.Application:
    """The relay ingress in front of a handler that serves every path."""

    async def _served(_request: web.Request) -> web.Response:
        return web.json_response({"served": True})

    ingress = RelayIngress(enabled=True)
    ingress.bind_host(HostBinding(crew_kind=CrewKind.PERSONAL, owner_user_id=OWNER))
    app = web.Application(middlewares=[relay_ingress_middleware(strict_internal_paths=frozenset())])
    app[RELAY_INGRESS_APP_KEY] = ingress
    app.router.add_route("*", "/{tail:.*}", _served)
    return app


def _unreadable_warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == seam.logger.name
        and r.levelno == logging.WARNING
        and _UNREADABLE in r.getMessage()
    ]


@pytest.mark.asyncio
async def test_a_failing_first_read_still_refuses_the_frozen_mint_over_the_relay(
    monkeypatch, tmp_path: Path, caplog
) -> None:
    _pin(monkeypatch, tmp_path)
    rows: list[dict] = []
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: SimpleNamespace(log_api_access=lambda **r: rows.append(r))
    )
    caplog.set_level(logging.WARNING, logger=seam.logger.name)
    refused = [MINT, OTHER, f"/api/apps/{NAME}/pod/up", *sorted(_shipped_mints())]
    served = ["/api/sessions", f"/apps/{NAME}/", f"/apps/{_a_shipped_copy()}/ui/index.html"]
    with patch.object(pins_mod, "load_adoption_pins", _circular):
        async with TestClient(TestServer(_relay_app())) as client:
            ingress = client.server.app[RELAY_INGRESS_APP_KEY]
            for path in refused:
                resp = await client.post(path, headers=ingress.stamp_headers([], relay_user=OWNER))
                assert resp.status == 403, path
                assert (await resp.json())["code"] == limits.LOCAL_CREDENTIAL.code, path
            for path in served:
                resp = await client.get(path, headers=ingress.stamp_headers([], relay_user=OWNER))
                assert resp.status == 200, path
    # The ingress's own denial row for each refusal, as for any other remote limit.
    assert [row["resources"] for row in rows] == refused
    assert all(
        row["operation"] == "relay_ingress"
        and row["outcome"] == "denied"
        and row["source"] == "kiro_relay"
        and row["forwarded"] is True
        and row["error"] == limits.LOCAL_CREDENTIAL.code
        for row in rows
    )
    # Read again on every call, logged once.
    assert len(_unreadable_warnings(caplog)) == 1


def test_the_fallback_refuses_only_paths_a_frozen_row_could_name(monkeypatch, tmp_path: Path):
    """The own namespace of an app a pin row may name and that ships no wheel copy, below
    its root: never a core route, a shared ``/api/apps/<segment>`` route whose segment
    no pin row may carry, a namespace root or a shipped copy's namespace. A Shared Crew
    teammate is held to the same set."""
    _pin(monkeypatch, tmp_path)
    shipped = _a_shipped_copy()
    # No pin row may carry these, so no frozen row can name a path below them.
    assert all(app_name_error(segment) for segment in (*RESERVED_APP_PATH_SEGMENTS, "-"))
    shared = [f"/api/apps/{segment}/x" for segment in sorted(RESERVED_APP_PATH_SEGMENTS)]
    with patch.object(pins_mod, "load_adoption_pins", _circular):
        for path in (*shared, "/apps/-/market/registry/namespace/name"):
            assert limits.remote_route_limit(path) is None, path
        for path in (MINT, OTHER, f"/api/apps/{NAME}/pod/up", "/apps/never-pinned/api/x"):
            assert limits.remote_route_limit(path) == limits.LOCAL_CREDENTIAL, path
            assert is_owner_only_for_teammates(SimpleNamespace(path=path, method="GET")), path
        for path in (
            "/api/sessions",
            "/api/apps",
            f"/api/apps/{NAME}",
            f"/apps/{NAME}",
            f"/apps/{NAME}/",
            f"/apps/{shipped}/ui/index.html",
            f"/api/apps/{shipped}/status",
        ):
            assert limits.remote_route_limit(path) is None, path
        for path in _shipped_mints():
            assert limits.remote_route_limit(path) == limits.LOCAL_CREDENTIAL, path


def test_a_copy_that_cannot_be_told_is_refused_as_well(monkeypatch, tmp_path: Path):
    """While the read fails, a namespace whose copy cannot be told shipped could be a
    frozen row's; once a read succeeds, only the paths the rows name are refused."""
    _pin(monkeypatch, tmp_path)
    shipped = f"/apps/{_a_shipped_copy()}/ui/index.html"

    def untellable(name: str) -> bool:
        raise OSError("built-ins tree unreadable")

    with monkeypatch.context() as scoped:
        scoped.setattr(seam, "_ships_copy", untellable)
        with patch.object(pins_mod, "load_adoption_pins", _circular):
            assert limits.remote_route_limit(shipped) == limits.LOCAL_CREDENTIAL
    assert limits.remote_route_limit(shipped) is None


def test_a_failed_read_is_not_cached(monkeypatch, tmp_path: Path):
    """The read after a failed one is used: the row's exact mint, and no fallback."""
    _pin(monkeypatch, tmp_path)
    with patch.object(pins_mod, "load_adoption_pins", _circular):
        assert seam.frozen_host_grants() == ()
        assert limits.remote_route_limit(OTHER) == limits.LOCAL_CREDENTIAL
    assert [grants.app for grants in seam.frozen_host_grants()] == [NAME]
    assert limits.remote_route_limit(MINT) == limits.LOCAL_CREDENTIAL
    assert limits.remote_route_limit(OTHER) is None


def test_the_relay_refusal_does_not_depend_on_import_order(monkeypatch, tmp_path: Path):
    """``limits`` was imported with this module, before this test's table existed, and
    still refuses the row's mint: the refusal is read when a request asks."""
    _pin(monkeypatch, tmp_path)
    assert limits.remote_route_limit(MINT) == limits.LOCAL_CREDENTIAL
    assert limits.remote_route_limit(OTHER) is None
