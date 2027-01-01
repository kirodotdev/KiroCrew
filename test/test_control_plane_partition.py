"""A Kiro sign-in's token stays in its AWS partition (``kiro_cps_hosts.py``).

AWS GovCloud (US) has its own Kiro control planes, the hosts kiro-cli's
``cps_for_region`` maps ``us-gov-west-1`` and ``us-gov-east-1`` to. A GovCloud
sign-in, profile lookup and usage read go there and never to a commercial host,
and a commercial one never reaches a GovCloud host, as kiro-cli's
``token_stays_in_partition`` holds. The relay lease service has no GovCloud host,
so the Regions a Crew may lease from stay the commercial ones.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kiro_control_plane_fake import control_plane
from test_relay_client_lease import FakeLeaseService, StepClock, answer, make_source

import kiro_crew.dashboard.handlers.kiro_usage_api as api
import kiro_crew.dashboard.handlers.kiro_usage_api_key as key_api
from kiro_crew.auth.login import control_plane as cps
from kiro_crew.dashboard.handlers import relay_viewer
from kiro_crew.relay_client import lease
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_GOV_WEST = "https://management.us-gov-west-1.kiro.dev/"
_GOV_EAST = "https://management.us-gov-east-1.kiro.dev/"
_COMMERCIAL_REGIONS = ("us-east-1", "eu-central-1", "eu-west-1", "ap-southeast-2", "")
_FAKE_KEY = "FAKE-usage-key-0123456789"
_REFUSED = (400, {"__type": "example.controlplane#AccessDeniedException"})


def _is_govcloud(url: str) -> bool:
    return ".us-gov-" in url


def test_a_govcloud_region_resolves_to_its_govcloud_control_plane():
    assert cps.control_plane_url("us-gov-west-1") == _GOV_WEST
    assert cps.control_plane_url("us-gov-east-1") == _GOV_EAST
    # A GovCloud Region with no host of its own stays in GovCloud, never us-east-1.
    assert _is_govcloud(cps.control_plane_url("us-gov-north-9"))


def test_a_govcloud_sign_in_asks_only_govcloud_hosts():
    assert cps.control_plane_urls("us-gov-west-1") == [_GOV_WEST, _GOV_EAST]
    assert cps.control_plane_urls("us-gov-east-1") == [_GOV_EAST, _GOV_WEST]


def test_a_commercial_sign_in_never_asks_a_govcloud_host():
    for region in _COMMERCIAL_REGIONS:
        urls = cps.control_plane_urls(region)
        assert urls and not any(_is_govcloud(url) for url in urls), region
        assert not _is_govcloud(cps.control_plane_url(region)), region


def test_the_relay_lease_regions_stay_commercial():
    # The relay has no GovCloud host: tunnel.relay_lease_region offers commercial ones only.
    assert "us-east-1" in cps.CONTROL_PLANE_REGIONS
    assert not any(region.startswith("us-gov-") for region in cps.CONTROL_PLANE_REGIONS)
    assert cps.known_control_plane_url("us-gov-west-1") == ""
    assert cps.known_control_plane_url("us-gov-east-1") == ""


def test_the_usage_read_for_a_govcloud_profile_goes_to_its_govcloud_host():
    west = "arn:aws-us-gov:codewhisperer:us-gov-west-1:123456789012:profile/ABC"
    east = "arn:aws-us-gov:codewhisperer:us-gov-east-1:123456789012:profile/ABC"
    future = "arn:aws-us-gov:codewhisperer:us-gov-north-9:123456789012:profile/ABC"
    assert api._usage_endpoint(west) == _GOV_WEST
    assert api._usage_endpoint(east) == _GOV_EAST
    assert _is_govcloud(api._usage_endpoint(future))


def test_the_usage_read_for_a_commercial_profile_never_goes_to_govcloud():
    for region in _COMMERCIAL_REGIONS:
        arn = f"arn:aws:codewhisperer:{region}:123456789012:profile/ABC"
        assert not _is_govcloud(api._usage_endpoint(arn)), region
    assert not _is_govcloud(api._usage_endpoint(None))


def test_sign_in_and_the_usage_pill_read_one_table():
    assert api._USAGE_ENDPOINTS == cps._CPS_ENDPOINTS
    assert api._USAGE_ENDPOINTS["us-gov-west-1"] == _GOV_WEST


def test_an_api_key_is_never_offered_to_a_govcloud_host(monkeypatch):
    """A key names no partition: it is offered to the commercial hosts only."""
    monkeypatch.setattr(api, "_API_DEGRADED_WARNED", False)
    with control_plane(_REFUSED) as us, control_plane(_REFUSED) as eu, control_plane() as gov:
        table = {
            "us-east-1": us.url,
            "eu-central-1": eu.url,
            "eu-west-1": eu.url,
            "us-gov-west-1": gov.url,
        }
        monkeypatch.setattr(api, "_USAGE_ENDPOINTS", table)
        result = key_api.fetch_usage_limits_with_api_key(_FAKE_KEY)
    assert result.usage is None
    assert us.requests and eu.requests
    assert gov.requests == []


def test_the_usage_handler_still_loads_without_the_auth_package():
    """The dashboard imports the usage handler at boot; it must not pull in kiro_crew.auth."""
    src = Path(api.__file__).resolve().parents[3]
    probe = (
        "import sys; import kiro_crew.dashboard.handlers.kiro_usage_api; "
        "sys.exit(1 if 'kiro_crew.auth' in sys.modules else 0)"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=src,
        env={**os.environ, "PYTHONPATH": str(src)},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert done.returncode == 0, done.stderr[-2000:]


_GOV_ARN = "arn:aws-us-gov:codewhisperer:us-gov-west-1:123456789012:profile/ABC"
_COMMERCIAL_ARN = "arn:aws:codewhisperer:us-east-1:123456789012:profile/ABC"
_MIXED_ARN = "arn:aws:codewhisperer:us-gov-west-1:123456789012:profile/ABC"
_SET_CPS = "https://cps.example.test/"


@pytest.mark.asyncio
@pytest.mark.parametrize("region", ["us-gov-west-1", "us-gov-east-1"])
async def test_a_govcloud_sign_in_never_asks_the_relay_viewers_control_plane(monkeypatch, region):
    asked: list[str] = []

    async def _listing(url, *_args, **_kwargs):
        asked.append(url)
        arn = _COMMERCIAL_ARN if url == _SET_CPS else _GOV_ARN
        profiles = [cps.KiroProfile(arn=arn, profile_name="P")]
        return cps.ProfileListing(profiles=profiles, url=url, pages=1)

    monkeypatch.setattr(cps, "_list_profiles_at", _listing)
    session = object()
    listing = await cps.list_available_profiles(
        "at", region=region, session=session, viewer_cps_url=_SET_CPS
    )
    assert [p.arn for p in listing.profiles] == [_GOV_ARN]
    assert sorted(asked) == sorted([_GOV_WEST, _GOV_EAST])
    asked.clear()
    await cps.list_available_profiles(
        "at", region="us-east-1", session=session, viewer_cps_url=_SET_CPS
    )
    assert asked == [_SET_CPS]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "viewer_arns, chosen, hosts",
    [
        # Only the other partition's profile: the built-in hosts are asked.
        ([_GOV_ARN], "arn:built-in", "all"),
        # Its prefix is commercial, but the host is picked from the GovCloud Region.
        ([_MIXED_ARN], "arn:built-in", "all"),
        # One of each: the sign-in's own is kept, and the viewer's answer is final.
        ([_GOV_ARN, _COMMERCIAL_ARN], _COMMERCIAL_ARN, "viewer"),
    ],
)
async def test_a_listed_profile_of_another_partition_is_dropped(
    monkeypatch, viewer_arns, chosen, hosts
):
    asked: list[str] = []

    async def _page(url, *_args):
        asked.append(url)
        arns = viewer_arns if url == _SET_CPS else ["arn:built-in"]
        return [cps.KiroProfile(arn=arn, profile_name="P") for arn in arns], None

    monkeypatch.setattr(cps, "_profiles_page", _page)
    listing = await cps.list_available_profiles(
        "at", region="us-east-1", session=object(), viewer_cps_url=_SET_CPS
    )
    assert [p.arn for p in listing.profiles] == [chosen]
    built_in = cps.control_plane_urls("us-east-1") if hosts == "all" else []
    assert asked == [_SET_CPS, *built_in]


@pytest.mark.asyncio
async def test_a_throttled_lookup_is_reported_when_only_another_partition_was_listed(monkeypatch):
    """A dropped profile is not progress, so the refused next page is still the answer."""

    async def _page(_url, body, *_args):
        if "nextToken" in body:
            raise cps.ControlPlaneThrottled("slow down", status=429)
        return [cps.KiroProfile(arn=_GOV_ARN, profile_name="P")], "page-2"

    monkeypatch.setattr(cps, "_profiles_page", _page)
    with pytest.raises(cps.ControlPlaneThrottled):
        await cps.list_available_profiles("at", region="us-east-1", session=object())


@pytest.mark.parametrize("state", [None, b"us-gov-west-1"])
def test_a_token_whose_region_row_cannot_be_read_has_no_region(tmp_path, monkeypatch, state):
    """No table, or a value that is not text: not the same as a Builder ID's missing row."""
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    store = tmp_path / "data.sqlite3"
    blob = {"access_token": "at", "expires_at": (now + timedelta(hours=1)).isoformat()}
    with contextlib.closing(sqlite3.connect(store)) as db, db:
        db.execute("CREATE TABLE auth_kv (key TEXT, value TEXT)")
        db.execute("INSERT INTO auth_kv VALUES ('kirocli:odic:token', ?)", (json.dumps(blob),))
        if state is not None:
            db.execute("CREATE TABLE state (key TEXT, value BLOB)")
            db.execute("INSERT INTO state VALUES ('auth.idc.region', ?)", (state,))
    monkeypatch.setattr(api.hooks, "emit_internal_read_audit", lambda *_a: True)
    found = api._token_from_sqlite(store, now)
    assert found is not None and found.region == ""


def test_an_sso_cache_organization_token_keeps_its_token_type(monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    blob = {
        "accessToken": "at",
        "expiresAt": (now + timedelta(hours=1)).isoformat(),
        "authMethod": "external_idp",
        "profileArn": _GOV_ARN,
    }
    monkeypatch.setattr(api.hooks, "safe_read_file_internal", lambda _id: json.dumps(blob))
    found = api._token_from_json("any", now)
    assert found is not None
    assert (found.region, found.token_type) == ("us-gov-west-1", api.TOKEN_TYPE_EXTERNAL_IDP)


def test_the_relay_viewer_sends_a_govcloud_sign_in_to_its_own_host():
    assert relay_viewer._control_plane(_SET_CPS, _GOV_ARN) == _GOV_WEST
    assert relay_viewer._control_plane("", _GOV_ARN) == _GOV_WEST
    assert relay_viewer._control_plane(_SET_CPS, _COMMERCIAL_ARN) == _SET_CPS
    assert relay_viewer._control_plane(_SET_CPS, "") == _SET_CPS


@pytest.mark.asyncio
async def test_a_govcloud_personal_crew_posts_no_lease_to_a_set_url(tmp_path):
    async with FakeLeaseService() as service:
        source = make_source(service, tmp_path, StepClock(), profile_arn=lambda: _GOV_ARN)
        try:
            with pytest.raises(lease._Stop, match="no lease service URL"):
                await source._post("at", {}, lease.RENEW_TARGET)
        finally:
            await source.aclose()
        assert service.requests == [] and service.releases == []


@pytest.mark.parametrize(
    ("region", "expected_arn", "asked"),
    [
        ("us-gov-east-1", None, [_GOV_EAST]),
        ("us-gov-west-1", _GOV_ARN, [_GOV_WEST]),
        ("us-gov-west-1", _COMMERCIAL_ARN, []),
        ("us-east-1", _GOV_ARN, []),
        ("us-east-1", _COMMERCIAL_ARN, [api._USAGE_ENDPOINT]),
        ("eu-central-1", None, [api._USAGE_ENDPOINT]),
        # Nothing ties the token to a partition: it goes nowhere.
        ("", None, []),
        ("", _GOV_ARN, []),
        ("", _COMMERCIAL_ARN, []),
    ],
)
def test_a_discovered_token_is_offered_only_inside_its_partition(
    monkeypatch, region, expected_arn, asked
):
    """A stored token that names its Region goes to that partition's host or nowhere."""
    hosts: list[str] = []

    def _probe(_token, *, endpoint, **_kwargs):
        hosts.append(endpoint)
        return None

    def _read(_token, _arn, *, endpoint, **_kwargs):
        hosts.append(endpoint)
        return api._Attempt(None, "refused")

    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    trusted_path = api._CLI_SQLITE_DBS[0]
    monkeypatch.setattr(api, "_token_from_json", lambda *_a: None)
    monkeypatch.setattr(
        api,
        "_token_from_sqlite",
        lambda db, now: (
            api._StoreToken("at", expiry, None, region=region) if db == trusted_path else None
        ),
    )
    monkeypatch.setattr(api, "_list_profile_arn", _probe)
    monkeypatch.setattr(api, "_get_usage", _read)
    api.fetch_usage_limits(expected_arn)
    assert list(dict.fromkeys(hosts)) == asked


@pytest.mark.parametrize("expected_arn", [_GOV_ARN, _COMMERCIAL_ARN])
def test_a_non_cli_token_with_no_region_is_never_sent(monkeypatch, expected_arn):
    """An IDE or SSO cache token that names no Region: its partition is unknown."""
    hosts: list[str] = []

    def _post(_token, _target, _payload, *, endpoint, **_kwargs):
        hosts.append(endpoint)
        return None

    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    monkeypatch.setattr(api, "_token_from_json", lambda *_a: api._StoreToken("at", expiry, None))
    monkeypatch.setattr(api, "_token_from_sqlite", lambda *_a: None)
    monkeypatch.setattr(api, "_post", _post)
    assert api.fetch_usage_limits(expected_arn).usage is None
    assert hosts == []


@pytest.mark.parametrize(
    "extra, region",
    [
        ({"region": "us-gov-west-1", "profileArn": _COMMERCIAL_ARN}, "us-gov-west-1"),
        ({"profileArn": _GOV_ARN}, "us-gov-west-1"),
        ({"profileArn": _COMMERCIAL_ARN}, "us-east-1"),
        ({"authMethod": "social", "provider": "Google"}, "us-east-1"),
        ({"authMethod": "external_idp"}, ""),
        ({"profileArn": "not-an-arn"}, ""),
    ],
)
def test_an_sso_cache_token_takes_its_region_from_its_own_file(monkeypatch, extra, region):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    blob = {"accessToken": "at", "expiresAt": (now + timedelta(hours=1)).isoformat(), **extra}
    monkeypatch.setattr(api.hooks, "safe_read_file_internal", lambda _id: json.dumps(blob))
    found = api._token_from_json("any", now)
    assert found is not None and found.region == region


def _organization_store(path: Path, profile: str | None) -> None:
    """kiro-cli's store after a work account sign-in: the token row names no Region."""
    expires = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    token = {"access_token": "at", "expires_at": expires, "issuer_url": "https://idp.example.test"}
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE auth_kv (key TEXT, value TEXT)")
        db.execute("CREATE TABLE state (key TEXT, value TEXT)")
        db.execute(
            "INSERT INTO auth_kv VALUES (?, ?)",
            (api.AUTH_EXTERNAL_IDP_TOKEN_KEY, json.dumps(token)),
        )
        # Another kind's row, which an organization token must not take.
        db.execute("INSERT INTO state VALUES ('auth.idc.region', 'us-gov-east-1')")
        if profile is not None:
            db.execute("INSERT INTO state VALUES (?, ?)", (api.AUTH_PROFILE_STATE_KEY, profile))


@pytest.mark.parametrize(
    "profile, expected_arn, asked",
    [
        # A commercial organization keeps its credits, with or without whoami's ARN.
        (json.dumps({"arn": _COMMERCIAL_ARN}), _COMMERCIAL_ARN, [api._USAGE_ENDPOINT]),
        (json.dumps({"arn": _COMMERCIAL_ARN}), None, [api._USAGE_ENDPOINT]),
        (
            json.dumps({"arn": _COMMERCIAL_ARN.replace("us-east-1", "eu-central-1")}),
            None,
            ["https://management.eu-central-1.kiro.dev/"],
        ),
        # A GovCloud one is read at its own host, and never for a commercial profile.
        (json.dumps({"arn": _GOV_ARN}), _GOV_ARN, [_GOV_WEST]),
        (json.dumps({"arn": _GOV_ARN}), None, [_GOV_WEST]),
        (json.dumps({"arn": _GOV_ARN}), _COMMERCIAL_ARN, []),
        # Nothing names its partition: not sent.
        (None, _COMMERCIAL_ARN, []),
        (None, None, []),
        ("not json", None, []),
        (json.dumps(["arn"]), None, []),
    ],
)
def test_an_organization_token_is_read_where_its_selected_profile_is(
    tmp_path, monkeypatch, profile, expected_arn, asked
):
    store = tmp_path / "data.sqlite3"
    _organization_store(store, profile)
    arn = json.loads(profile)["arn"] if asked else ""
    calls: list[tuple[str, str]] = []

    def _post(_token, target, _payload, *, endpoint, token_type):
        assert token_type == api.TOKEN_TYPE_EXTERNAL_IDP
        calls.append((target, endpoint))
        body: dict = {"profiles": [{"arn": arn}]}
        if target == api._TARGET_GET_USAGE:
            credit = {"resourceType": "CREDIT", "currentUsage": 1, "usageLimit": 50}
            body = {"usageBreakdownList": [credit]}
        return api._Resp(200, json.dumps(body))

    monkeypatch.setattr(api.hooks, "emit_internal_read_audit", lambda *_a: True)
    monkeypatch.setattr(api.hooks, "safe_read_file_internal", lambda _id: None)
    monkeypatch.setattr(api, "_CLI_SQLITE_DBS", (store,))
    monkeypatch.setattr(api, "_OTHER_SQLITE_DBS", ())
    monkeypatch.setattr(api, "_PROFILE_ARN_CACHE", {})
    monkeypatch.setattr(api, "_post", _post)
    result = api.fetch_usage_limits(expected_arn)
    assert list(dict.fromkeys(endpoint for _target, endpoint in calls)) == asked
    assert (result.usage is not None) is bool(asked)


def test_an_identity_center_region_does_not_pick_the_commercial_usage_host(tmp_path, monkeypatch):
    """It is the Identity Center's Region; the profile can be in us-east-1."""
    store = tmp_path / "data.sqlite3"
    expires = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    with contextlib.closing(sqlite3.connect(store)) as db, db:
        db.execute("CREATE TABLE auth_kv (key TEXT, value TEXT)")
        db.execute("CREATE TABLE state (key TEXT, value TEXT)")
        db.execute(
            "INSERT INTO auth_kv VALUES (?, ?)",
            (
                "kirocli:odic:token",
                json.dumps({"access_token": "at", "expires_at": expires}),
            ),
        )
        db.execute("INSERT INTO state VALUES ('auth.idc.region', 'eu-central-1')")
    asked: list[str] = []

    def _post(_token, _target, _payload, *, endpoint, **_kwargs):
        asked.append(endpoint)
        return None

    monkeypatch.setattr(api.hooks, "emit_internal_read_audit", lambda *_a: True)
    monkeypatch.setattr(api.hooks, "safe_read_file_internal", lambda _id: None)
    monkeypatch.setattr(api, "_CLI_SQLITE_DBS", (store,))
    monkeypatch.setattr(api, "_OTHER_SQLITE_DBS", ())
    monkeypatch.setattr(api, "_PROFILE_ARN_CACHE", {})
    monkeypatch.setattr(api, "_post", _post)
    api.fetch_usage_limits(None)
    assert list(dict.fromkeys(asked)) == [api._USAGE_ENDPOINT]


@pytest.mark.parametrize(
    "region,arn", [("us-gov-west-1", _GOV_ARN), ("us-east-1", _COMMERCIAL_ARN)]
)
@pytest.mark.parametrize(
    "url,gov",
    [
        (_GOV_EAST, True),
        (_GOV_WEST.removesuffix("/"), True),
        (_GOV_WEST + "/", True),
        (_GOV_WEST + "?x=1", True),
        ("https://US-GOV-WEST-1.example.test/", True),
        (_SET_CPS, False),
        ("http://127.0.0.1:8765/", False),
        ("http://[::1]:8765/", False),
        ("https://gamma.example.test/us-gov-west-1", False),
        ("https://us-gov-west-1@example.test/?x=us-gov-east-1", False),
    ],
)
@pytest.mark.asyncio
async def test_viewer_override_partition_matches_in_both_callers(
    monkeypatch, region, arn, url, gov
):
    from kiro_crew import kiro_cps_hosts

    allowed = (
        url.removesuffix("/") in {host.removesuffix("/") for host in (_GOV_WEST, _GOV_EAST)}
        if region.startswith("us-gov-")
        else not gov
    )
    assert kiro_cps_hosts.cps_url_matches_region(url, region) is allowed
    assert relay_viewer._control_plane(url, arn) == (
        url if allowed else cps.control_plane_url(region)
    )
    asked = []

    async def listing(host, *_args, **_kwargs):
        asked.append(host)
        return cps.ProfileListing(
            profiles=[cps.KiroProfile(arn=arn, profile_name="Profile")], url=host, pages=1
        )

    monkeypatch.setattr(cps, "_list_profiles_at", listing)
    await cps.list_available_profiles("at", region=region, session=object(), viewer_cps_url=url)
    assert asked == ([url] if allowed else cps.control_plane_urls(region))


@pytest.mark.parametrize("key", api._SQLITE_TOKEN_KEYS)
@pytest.mark.parametrize("blob_region", ["", "us-east-1"])
def test_sqlite_idc_region_is_read_only_for_oidc_tokens(tmp_path, monkeypatch, key, blob_region):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    store = tmp_path / "data.sqlite3"
    with contextlib.closing(sqlite3.connect(store)) as db, db:
        db.execute("CREATE TABLE auth_kv (key TEXT, value TEXT)")
        db.execute("CREATE TABLE state (key TEXT, value TEXT)")
        blob = {
            "access_token": "at",
            "expires_at": (now + timedelta(hours=1)).isoformat(),
            "region": blob_region,
        }
        db.execute("INSERT INTO auth_kv VALUES (?, ?)", (key, json.dumps(blob)))
        db.execute("INSERT INTO state VALUES (?, ?)", ("auth.idc.region", "us-gov-east-1"))
    monkeypatch.setattr(api.hooks, "emit_internal_read_audit", lambda *_a: True)
    found = api._token_from_sqlite(store, now)
    assert found is not None
    without_blob = {api.AUTH_EXTERNAL_IDP_TOKEN_KEY: "", "kirocli:social:token": "us-east-1"}
    assert found.region == (blob_region or without_blob.get(key, "us-gov-east-1"))


@pytest.mark.asyncio
async def test_whoami_preserves_a_govcloud_profile(monkeypatch):
    from kiro_crew.dashboard.handlers import sessions

    raw = json.dumps({"email": "user@example.test", "accountType": "IamIdentityCenter"})
    proc = SimpleNamespace(
        returncode=0,
        communicate=AsyncMock(return_value=((raw + "\nProfile: " + _GOV_ARN).encode(), b"")),
    )
    monkeypatch.setattr(sessions, "_wrap_argv_whoami", lambda _b: (["kiro-cli"], None))
    monkeypatch.setattr(sessions, "cgroup_scope_argv", lambda argv: argv)
    monkeypatch.setattr(sessions, "_kiro_cli_child_env", lambda _env: {})
    monkeypatch.setattr(sessions, "spawn_supervised_oneshot", AsyncMock(return_value=proc))
    identity = await sessions._fetch_whoami_or_none("kiro-cli")
    assert identity is not None and identity["_profile_arn"] == _GOV_ARN


@pytest.mark.asyncio
async def test_govcloud_sign_in_cannot_host_but_a_commercial_switch_can(monkeypatch):
    from kiro_crew.auth import bridge
    from kiro_crew.relay_client import lease_signin

    token = SimpleNamespace(
        identity="identity_center",
        profile_arn=_GOV_ARN,
        access_token="at",
        auth_method="identity_center",
    )
    provider = SimpleNamespace(current=AsyncMock(return_value=token))
    monkeypatch.setattr(
        bridge, "default_token_store", lambda: SimpleNamespace(resolve=lambda: token)
    )
    with pytest.raises(lease.LeaseSignInCannotHost, match="relay has no GovCloud Region"):
        await lease_signin.read_lease_sign_in(provider=provider)
    assert not lease_signin.stored_sign_in_can_host()
    token.profile_arn = _COMMERCIAL_ARN
    assert lease_signin.stored_sign_in_can_host()
    assert (await lease_signin.read_lease_sign_in(provider=provider)).profile_arn == _COMMERCIAL_ARN


@pytest.mark.asyncio
async def test_govcloud_lease_holds_and_resumes_after_a_commercial_switch(tmp_path):
    from kiro_crew.relay_client import lease_signin

    token = SimpleNamespace(
        identity="identity_center",
        profile_arn=_GOV_ARN,
        access_token="at",
        auth_method="identity_center",
    )
    provider = SimpleNamespace(current=AsyncMock(return_value=token))

    async def sign_in(rejected):
        return await lease_signin.read_lease_sign_in(rejected, provider=provider)

    clock = StepClock()
    async with FakeLeaseService(credentials={"at"}) as service:
        source = make_source(
            service, tmp_path, clock, sign_in=sign_in, profile_arn=lambda: token.profile_arn
        )
        try:
            with pytest.raises(lease._Later, match="relay has no GovCloud Region"):
                await source._call(False)
            assert source._hold_cannot_host_yet and not source._stopped
            assert service.requests == []
            token.profile_arn = _COMMERCIAL_ARN
            clock.now = source._hold_until
            service.queue(200, answer(0))
            await source._call(False)
            assert len(service.requests) == 1
        finally:
            await source.aclose()


def test_sqlite_token_and_region_share_a_read_snapshot(tmp_path, monkeypatch):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    store = tmp_path / "data.sqlite3"
    blob = {"access_token": "old", "expires_at": (now + timedelta(hours=1)).isoformat()}
    with contextlib.closing(sqlite3.connect(store)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE auth_kv (key TEXT, value TEXT)")
        writer.execute("CREATE TABLE state (key TEXT, value TEXT)")
        writer.execute(
            "INSERT INTO auth_kv VALUES (?, ?)", ("kirocli:odic:token", json.dumps(blob))
        )
        writer.execute("INSERT INTO state VALUES (?, ?)", ("auth.idc.region", "us-east-1"))
        writer.commit()

        def commit_between_reads(_read_id, outcome):
            assert outcome == "success"
            writer.execute(
                "UPDATE auth_kv SET value=?", (json.dumps({**blob, "access_token": "new"}),)
            )
            writer.execute("UPDATE state SET value='us-gov-west-1'")
            writer.commit()
            return True

        monkeypatch.setattr(api.hooks, "emit_internal_read_audit", commit_between_reads)
        found = api._token_from_sqlite(store, now)
        assert found is not None
        assert (found.token, found.region) == ("old", "us-east-1")
