"""A Region in an AWS partition Kiro does not run in is refused before a sign-in starts."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew.auth.login import builder_id
from kiro_crew.auth.service import (
    InvalidRegionError,
    InvalidStartUrlError,
    KasLoginService,
)
from kiro_crew.auth.store import TokenStore
from kiro_crew.dashboard.handlers import kas_login as handlers

_PORTAL = "https://example.awsapps.com/start"
_NOT_SERVED = "Kiro isn't available in the AWS Region"


class _Started(Exception):
    """The sign-in service was asked, in the Region it names."""


@pytest.fixture
def service(tmp_path, monkeypatch):
    """The real service; the first call to AWS raises :class:`_Started` instead."""

    async def register(region, **_kw):
        raise _Started(region)

    monkeypatch.setattr(builder_id, "register_client", register)
    return KasLoginService(TokenStore(tmp_path), session=SimpleNamespace(closed=False))


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["idc", "builder_id"])
@pytest.mark.parametrize(
    "region",
    ["cn-north-1", " cn-northwest-1 ", "us-iso-east-1", "us-isob-east-1", "eu-isoe-west-1"]
    + ["us-isof-south-1", "eusc-de-east-1"],
)
async def test_an_unserved_region_is_refused_before_aws_is_asked(service, provider, region):
    with pytest.raises(InvalidRegionError, match=_NOT_SERVED):
        await service.begin_device(provider, start_url=_PORTAL, region=region)


@pytest.mark.asyncio
@pytest.mark.parametrize("region", ["", "us-east-1"])
@pytest.mark.parametrize(
    "start_url",
    [
        "https://example.awsapps.cn/start",
        "https://ssoins-1234567890abcdef.portal.cn-north-1.app.aws",
    ],
)
async def test_a_china_portal_is_refused_whatever_region_is_typed(service, start_url, region):
    with pytest.raises(InvalidStartUrlError) as refused:
        await service.begin_device("idc", start_url=start_url, region=region)
    assert refused.value.reason == "region_not_served"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("region", "asked"),
    [
        ("", "us-east-1"),
        ("eu-central-1", "eu-central-1"),
        # No Kiro control plane of its own: its profiles are served from another Region.
        ("ap-southeast-2", "ap-southeast-2"),
        ("us-gov-west-1", "us-gov-west-1"),
        ("us-gov-east-1", "us-gov-east-1"),
    ],
)
async def test_a_served_region_still_starts(service, region, asked):
    with pytest.raises(_Started, match=f"^{asked}$"):
        await service.begin_device("idc", start_url=_PORTAL, region=region)


@pytest.mark.asyncio
async def test_a_work_account_with_an_unserved_region_is_refused(service):
    with pytest.raises(InvalidRegionError, match=_NOT_SERVED):
        await service.begin_loopback("external_idp", region="cn-north-1")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("begin", "provider"),
    [
        (handlers.api_kas_login_begin_device, "idc"),
        (handlers.api_kas_login_begin_loopback, "external_idp"),
    ],
)
async def test_the_form_gets_a_code_it_can_put_on_the_region_field(
    service, monkeypatch, begin, provider
):
    monkeypatch.setattr(handlers, "is_owner_dashboard_request", lambda _r: True)
    monkeypatch.setattr(handlers, "is_host_owner_dashboard_request", lambda _r: True)

    async def body(_request):
        return {"provider": provider, "start_url": _PORTAL, "region": "cn-north-1"}

    monkeypatch.setattr(handlers, "_read_json", body)
    app = web.Application()
    app["kas_login_service"] = service
    answer = await begin(make_mocked_request("POST", "/", app=app))
    assert answer.status == 400
    assert json.loads(answer.text)["code"] == "region_not_served"
