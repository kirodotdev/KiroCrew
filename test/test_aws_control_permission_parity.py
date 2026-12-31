"""AWS Control's pin row freezes the one host route its page calls.

The page's consent card reads, records and withdraws the person's confirmation of a
paid AWS service on core's ``/api/aws/consent`` (``GET``, ``POST`` and ``DELETE`` on
that one path, the service in the query string or the body). The app's bundle calls it
through the scoped client, which refuses an undeclared path, so the app declares it by
its exact entry: a bare ``/api/aws/consent`` would also admit every child a later route
adds under it, and ``/api/aws`` every AWS route. The page's request carries the owner's
session. The handler refuses every app token and every caller but the owner
(``dashboard_owner_required``), so the entry gives the app's backend token no reach.

The wheel ships no copy of the app, so its pin row's ``deletedCopy`` is what E9
compares the repository's list with (``deleted_copy_baseline``). These checks read that
frozen copy from the shipped pin table.

Owning spec: docs/system-specs/modules/app-kit-platform.md, "Permission parity of
the wheel copies".
"""

# guard-tier: not a member -- it reads the pin table alone, not a shipped manifest or the page

from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from typing import Any

import pytest
from test_aws_consent import _consent_request

import kiro_crew
from kiro_crew.apps.builtin_adoption_baseline import deleted_copy_baseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.builtin_adoption_pins import parse_adoption_pins
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.dashboard import token_auth_app_scope as scope

NAME = "aws-control"
#: The shipped pin table, read from the file so no cached or harness table stands in.
PINS = Path(kiro_crew.__file__).resolve().parent / "apps" / "adoption-pins.json"
CONSENT = "/api/aws/consent"
OWN = ["/api/apps/aws-control", "/api/apps/aws-control/*"]
HOST = ["=" + CONSENT]
#: Neighbours of that path no declaration names.
UNDECLARED = [
    "/api/aws",
    "/api/aws/",
    "/api/aws/consentx",
    "/api/aws/consent/",
    "/api/aws/consent/x",
    "/api/aws/other",
    "/api/apps/other-app",
]


def _frozen() -> dict[str, Any]:
    pin = parse_adoption_pins(json.loads(PINS.read_text(encoding="utf-8"))).get(NAME)
    assert pin is not None and pin.deleted_copy, f"{NAME} has no frozen copy in its pin row"
    return json.loads(pin.deleted_copy)


def _refusal(api: list[str]) -> str | None:
    """E9's answer for a repository manifest with the frozen permissions and *api*."""
    frozen = _frozen()
    permissions = {**copy.deepcopy(frozen["permissions"]), "api": api}
    manifest = AppManifest.from_dict(
        {
            "name": NAME,
            "version": "0.1.14",
            "displayName": "AWS Control",
            "description": "Your cloud accounts, in plain language.",
            "permissions": permissions,
        }
    )
    return widening_refusal(manifest, deleted_copy_baseline(frozen))


def test_the_frozen_copy_declares_its_own_paths_and_the_consent_route():
    frozen = _frozen()
    assert frozen["permissions"]["api"] == OWN + HOST
    assert frozen["grants"]["api"] == OWN + HOST


def test_core_serves_read_record_and_withdraw_on_the_one_path():
    from aiohttp import web

    from kiro_crew.dashboard.routes import system

    app = web.Application()
    system.register(app)
    methods = {
        r.method
        for r in app.router.routes()
        if r.resource is not None and r.resource.canonical == CONSENT
    }
    assert {"GET", "POST", "DELETE"} <= methods


def test_the_frozen_entries_reach_the_consent_route_and_no_neighbour():
    declared = _frozen()["permissions"]["api"]
    assert any(scope._api_pattern_matches(entry, CONSENT) for entry in declared)
    for path in UNDECLARED:
        assert not any(scope._api_pattern_matches(entry, path) for entry in declared), path


@pytest.mark.parametrize("api", [OWN + HOST, OWN], ids=["the-same-list", "without-the-route"])
def test_the_repository_copy_adopts_without_widening(api):
    """The second list is the one releases before the consent route's entry declare."""
    assert _refusal(api) is None


@pytest.mark.parametrize("wider", [CONSENT, CONSENT + "/*", "/api/aws/*"])
def test_a_wider_consent_entry_is_a_widening(wider):
    assert _refusal(OWN + [wider]) == "permission_widening"


def test_the_backend_token_holding_the_entry_is_still_refused_by_the_handler(monkeypatch):
    """The scope layer admits the app's token on the path; the handler refuses it."""
    from kiro_crew.dashboard.handlers import aws_consent as handler

    declared = tuple(_frozen()["permissions"]["api"])
    monkeypatch.setattr(scope, "_app_api_allowlist", lambda _name: declared)
    assert scope.app_token_path_allowed(NAME, CONSENT)
    for path in UNDECLARED:
        assert not scope.app_token_path_allowed(NAME, path), path

    calls = (
        (handler.api_aws_consent_get, {"query": {"service": "s3"}}),
        (handler.api_aws_consent_post, {"body": {"service": "s3"}}),
        (handler.api_aws_consent_delete, {"query": {"service": "s3"}}),
    )
    for call, request in calls:
        resp = asyncio.run(call(_consent_request(app=NAME, **request)))
        assert resp.status == 403, call.__name__
        assert json.loads(resp.text)["code"] == "dashboard_owner_required", call.__name__
