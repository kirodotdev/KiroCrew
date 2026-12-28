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

import pytest
from kiro_control_plane_fake import control_plane
from test_relay_client_lease import FakeLeaseService, StepClock, make_source

import kiro_crew.dashboard.handlers.kiro_usage_api as api
import kiro_crew.dashboard.handlers.kiro_usage_api_key as key_api
from kiro_crew.auth import service as auth_service
from kiro_crew.auth.login import control_plane as cps
from kiro_crew.auth.shape import Transport
from kiro_crew.auth.store import TokenStore
from kiro_crew.dashboard.handlers import relay_viewer
from kiro_crew.relay_client import lease
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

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
_SET_CPS = "https://cps.example.test/"


@pytest.mark.asyncio
@pytest.mark.parametrize("region", ["us-gov-west-1", "us-gov-east-1"])
async def test_a_govcloud_sign_in_never_asks_the_relay_viewers_control_plane(monkeypatch, region):
    asked: list[str] = []

    async def _listing(url, *_args, **_kwargs):
        asked.append(url)
        profiles = [cps.KiroProfile(arn=_GOV_ARN, profile_name="Gov")]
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
    ("region", "start_url", "used"),
    [
        ("", "https://start.us-gov-home.awsapps.com/directory/example", "us-gov-west-1"),
        ("us-gov-east-1", "https://start.us-gov-home.awsapps.com/directory/x", "us-gov-east-1"),
        ("", "https://example.com/us-gov-home", "us-east-1"),
        ("", "", "us-east-1"),
        ("eu-central-1", "", "eu-central-1"),
    ],
)
async def test_an_organization_sign_in_starts_in_its_start_urls_partition(
    tmp_path, monkeypatch, region, start_url, used
):
    seen: list[str] = []

    async def _run(_self, _sock, _port, _state, *, region):
        seen.append(region)
        raise RuntimeError("stop before any request")

    monkeypatch.setattr(auth_service, "select_transport", lambda: Transport.LOOPBACK)
    monkeypatch.setattr(auth_service.KasLoginService, "_run_external_idp_loopback", _run)
    service = auth_service.KasLoginService(TokenStore(tmp_path), session=object())
    await service.begin_loopback("external_idp", external_idp_start_url=start_url, region=region)
    await async_wait_until(lambda: bool(seen))
    assert seen == [used]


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
            with pytest.raises(lease._Stop, match="built-in Kiro lease service host"):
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
        ("", None, [api._USAGE_ENDPOINT]),
    ],
)
def test_a_discovered_token_is_offered_only_inside_its_partition(
    tmp_path, monkeypatch, region, expected_arn, asked
):
    """A stored token that names its Region goes to that partition's host or nowhere."""
    hosts: list[str] = []

    def _probe(_token, *, endpoint, **_kwargs):
        hosts.append(endpoint)
        return None

    def _read(_token, _arn, *, endpoint, **_kwargs):
        hosts.append(endpoint)
        return api._Attempt(None, "refused")

    expiry = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    store = tmp_path / "data.sqlite3"
    with contextlib.closing(sqlite3.connect(store)) as db, db:
        db.execute("CREATE TABLE auth_kv (key TEXT, value TEXT)")
        blob = {"access_token": "at", "expires_at": expiry, "region": region}
        db.execute(
            "INSERT INTO auth_kv VALUES (?, ?)", (api._SQLITE_TOKEN_KEYS[0], json.dumps(blob))
        )
    monkeypatch.setattr(api, "_JSON_TOKEN_READ_IDS", ())
    monkeypatch.setattr(api, "_CLI_SQLITE_DBS", (store,))
    monkeypatch.setattr(api, "_OTHER_SQLITE_DBS", ())
    monkeypatch.setattr(api.hooks, "emit_internal_read_audit", lambda *_a: True)
    monkeypatch.setattr(api, "_list_profile_arn", _probe)
    monkeypatch.setattr(api, "_get_usage", _read)
    api.fetch_usage_limits(expected_arn)
    assert list(dict.fromkeys(hosts)) == asked
