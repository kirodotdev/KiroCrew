"""Regression tests for whole-string slug and CloudFront host validation in webapp_preview."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web

from kiro_crew.dashboard.handlers import webapp_preview as wp
from kiro_crew.deploy import deployed_hosts


@pytest.mark.asyncio
async def test_api_artifact_app_preview_rejects_trailing_newline_slug(monkeypatch) -> None:
    monkeypatch.setattr(wp, "require_owner_for_dashboard_caller", AsyncMock(return_value=None))

    def _unexpected_local_check(_request):
        raise AssertionError("invalid slug should be rejected before local request check")

    monkeypatch.setattr(wp, "is_direct_local_request", _unexpected_local_check)

    req = SimpleNamespace(match_info={"slug": "my-app\n"})
    resp = await wp.api_artifact_app_preview(req)  # type: ignore[arg-type]
    assert resp.status == 400
    assert json.loads(resp.text) == {"error": "invalid slug"}


@pytest.mark.asyncio
async def test_serve_artifact_app_file_rejects_trailing_newline_slug(monkeypatch) -> None:
    monkeypatch.setattr(wp, "_PLATFORM_SUPPORTED", True)

    def _unexpected_read(*_args, **_kwargs):
        raise AssertionError("invalid slug should 404 before filesystem read")

    monkeypatch.setattr(wp, "_resolve_and_read", _unexpected_read)

    req = SimpleNamespace(
        match_info={"slug": "my-app\n", "token": "tok", "path": "index.html"},
        remote="127.0.0.1",
    )
    with pytest.raises(web.HTTPNotFound):
        await wp.serve_artifact_app_file(req)  # type: ignore[arg-type]


def test_cloudfront_host_regex_rejects_trailing_newline() -> None:
    assert deployed_hosts.CLOUDFRONT_HOST_RE.fullmatch("d111111abcdef8.cloudfront.net") is not None
    assert deployed_hosts.CLOUDFRONT_HOST_RE.fullmatch("d111111abcdef8.cloudfront.net\n") is None
