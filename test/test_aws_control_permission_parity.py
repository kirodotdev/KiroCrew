"""AWS Control's wheel copy declares the one host route its page calls.

The page's consent card reads, records and withdraws the person's confirmation of a
paid AWS service on core's ``/api/aws/consent`` (``GET``, ``POST`` and ``DELETE`` on
that one path, the service in the query string or the body). The compiled built-in
page called it as dashboard code (``api.awsConsent`` in
``website/src/api/client/security.ts``); an adopted bundle calls through the scoped
client, which refuses an undeclared path. So the wheel copy declares it by its exact
entry: a bare ``/api/aws/consent`` would also admit every child a later route adds
under it, and ``/api/aws`` every AWS route. The page's request carries the owner's
session. The handler refuses every app token and every caller but the owner
(``dashboard_owner_required``), so the entry gives the app's backend token no reach.
The route serves every gated paid service and an entry cannot name a query value, so
the page asks it only for ``s3`` and ``ce``, the two services this app gates. The app
repository declares the same list, so its adoption is no widening (E9).

Owning spec: docs/system-specs/modules/app-kit-platform.md, "Permission parity of
the wheel copies".
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
from pathlib import Path

import pytest
from test_aws_consent import _consent_request

from kiro_crew.apps import builtin_adoption_checks as checks
from kiro_crew.apps import manager
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.dashboard import token_auth_app_scope as scope

NAME = "aws-control"
ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ROOT / "src" / "kiro_crew" / "apps" / "builtins" / "aws_control" / "app.json"
CONSENT = "/api/aws/consent"
OWN = ["/api/apps/aws-control", "/api/apps/aws-control/*"]
HOST = ["=" + CONSENT]
#: Every host path the page calls (``website/src/apps/aws-control``).
PAGE_CALLS = [CONSENT]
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


def _shipped() -> dict:
    return json.loads(SHIPPED.read_text(encoding="utf-8"))


@pytest.fixture
def registered(tmp_path, monkeypatch):
    """The real wheel copy registered as a built-in in an isolated data home."""
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    shipped = _shipped()
    monkeypatch.setattr(manager, "_BUILTIN_APPS", [])
    monkeypatch.setattr(manager, "discover_builtin_apps", lambda *a, **k: [shipped])
    monkeypatch.setattr(manager, "_edition_builtin_apps", lambda: [])
    manager.register_builtin_apps()
    return shipped


def _repository_manifest(api: list[str]) -> AppManifest:
    """The app repository's manifest: the wheel copy's, with *api* as its grant."""
    data = copy.deepcopy(_shipped())
    data["permissions"]["api"] = api
    return AppManifest.from_dict(data)


def _matches(declared: list[str], path: str) -> bool:
    return any(scope._api_pattern_matches(p, path) for p in declared)


def test_the_built_in_page_calls_the_consent_route():
    """The entry names what the built-in page already calls, and nothing it does not."""
    client = (ROOT / "website" / "src" / "api" / "client" / "security.ts").read_text(
        encoding="utf-8"
    )
    assert f"'{CONSENT}?service='" in client
    assert f"post('{CONSENT}'" in client


def test_the_built_in_page_asks_the_route_for_s3_and_ce_alone():
    """The route serves every gated service and an entry cannot name a query value, so
    parity rests on what the page asks for: the two services this app gates."""
    pages = ROOT / "website" / "src" / "apps" / "aws-control"
    asked: set[str] = set()
    for source in sorted(pages.glob("*.tsx")):
        if ".test." in source.name:
            continue
        text = source.read_text(encoding="utf-8")
        asked.update(re.findall(r"awsConsent\('([\w-]+)'\)", text))
        asked.update(re.findall(r"<AwsConsentGate\b[^>]*?\bservice=\"([\w-]+)\"", text))
    assert asked == {"s3", "ce"}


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


def test_the_consent_route_is_declared_by_its_exact_entry_and_no_neighbour_is():
    declared = _shipped()["permissions"]["api"]
    for path in PAGE_CALLS:
        assert _matches(declared, path), path
    for path in UNDECLARED:
        assert not _matches(declared, path), path
    for entry in declared:
        if entry not in OWN:
            assert entry.startswith(scope.EXACT_API_ENTRY_MARK), entry


def test_the_pinned_commits_list_still_adopts(registered):
    """The commit the pin names declares its own namespace alone; narrower adopts."""
    assert checks.permission_refusal(NAME, _repository_manifest(list(OWN))) is None


@pytest.mark.parametrize("wider", [CONSENT, CONSENT + "/*", "/api/aws/*"])
def test_a_wider_consent_entry_is_a_widening(registered, wider):
    manifest = _repository_manifest(OWN + [wider])
    assert checks.permission_refusal(NAME, manifest) == "permission_widening"


def test_the_backend_token_holding_the_entry_is_still_refused_by_the_handler(
    registered, monkeypatch
):
    """The scope layer admits the app's token on the path; the handler refuses it."""
    from kiro_crew.apps import host_exec_grants
    from kiro_crew.dashboard.handlers import aws_consent as handler

    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: name == NAME)
    monkeypatch.setattr(scope, "_app_perms_cache", {})
    monkeypatch.setattr(scope, "_app_perms_denied", set())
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
