"""A profile lookup Kiro answered and that could not be used says what the answer was.

The poll's answer carries the HTTP status and the error type's bare name under
``refusal``, and nothing else of Kiro's answer. The network is a scripted session
keyed by host; no test sleeps.
"""

from __future__ import annotations

import asyncio

import pytest
from test_kas_login_profile_throttle import (
    _THROTTLING_BODY,
    _HostSession,
    _Resp,
    _sign_in,
    _throttled,
)
from test_kas_login_service import _EU_CPS, _GAMMA_CPS, _US_CPS, _FailingResp, _page

from kiro_crew.auth.login import control_plane

_BODY_TEXT = "body-text-marker arn:aws:iam::111122223333:role/someone"


@pytest.mark.parametrize(
    "answered, code, refusal",
    [
        (
            _Resp(400, {"__type": "com.example#AccessDeniedException", "message": _BODY_TEXT}),
            "profile_lookup_failed",
            {"status": 400, "type": "AccessDeniedException"},
        ),
        (_Resp(403, {"message": _BODY_TEXT}), "profile_lookup_failed", {"status": 403}),
        (
            _Resp(503, {"__type": "InternalServerException", "message": _BODY_TEXT}),
            "profile_lookup_failed",
            {"status": 503, "type": "InternalServerException"},
        ),
        (_Resp(400, {"__type": "Not A Bare Name"}), "profile_lookup_failed", {"status": 400}),
        (_Resp(200, {"unexpected": _BODY_TEXT}), "profile_lookup_failed", {"status": 200}),
        (
            _Resp(200, {"profiles": [], "nextToken": "same-token"}),
            "profile_lookup_failed",
            {"status": 200},
        ),
        (
            _Resp(400, _THROTTLING_BODY),
            "profile_lookup_throttled",
            {"status": 400, "type": "ThrottlingException"},
        ),
        (_throttled(), "profile_lookup_throttled", {"status": 429}),
    ],
    ids=[
        "http-400-with-a-type",
        "http-403-no-type",
        "http-503-with-a-type",
        "type-that-is-not-a-bare-name",
        "http-200-not-a-listing",
        "http-200-page-token-repeats",
        "rate-limited-400",
        "rate-limited-429",
    ],
)
@pytest.mark.asyncio
async def test_the_poll_answer_carries_the_status_and_type_and_nothing_else_of_the_answer(
    tmp_path, monkeypatch, answered, code, refusal
):
    answer, _, _ = await _sign_in(tmp_path, monkeypatch, us=[answered])
    assert answer == {"status": "error", "code": code, "refusal": refusal}


@pytest.mark.asyncio
async def test_a_relay_viewer_host_that_refused_keeps_its_status_and_type():
    refused = _Resp(400, {"__type": "AccessDeniedException", "message": _BODY_TEXT})
    session = _HostSession({_GAMMA_CPS: [refused], _US_CPS: [_page([])], _EU_CPS: [_page([])]})
    with pytest.raises(control_plane.ControlPlaneError) as caught:
        await control_plane.list_available_profiles(
            "at", region="us-east-1", session=session, viewer_cps_url=_GAMMA_CPS
        )
    assert (caught.value.status, caught.value.kind) == (400, "AccessDeniedException")
    assert _BODY_TEXT not in str(caught.value)


@pytest.mark.asyncio
async def test_a_relay_viewer_host_that_did_not_answer_has_no_status_to_show():
    silent = _FailingResp(asyncio.TimeoutError())
    session = _HostSession({_GAMMA_CPS: [silent], _US_CPS: [_page([])], _EU_CPS: [_page([])]})
    with pytest.raises(control_plane.ControlPlaneError) as caught:
        await control_plane.list_available_profiles(
            "at", region="us-east-1", session=session, viewer_cps_url=_GAMMA_CPS
        )
    assert (caught.value.status, caught.value.kind) == (None, "")
