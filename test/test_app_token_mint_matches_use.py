"""An app token is minted only when every request with it would be honoured.

Each request with an app token checks that the App is installed and on
(``token_auth_tokens._app_token_live`` over ``apps.manager.app_token_cutoff``). The
mints -- the App Kit exchange (``validate_app_secret``), the in-process mint
(``issue_in_process_app_token``) and the exchange's re-check after its body read
(``app_crew_api_token.still_this_install``) -- apply the same rule, so an App whose
folder is gone, or whose install record cannot be read, gets no token. A refused mint
reads only: it writes, revokes and removes nothing.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from app_manager_helpers import app_home_fixture  # noqa: F401 - fixture
from app_manager_helpers import _make_app_source

from kiro_crew import member_records
from kiro_crew.apps import host_exec_grants, manager_records, protected_app_state
from kiro_crew.apps.manager import INSTALLED_META_FILENAME, disable_app, enable_app, install_app
from kiro_crew.dashboard import app_crew_api_token, app_token_denials, token_auth
from kiro_crew.dashboard.handlers import core
from kiro_crew.dashboard.token_auth import (
    issue_in_process_app_token,
    read_app_secret,
    validate_app_secret,
    validate_token_with_app,
)

APP = "test-app"


@pytest.fixture(autouse=True)
def _outside_a_sandbox(_floor_monkeypatch):
    # The gateway runs unsandboxed; a test host may itself be a sandbox.
    _floor_monkeypatch.delenv(member_records._IN_SANDBOX_MARKER, raising=False)


@pytest.fixture()
def installed(tmp_path, app_home):
    assert install_app(_make_app_source(tmp_path, permissions={"api": ["/api/sessions"]})).ok
    assert enable_app(APP).ok
    return app_home / "apps" / APP


def _on_disk(root):
    """What a refused mint must leave as it was."""
    record = root / INSTALLED_META_FILENAME
    return (
        host_exec_grants.host_exec_granted(APP),
        protected_app_state.read_secret(APP),
        record.read_bytes() if record.exists() else None,
    )


def _mints(secret: str) -> tuple[bool, bool]:
    return validate_app_secret(APP, secret), bool(issue_in_process_app_token(APP))


def test_an_installed_app_that_is_on_mints_a_token_every_request_honours(installed):
    secret = read_app_secret(APP)
    assert _mints(secret) == (True, True)
    valid, _uid, _reason, app = validate_token_with_app(issue_in_process_app_token(APP))
    assert (valid, app) == (True, APP)


def test_a_removed_folder_mints_nothing_and_a_restored_one_mints_again(installed, tmp_path):
    secret = read_app_secret(APP)
    moved = tmp_path / "moved-aside"
    installed.rename(moved)
    assert _mints(secret) == (False, False)
    # The marker and the secret, kept outside the folder, are left as they were.
    assert host_exec_grants.host_exec_granted(APP) is True
    assert read_app_secret(APP) == secret
    moved.rename(installed)
    assert _mints(secret) == (True, True)


@pytest.mark.parametrize("fault", ["corrupt", "permission"])
def test_an_unreadable_record_refuses_the_mint_and_changes_nothing(installed, monkeypatch, fault):
    secret = read_app_secret(APP)
    record = installed / INSTALLED_META_FILENAME
    good = record.read_bytes()
    with monkeypatch.context() as patch:
        if fault == "corrupt":
            record.write_text("{not json", encoding="utf-8")
        else:

            def denied(_path):
                raise PermissionError("record unreadable")

            patch.setattr(manager_records, "_read_record_bytes", denied)
        before = _on_disk(installed)
        assert _mints(secret) == (False, False)
        assert _on_disk(installed) == before
    record.write_bytes(good)
    # Nothing was revoked, so the repaired record mints again.
    assert _mints(secret) == (True, True)


def test_a_record_that_says_off_refuses_even_with_the_marker(installed):
    secret = read_app_secret(APP)
    record = installed / INSTALLED_META_FILENAME
    data = json.loads(record.read_text(encoding="utf-8"))
    data["enabled"] = False
    record.write_text(json.dumps(data), encoding="utf-8")
    assert host_exec_grants.host_exec_granted(APP) is True
    assert _mints(secret) == (False, False)


def test_the_post_body_recheck_refuses_a_removed_folder(installed, tmp_path):
    from kiro_crew.apps.crew_api_grant import install_digest

    presented = install_digest(read_app_secret(APP))
    assert app_crew_api_token.still_this_install(APP, presented) is True
    installed.rename(tmp_path / "moved-aside")
    assert app_crew_api_token.still_this_install(APP, presented) is False


async def _exchange(secret: str) -> tuple[int, dict]:
    app = web.Application()
    app.router.add_post("/api/apps/{name}/token", core.api_app_token)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(f"/api/apps/{APP}/token", headers={"X-App-Secret": secret})
        return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_the_exchange_refuses_a_removed_app_with_the_body_a_turned_off_app_gets(
    installed, tmp_path, monkeypatch
):
    monkeypatch.setattr(token_auth, "_sel_fn", lambda: MagicMock())
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    secret = read_app_secret(APP)
    status, body = await _exchange(secret)
    assert status == 200 and set(body) == {"token", "expires_in"}

    moved = tmp_path / "moved-aside"
    installed.rename(moved)
    removed = await _exchange(secret)
    removed_again = await _exchange(secret)
    moved.rename(installed)

    assert disable_app(APP).ok
    # A refusal repeated within a window is a 429 (app_token_denials), so each case
    # starts with no refusal of the name behind it.
    app_token_denials._reset()
    turned_off = await _exchange(secret)
    turned_off_again = await _exchange(secret)
    # A client cannot tell a removed App from a turned-off one by the answer, on the
    # first refusal or on a repeat.
    assert removed[0] == turned_off[0] == 403
    assert removed[1] == turned_off[1]
    assert removed_again[0] == turned_off_again[0] == 429
    assert removed_again[1] == turned_off_again[1]
