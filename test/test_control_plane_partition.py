"""A Kiro sign-in's token stays in its AWS partition (``kiro_cps_hosts.py``).

AWS GovCloud (US) has its own Kiro control planes, the hosts kiro-cli's
``cps_for_region`` maps ``us-gov-west-1`` and ``us-gov-east-1`` to. A GovCloud
sign-in, profile lookup and usage read go there and never to a commercial host,
and a commercial one never reaches a GovCloud host, as kiro-cli's
``token_stays_in_partition`` holds. The relay lease service has no GovCloud host,
so the Regions a Crew may lease from stay the commercial ones.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from kiro_control_plane_fake import control_plane

import kiro_crew.dashboard.handlers.kiro_usage_api as api
import kiro_crew.dashboard.handlers.kiro_usage_api_key as key_api
from kiro_crew.auth.login import control_plane as cps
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
