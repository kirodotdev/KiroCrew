"""The per-key ending fence can also turn a person's send away (``refuse_sends``).

``SessionManager.ending_key(key, refuse_sends=<code>)`` is the same fence the cron reaper
and ``cancel()`` hold: every claim and cold start under the key is held at
``get_or_create``'s door until it lifts. With a code it also answers
``SessionManager.send_refusal(key)`` with that code while it holds, which the chat send
route reads to refuse a send (the chat-launch resume holds it from its new chat's mint to
the create's end, app-kit-platform.md section 44). The code goes with the fence.
"""

from __future__ import annotations

import pytest
from session_helpers import (  # noqa: F401 -- the fixture is requested by name
    _mock_provider_factory,
    cfg_fixture,
)

from kiro_crew.session import SessionManager


def _fenced(mgr: SessionManager, key: str) -> bool:
    """Whether *key*'s ending fence is up, read from the allocation state itself."""
    return key in mgr._allocation_boundary().state.ending_keys


@pytest.mark.asyncio
async def test_a_fence_that_refuses_sends_says_so_only_while_it_holds(cfg):
    mgr = SessionManager(cfg, provider_factory=_mock_provider_factory())
    with mgr.ending_key("k1"):
        assert _fenced(mgr, "k1") and mgr.send_refusal("k1") == ""
    with mgr.ending_key("k1", refuse_sends="resume_in_progress"):
        # The same fence, holding claims as ever, and saying why a send is refused.
        assert _fenced(mgr, "k1")
        assert mgr.send_refusal("k1") == "resume_in_progress"
        assert mgr.send_refusal("k2") == ""
    assert not _fenced(mgr, "k1") and mgr.send_refusal("k1") == ""
