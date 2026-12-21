"""A channel Bot's session never joins a dashboard chat's process.

A Slack, Discord or Feishu thread runs under that channel's own approval
defaults and sign-in, and KAS keeps its sign-in, environment and sandbox per
process. So a channel thread keeps a process of its own (``SHAREABLE_ORIGINS``),
whatever else would let it share, rather than putting two sets of defaults on one
process where one could answer for the other.
"""

from __future__ import annotations

import pytest

from kiro_crew.acp.chat_runtime_sharing_fabric import (
    SHAREABLE_ORIGINS,
    chat_sharing_ineligible_reason,
    eligible_for_chat_sharing,
)
from kiro_crew.acp.types import ACP_BACKEND_KAS

#: The head's sharing rules are the runtime fabric's; main's preview answer is
#: pinned by main's own copy of these tests (Guard 3).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_SHAREABLE = dict(
    memory_mode="persistent",
    sharing_enabled=True,
    backend=ACP_BACKEND_KAS,
    kas_engine_ready=True,
    harness_enabled=True,
)


@pytest.mark.parametrize(
    "key",
    [
        "slack:kirocrew:group:C1:1700000000.000100",
        "slack:kirocrew:direct:U1",
        "1700000000.000100",
        "discord:kirocrew:direct:u1",
        "feishu:kirocrew:direct:o1",
    ],
    ids=["slack-thread", "slack-dm", "slack-bare-thread", "discord", "feishu"],
)
@pytest.mark.parametrize("member_context", [False, True], ids=["plain", "bot"])
def test_a_channel_thread_keeps_a_process_of_its_own(key, member_context):
    args = {**_SHAREABLE, "session_key": key, "member_context": member_context}
    if member_context:
        args["member_scope_known"] = True
    assert not eligible_for_chat_sharing(**args)
    assert chat_sharing_ineligible_reason(**args) == "origin_not_dashboard"


def test_no_channel_origin_shares():
    from kiro_crew.messaging.link import CHANNEL_SESSION_NAMESPACES

    assert not SHAREABLE_ORIGINS & set(CHANNEL_SESSION_NAMESPACES)
    assert SHAREABLE_ORIGINS == frozenset(
        {"dashboard", "cron", "other", "consolidation", "workflow_pool", "workflow"}
    )
