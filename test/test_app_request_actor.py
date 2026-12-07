"""``ctx.request_actor`` (seam level 88).

What is pinned: the owner reads as the machine owner with their own principal id; a
teammate (SSM invite and Kiro relay) reads as their own principal with ``is_host_owner``
false and no login; an app token, an internal caller and an uncovered request read as the
fixed Unknown value, never the app's or Crew's identity; a forged header, body field or
query cannot change the answer; and a non-request argument raises ``TypeError`` and writes
one denial row.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp.test_utils import make_mocked_request
from teammate_caller import (
    RELAY_TEAMMATE,
    TEAMMATE_INVITE,
    enable_teammates,
    publish_relay_teammate,
    publish_teammate,
)

from kiro_crew import sel as sel_mod
from kiro_crew.apps.app_sdk_level import APP_SDK_LEVEL
from kiro_crew.apps.context import AppContext
from kiro_crew.shared_crew.contracts import ACTOR_REQUEST_KEY, ActorContext, Transport
from kiro_crew.shared_crew.identity import (
    KIRO_ISSUER,
    PROVIDER_KIRO,
    local_operator_principal,
    ssm_principal,
)

APP = "actor-probe"
OWNER = "owner-1"


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    written: list[dict[str, Any]] = []

    class _Sel:
        def log_api_access(self, **row: Any) -> None:
            written.append(row)

    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel())
    return written


@pytest.fixture
def ask(tmp_path: Path):
    return AppContext(name=APP, data_dir=tmp_path).request_actor


def _request(*, path: str = f"/api/apps/{APP}/whoami", headers: Any = None, **claims: Any):
    req = make_mocked_request("GET", path, headers=headers or {})
    req.app["state"] = SimpleNamespace(owner_id=OWNER)
    for key, value in claims.items():
        req[key] = value
    return req


def _owner_request(**extra: Any):
    extra.setdefault("app", "")
    req = _request(user=OWNER, is_dashboard_user=True, **extra)
    req[ACTOR_REQUEST_KEY] = ActorContext(
        principal=local_operator_principal(OWNER), request_id="req", transport=Transport.HTTP
    )
    return req


def test_the_owner_reads_as_the_machine_owner(rows, ask):
    actor = ask(_owner_request())
    assert actor["id"] == local_operator_principal(OWNER).id
    assert actor["kind"] == "human"
    assert actor["is_host_owner"] is True
    assert rows == []


def test_the_level_is_88(tmp_path: Path):
    ctx = AppContext(name=APP, data_dir=tmp_path)
    assert APP_SDK_LEVEL == 88
    assert ctx.sdk_level == 88


def test_an_ssm_teammate_reads_as_themselves_and_is_not_the_owner(rows, monkeypatch, ask):
    enable_teammates(monkeypatch)
    req = _request()
    publish_teammate(req)
    actor = ask(req)
    assert actor["id"] == ssm_principal(TEAMMATE_INVITE, "Sam").id
    assert actor["kind"] == "human"
    assert actor["is_host_owner"] is False
    # The public shape carries only the display name, never a login.
    assert set(actor["display"]) == {"name"}
    assert rows == []


def test_a_relay_teammate_reads_as_themselves_with_no_login(rows, ask):
    req = _request()
    publish_relay_teammate(req)
    actor = ask(req)
    from kiro_crew.shared_crew.contracts import principal_id_for

    assert actor["id"] == principal_id_for(PROVIDER_KIRO, KIRO_ISSUER, RELAY_TEAMMATE)
    assert actor["is_host_owner"] is False
    assert set(actor["display"]) == {"name"}
    assert rows == []


@pytest.mark.parametrize(
    "claims",
    [
        {"app": APP, "is_dashboard_user": False, "user": f"app:{APP}"},
        {"internal_auth": True, "is_dashboard_user": False, "user": OWNER},
        {},  # a request no middleware covered: no is_dashboard_user mark
    ],
    ids=["app-token", "internal-caller", "uncovered"],
)
def test_a_non_person_request_reads_as_unknown(rows, ask, claims):
    req = _request(**claims)
    actor = ask(req)
    assert actor == {"id": "", "kind": "unknown", "display": {"name": ""}, "is_host_owner": False}
    assert rows == []


def test_a_forged_header_body_field_or_query_does_not_change_the_answer(rows, ask):
    req = _owner_request()
    req = _request(
        path=f"/api/apps/{APP}/whoami?user=evil",
        headers={"X-KiroCrew-Principal": "p_someoneelse"},
        user=OWNER,
        is_dashboard_user=True,
        app="",
        author={"id": "p_forged"},
    )
    req[ACTOR_REQUEST_KEY] = ActorContext(
        principal=local_operator_principal(OWNER), request_id="req", transport=Transport.HTTP
    )
    actor = ask(req)
    assert actor["id"] == local_operator_principal(OWNER).id
    assert actor["is_host_owner"] is True
    assert rows == []


def test_an_unattributed_person_session_reads_as_unknown_with_no_shared_id(rows, ask):
    """A LAN token or proxied session the gateway could not attribute has no stable id."""
    from kiro_crew.shared_crew.identity import unknown_actor

    req = _request(user=OWNER, is_dashboard_user=True, app="")
    req[ACTOR_REQUEST_KEY] = unknown_actor(None)
    actor = ask(req)
    assert actor == {"id": "", "kind": "unknown", "display": {"name": ""}, "is_host_owner": True}
    assert rows == []


def test_an_absent_app_claim_is_not_a_person(rows, ask):
    req = _request(user=OWNER, is_dashboard_user=True)
    req[ACTOR_REQUEST_KEY] = ActorContext(
        principal=local_operator_principal(OWNER), request_id="req", transport=Transport.HTTP
    )
    assert ask(req)["kind"] == "unknown"


def test_a_caller_cannot_change_the_unknown_value_another_read_returns(rows, ask):
    first = ask(_request(app=APP, is_dashboard_user=False))
    first["display"]["name"] = "Mallory"
    first["id"] = "p_forged"
    assert ask(_request(app=APP, is_dashboard_user=False)) == {
        "id": "",
        "kind": "unknown",
        "display": {"name": ""},
        "is_host_owner": False,
    }


def test_a_non_request_argument_raises_and_is_recorded(rows, ask):
    with pytest.raises(TypeError):
        ask({"path": "/api/apps/x/whoami"})
    assert [(r["operation"], r["outcome"]) for r in rows] == [(f"{APP}.request_actor", "denied")]
