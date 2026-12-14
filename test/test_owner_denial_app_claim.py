"""An owner-only refusal of an app token names the app on its row (``metadata.app``).

``require_owner_dashboard_request``, which ``AppContext.require_owner`` reaches, records
``caller`` as ``request["user"]``: for an app token that is the person the token acts
for, so ``caller`` alone cannot say that an app token probed an owner-only surface. The
app claim token auth published (``request["app"]``) rides along as ``metadata.app``. A
dashboard session's empty claim and an internal caller's absent one add no key, and the
owner, whom the gate admits, gets no row at all. No decision changes.

The AWS consent endpoints' own owner gate (``dashboard/handlers/aws_consent.py``
``_deny_non_owner``) writes its refusal through ``aws_consent.audit_decision``, which
records ``gateway`` as the caller, so there the claim is the only part of the row that
says an app made the request. It is passed the same way and lands in the same key.

Each row is built by the real ``SecurityEventLog.log_api_access`` and kept in memory
instead of being written, so nothing reaches the real audit log.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.apps.context import AppContext
from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request
from kiro_crew.dashboard.handlers.aws_consent import _deny_non_owner as deny_aws_consent
from kiro_crew.sel import SecurityEvent, SecurityEventLog

#: The app whose route calls the gate.
ROUTE_APP = "gate-probe"
#: The app the request's token was minted for. Distinct from ``ROUTE_APP`` so the row is
#: seen to name the token's app, read off the request, and not the context's.
TOKEN_APP = "token-probe"
OWNER = "owner-1"
_ABSENT = object()


class _Rows:
    """The real ``log_api_access`` row builder, with a sink that keeps each event."""

    def __init__(self) -> None:
        self.events: list[SecurityEvent] = []

    def log(self, event: SecurityEvent, *, critical: bool = False) -> None:
        self.events.append(event)

    def log_api_access(self, **kwargs: Any) -> None:
        SecurityEventLog.log_api_access(self, **kwargs)  # type: ignore[arg-type]


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> _Rows:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink


def _request(user: str | None, app: object) -> web.Request:
    """A request carrying the claims token auth would publish; ``_ABSENT`` sets none."""
    server_app = web.Application()
    server_app["state"] = SimpleNamespace(owner_id=OWNER)
    request = make_mocked_request("POST", "/write", app=server_app)
    if user is not None:
        request["user"] = user
    if app is not _ABSENT:
        request["app"] = app
    return request


def _row(event: SecurityEvent) -> dict[str, Any]:
    """Every field of the row except the two minted per write."""
    fields = dataclasses.asdict(event)
    del fields["event_id"], fields["timestamp"]
    return fields


def _denial(caller: str, operation: str, metadata: dict[str, Any]) -> dict[str, Any]:
    return {
        "event_type": "api_access",
        "caller_identity": caller,
        "agent": "",
        "source": "dashboard",
        "operation": operation,
        "tool_kind": "",
        "outcome": "denied",
        "resources": "non_owner_block",
        "downstream_service": "",
        "request_id": "",
        "error": "",
        "prev_hash": "",
        "entry_hash": "",
        "metadata": metadata,
    }


def _consent_denial(operation: str, metadata: dict[str, Any]) -> dict[str, Any]:
    """The row ``aws_consent.audit_decision`` writes for a consent endpoint's refusal."""
    return {
        **_denial("gateway", "aws_consent.denied", metadata),
        "source": "aws-consent",
        "resources": f"*: {operation}: non-owner caller refused",
    }


@pytest.mark.asyncio
async def test_an_app_tokens_refusal_through_the_app_gate_names_the_app(
    tmp_path: Path, rows: _Rows
) -> None:
    ctx = AppContext(name=ROUTE_APP, data_dir=tmp_path)
    # An app token carries the user it was minted for, here the owner themself.
    denied = await ctx.require_owner(_request(OWNER, TOKEN_APP), "save_item")
    assert denied is not None and denied.status == 403
    assert [_row(e) for e in rows.events] == [
        _denial(OWNER, f"{ROUTE_APP}.save_item", {"app": TOKEN_APP})
    ]


@pytest.mark.asyncio
async def test_an_app_tokens_refusal_on_a_core_route_names_the_app(rows: _Rows) -> None:
    denied = await require_owner_dashboard_request(_request("U_OTHER", TOKEN_APP), "core.write")
    assert denied is not None and denied.status == 403
    assert [_row(e) for e in rows.events] == [_denial("U_OTHER", "core.write", {"app": TOKEN_APP})]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user", "app"),
    [("allowlisted-2", ""), (OWNER, _ABSENT), (None, _ABSENT)],
    ids=["non-owner-dashboard-session", "missing-app-claim", "internal-or-no-claims"],
)
async def test_a_refusal_without_an_app_claim_adds_no_app_key(
    tmp_path: Path, rows: _Rows, user: str | None, app: object
) -> None:
    ctx = AppContext(name=ROUTE_APP, data_dir=tmp_path)
    denied = await ctx.require_owner(_request(user, app), "save_item")
    assert denied is not None and denied.status == 403
    assert [_row(e) for e in rows.events] == [
        _denial(user or "unknown", f"{ROUTE_APP}.save_item", {})
    ]


@pytest.mark.asyncio
async def test_the_owner_is_admitted_and_no_row_is_written(tmp_path: Path, rows: _Rows) -> None:
    ctx = AppContext(name=ROUTE_APP, data_dir=tmp_path)
    assert await ctx.require_owner(_request(OWNER, ""), "save_item") is None
    assert await require_owner_dashboard_request(_request(OWNER, ""), "core.write") is None
    assert await deny_aws_consent(_request(OWNER, ""), "aws_consent.read") is None
    assert rows.events == []


@pytest.mark.asyncio
async def test_an_app_tokens_aws_consent_refusal_names_the_app(rows: _Rows) -> None:
    # The token acts for the owner themself; the row's caller is the gateway either way.
    denied = await deny_aws_consent(_request(OWNER, TOKEN_APP), "aws_consent.grant")
    assert denied is not None and denied.status == 403
    assert [_row(e) for e in rows.events] == [
        _consent_denial("aws_consent.grant", {"app": TOKEN_APP})
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("user", "app"),
    [("allowlisted-2", ""), (OWNER, _ABSENT), (None, _ABSENT), (OWNER, None)],
    ids=["non-owner-dashboard-session", "missing-app-claim", "internal-or-no-claims", "non-str"],
)
async def test_an_aws_consent_refusal_without_an_app_claim_adds_no_app_key(
    rows: _Rows, user: str | None, app: object
) -> None:
    denied = await deny_aws_consent(_request(user, app), "aws_consent.read")
    assert denied is not None and denied.status == 403
    assert [_row(e) for e in rows.events] == [_consent_denial("aws_consent.read", {})]


def test_log_api_access_writes_the_app_key_only_when_set_and_bounded() -> None:
    sink = _Rows()
    long_claim = "gate probe " * 60
    for app in (TOKEN_APP, "", long_claim):
        sink.log_api_access(caller="u", operation="o", outcome="denied", app=app)
    sink.log_api_access(caller="u", operation="o", outcome="denied")
    assert [e.metadata for e in sink.events] == [
        {"app": TOKEN_APP},
        {},
        {"app": long_claim[:500]},
        {},
    ]
