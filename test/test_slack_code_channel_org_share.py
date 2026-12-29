"""Which Slack shares withhold the code-channel dispatch exemption.

``conversations.info`` reports several kinds of share. Only a share with another
organisation -- Slack Connect, or an invitation to it still pending -- withholds
the exemption (``client._shared``, read through ``audience``). A share between
workspaces of one Enterprise org is judged like an unshared channel, and an
answer that cannot tell the two apart refuses as unknown.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from kiro_crew.dashboard.session_control_parts import code_channel_exemption as cce
from kiro_crew.slack.code_channels import audience
from kiro_crew.slack.code_channels import surface as cc_surface
from kiro_crew.slack.code_channels.client import parse_channel_info
from kiro_crew.slack.code_channels.store import ROOM_PRIVATE, ROOM_PUBLIC, Binding

CHANNEL = "C0CODECHAN1"
TEAM = "T0TEAM00001"
ANCHOR = "1700000000.000100"

#: A channel shared only between workspaces of one Enterprise org, as Slack answers it.
_ORG_ONLY = {
    "is_shared": True,
    "is_org_shared": True,
    "is_ext_shared": False,
    "is_pending_ext_shared": False,
    "is_archived": False,
}


@pytest.fixture(autouse=True)
def _admitted_workspace(_floor_monkeypatch, tmp_path):
    """An admitted workspace, public Conductor threads off, no reading held."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setattr(cc_surface, "workspace_admitted", lambda team: team == TEAM)
    _floor_monkeypatch.setattr(
        cce,
        "_live_config",
        lambda: SimpleNamespace(slack=SimpleNamespace(thread_conductor_public_channels=False)),
    )
    audience.clear()
    yield
    audience.clear()


def _binding(**kw) -> Binding:
    return Binding(channel_id=CHANNEL, team_id=TEAM, session_key="s", anchor_ts=ANCHOR, **kw)


def test_share_flags_parse_fail_closed():
    base = {"properties": {"record_channel": {"record_type": "agent_channel"}}}
    assert parse_channel_info(CHANNEL, {**base, "is_ext_shared": True}).shared is True
    assert parse_channel_info(CHANNEL, {**base, "is_pending_ext_shared": True}).shared is True
    assert parse_channel_info(CHANNEL, {**base, "is_ext_ws_shared": True}).shared is True
    assert parse_channel_info(CHANNEL, {**_ORG_ONLY, "is_ext_shared": True}).shared is True
    assert parse_channel_info(CHANNEL, {**_ORG_ONLY, "is_pending_ext_shared": True}).shared is True
    # Only inside this Enterprise org: not shared with another organisation.
    assert parse_channel_info(CHANNEL, {**base, **_ORG_ONLY}).shared is False
    # An org share whose outside flags are not both reported unset cannot be told apart.
    assert parse_channel_info(CHANNEL, {**base, "is_org_shared": True}).shared is None
    no_pending = {k: v for k, v in _ORG_ONLY.items() if k != "is_pending_ext_shared"}
    assert parse_channel_info(CHANNEL, no_pending).shared is None
    no_ext = {k: v for k, v in _ORG_ONLY.items() if k != "is_ext_shared"}
    assert parse_channel_info(CHANNEL, no_ext).shared is None
    # A flag in a shape Slack does not send never vouches for an org share.
    assert parse_channel_info(CHANNEL, {**_ORG_ONLY, "is_ext_ws_shared": "true"}).shared is None
    assert parse_channel_info(CHANNEL, {**_ORG_ONLY, "is_pending_ext_shared": 0}).shared is None
    assert parse_channel_info(CHANNEL, {**_ORG_ONLY, "is_ext_shared": 0}).shared is None
    assert parse_channel_info(CHANNEL, {**_ORG_ONLY, "is_ext_ws_shared": False}).shared is False
    assert parse_channel_info(CHANNEL, {"is_shared": True, "is_ext_shared": False}).shared is None
    internal = {**base, "is_ext_shared": False, "is_shared": False}
    assert parse_channel_info(CHANNEL, internal).shared is False
    assert parse_channel_info(CHANNEL, base).shared is None


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        (_ORG_ONLY, ""),
        ({**_ORG_ONLY, "is_ext_shared": True}, "(Slack Connect)"),
        ({**_ORG_ONLY, "is_org_shared": False, "is_ext_shared": True}, "(Slack Connect)"),
        ({**_ORG_ONLY, "is_pending_ext_shared": True}, "(Slack Connect)"),
        ({"is_shared": True, "is_archived": False}, "not freshly on record"),
        ({"is_archived": False}, "not freshly on record"),
        ({**_ORG_ONLY, "is_archived": True}, "archived"),
        ({"is_shared": False, "is_ext_shared": False, "is_archived": False}, ""),
    ],
    ids=[
        "org-only",
        "connect-and-org",
        "connect",
        "connect-pending",
        "umbrella-flag-only",
        "no-flags",
        "org-archived",
        "not-shared",
    ],
)
def test_the_exemption_admits_an_org_share_and_refuses_an_outside_or_unknown_one(raw, why):
    audience.note_channel_info(parse_channel_info(CHANNEL, raw))
    got = cce._channel_state_refusal(_binding())
    assert got == "" if not why else why in got
    if "Slack Connect" in got:
        assert raw.get("is_ext_shared") or raw.get("is_pending_ext_shared")


def test_a_failed_lookup_drops_an_earlier_org_shared_reading():
    from kiro_crew.slack.code_channels import recognition
    from kiro_crew.slack.code_channels.models import CodeChannelApiError

    audience.note_channel_info(parse_channel_info(CHANNEL, _ORG_ONLY))
    assert audience.channel_shared(CHANNEL) is False

    class _Failing:
        async def channel_info(self, channel_id):
            raise CodeChannelApiError("conversations.info", "ratelimited")

    asyncio.run(recognition.classify_channel(_Failing(), CHANNEL, "U0BOT"))
    assert "not freshly on record" in cce._channel_state_refusal(_binding())


@pytest.mark.parametrize(
    ("room", "private", "why"),
    [
        (ROOM_PRIVATE, True, ""),
        (ROOM_PUBLIC, False, "public channels are off"),
    ],
    ids=["org-private", "org-public-opt-in-off"],
)
def test_an_org_shared_conductor_thread_is_judged_as_its_room(room, private, why):
    audience.note_channel_info(parse_channel_info(CHANNEL, {**_ORG_ONLY, "is_private": private}))
    got = cce._channel_state_refusal(_binding(thread=True, room=room))
    assert got == "" if not why else why in got
