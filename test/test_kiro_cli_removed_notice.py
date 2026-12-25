"""The one-time notice that Kiro Crew runs without Kiro CLI.

The owner's ``GET /api/kas-bundle`` carries ``kiro_cli_removed_notice`` while this
install used Kiro CLI before the upgrade (a saved ``kiro`` harness, a Bot pinned to
it, or kiro-cli's relay as the only engine that ran here) and the owner has not
closed it. Closing writes one marker in the data home. A teammate never sees it and
cannot close it. Every file is read through the per-test data home and HOME.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from shared_crew_host_isolation import host_isolation  # noqa: F401

from kiro_crew import kiro_cli_removed_notice as notice
from kiro_crew.dashboard.handlers import kas_bundle as handler


class _FakeRequest:
    def __init__(self, *, owner=True):
        self.app = {"state": SimpleNamespace(owner_id="")}
        self.path = "/api/kas-bundle/kiro-cli-notice/dismiss"
        self._items = {"app": "", "user": "local-app" if owner else "someone-else"}

    def __getitem__(self, key):
        return self._items[key]

    def __contains__(self, key):
        return key in self._items

    def get(self, key, default=""):
        return self._items.get(key, default)


def _save(document: dict) -> None:
    from kiro_crew.config.loader import KiroCrewConfig, config_path

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    KiroCrewConfig.load()


@pytest.fixture
def no_kiro_cli_store(monkeypatch, tmp_path):
    """kiro-cli's identity store resolves to a path that does not exist."""
    store = tmp_path / "kiro-cli" / "data.sqlite3"
    monkeypatch.setattr(
        "kiro_crew.kiro_prerequisite.kiro_identity_store_path",
        lambda *_a, **_k: store,
    )
    return store


@pytest.mark.parametrize(
    "document",
    [
        {"agent": {"acp_backend": "kiro"}},
        {"agent": {"member_acp_backend": "kiro"}},
        {"agent": {"acp_backend": "kas"}, "agents": {"helper": {"acp_backend": "kiro"}}},
    ],
    ids=["saved-main-kiro", "saved-bot-harness-kiro", "bot-pinned-kiro"],
)
def test_a_saved_kiro_cli_choice_shows_the_notice(no_kiro_cli_store, document) -> None:
    _save(document)
    assert notice.should_show() is True


def test_a_fresh_install_shows_nothing(no_kiro_cli_store) -> None:
    assert notice.should_show() is False


@pytest.mark.parametrize("marker_age", [None, -3600, 3600], ids=["no-marker", "older", "newer"])
def test_kiro_cli_on_the_host_alone_shows_nothing(no_kiro_cli_store, marker_age) -> None:
    """Only a saved Kiro CLI choice counts. kiro-cli's own store, the setup marker at any
    age (a reinstall resets file times) and no engine-ran marker prove nothing."""
    import os

    from kiro_crew.config.paths import data_home
    from kiro_crew.kiro_prerequisite import _SETUP_COMPLETE_FILENAME

    no_kiro_cli_store.parent.mkdir(parents=True)
    no_kiro_cli_store.write_bytes(b"")
    if marker_age is not None:
        marker = data_home() / _SETUP_COMPLETE_FILENAME
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("", encoding="utf-8")
        stamp = os.stat(notice.__file__).st_mtime + marker_age
        os.utime(marker, (stamp, stamp))
    assert notice.should_show() is False


def test_a_closed_notice_stays_closed_and_reads_no_file(no_kiro_cli_store) -> None:
    _save({"agent": {"acp_backend": "kiro"}})
    from kiro_crew.config.loader import config_path

    before = config_path().read_bytes()
    assert notice.dismiss() is True
    assert notice.dismiss() is True
    assert notice.should_show() is False
    # Read-only: the saved Kiro CLI choice is left exactly as written.
    assert config_path().read_bytes() == before


@pytest.mark.asyncio
async def test_only_the_owner_sees_and_closes_it(no_kiro_cli_store, monkeypatch) -> None:
    _save({"agent": {"acp_backend": "kiro"}})
    monkeypatch.setattr(handler, "_status_payload", lambda app: {})
    teammate = await handler.api_kas_bundle_status(_FakeRequest(owner=False))
    assert json.loads(teammate.body)["kiro_cli_removed_notice"] is False
    refused = await handler.api_kiro_cli_removed_notice_dismiss(_FakeRequest(owner=False))
    assert refused.status == 403
    assert notice.dismissed() is False

    owner = await handler.api_kas_bundle_status(_FakeRequest())
    assert json.loads(owner.body)["kiro_cli_removed_notice"] is True
    closed = await handler.api_kiro_cli_removed_notice_dismiss(_FakeRequest())
    assert closed.status == 200
    assert json.loads(closed.body) == {"kiro_cli_removed_notice": False}
    again = await handler.api_kas_bundle_status(_FakeRequest())
    assert json.loads(again.body)["kiro_cli_removed_notice"] is False


@pytest.mark.asyncio
async def test_a_pane_relayed_owner_request_neither_sees_nor_closes_it(
    no_kiro_cli_store, monkeypatch
) -> None:
    """The pane relay presents the owner's credential for a capability holder: with
    its marker set, the owner subject reads the notice false and cannot close it."""
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER

    _save({"agent": {"acp_backend": "kiro"}})
    monkeypatch.setattr(handler, "_status_payload", lambda app: {})
    relayed = _FakeRequest()
    relayed.headers = {PANE_RELAY_MARKER: "1"}
    status = await handler.api_kas_bundle_status(relayed)
    assert json.loads(status.body)["kiro_cli_removed_notice"] is False
    refused = await handler.api_kiro_cli_removed_notice_dismiss(relayed)
    assert refused.status == 403
    assert notice.dismissed() is False
    assert notice.should_show() is True


def test_the_pane_relay_does_not_forward_the_dismiss_route() -> None:
    from kiro_crew.dashboard.instance_pane_allow_data import PANE_ALLOW_ROUTES

    assert ("POST", "/api/kas-bundle/kiro-cli-notice/dismiss") not in PANE_ALLOW_ROUTES


def _admitted_teammate_request(monkeypatch, path: str):
    """A real request from a Shared Crew teammate the owner gate admits."""
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from teammate_caller import enable_teammates, publish_teammate

    from kiro_crew.dashboard.handlers.source_providers import (
        is_host_owner_dashboard_request,
        is_owner_dashboard_request,
    )
    from kiro_crew.shared_crew import owner

    enable_teammates(monkeypatch)
    owner.set_owner_subject("U0OWNER")
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id="U0OWNER")
    request = make_mocked_request("POST", path, app=app)
    publish_teammate(request)
    # Admitted by the owner gate, yet not the machine owner.
    assert is_owner_dashboard_request(request) is True
    assert is_host_owner_dashboard_request(request) is False
    return request


@pytest.mark.asyncio
@pytest.mark.usefixtures("host_isolation")
async def test_an_admitted_teammate_neither_sees_nor_closes_it(
    no_kiro_cli_store, monkeypatch
) -> None:
    """The notice is the machine owner's: a Shared Crew teammate the owner gate admits
    gets the field false, and the dismiss route refuses without writing the marker."""
    _save({"agent": {"acp_backend": "kiro"}})
    monkeypatch.setattr(handler, "_status_payload", lambda app: {})
    status = _admitted_teammate_request(monkeypatch, "/api/kas-bundle")
    teammate = await handler.api_kas_bundle_status(status)
    assert json.loads(teammate.body)["kiro_cli_removed_notice"] is False
    dismiss = _admitted_teammate_request(monkeypatch, "/api/kas-bundle/kiro-cli-notice/dismiss")
    refused = await handler.api_kiro_cli_removed_notice_dismiss(dismiss)
    assert refused.status == 403
    assert notice.dismissed() is False
    assert notice.should_show() is True


def test_the_dismiss_route_is_registered_with_an_access_label() -> None:
    from kiro_crew.dashboard.route_access import ROUTES

    entry = ROUTES[("POST", "/api/kas-bundle/kiro-cli-notice/dismiss")]
    assert entry.action == "kas_bundle.kiro_cli_notice.dismiss"
    assert Path(notice.__file__).name == "kiro_cli_removed_notice.py"
