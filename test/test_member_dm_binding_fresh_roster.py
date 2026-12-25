"""A Bot's stored identity is read from the config file, never from a snapshot of it.

``kirocrew agent create`` writes the config in its own process, so for up to one watcher
poll the gateway's snapshot lacks the new Bot. A thread opened in that gap is bound for
good: a binding written without the Bot's ``member_id`` never reads back.
"""

from __future__ import annotations

import pytest

from kiro_crew import members
from kiro_crew.config import live
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

SLUG = "scout-3f2a9c1e"


@pytest.mark.parametrize("fabric", ["0", "1"], ids=["off", "on"])
def test_a_bot_the_snapshot_lacks_is_bound_and_filed_under_its_own_id(monkeypatch, fabric):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", fabric)
    stale = KiroCrewConfig.load()
    created = KiroCrewConfig.load()
    created.agents["Scout"] = KiroCrewAgentConfig(member_id=SLUG)
    created.save()
    monkeypatch.setattr(live, "snapshot", lambda: stale)

    slot = members.member_slot_key(SLUG)
    members.write_dm_binding(SLUG, member="Scout", slot_key=slot)

    bound = members.read_dm_binding(SLUG)
    assert bound is not None and (bound["member_id"], bound["slot_key"]) == (SLUG, slot)
    assert members.member_slug("Scout") == SLUG
