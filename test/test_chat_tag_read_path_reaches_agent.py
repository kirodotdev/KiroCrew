"""chat_tag must not send an agent to a tag list its own result never carries.

The applier's text, which lists the tags, lands only on the dashboard's tool row
(``dashboard/chat_turn/tool_results.py``), so the texts must name the ``[BOARD]`` line.
"""

from __future__ import annotations

import re

import pytest

from kiro_crew import session_directive
from kiro_crew.config import paths
from kiro_crew.dashboard import chat_tag_grants, token_secret
from kiro_crew.dashboard.session_directive_apply import apply_session_directive
from kiro_crew.mcp_tools import control
from kiro_crew.mcp_tools.control_parts.schemas import schemas

#: What tells the agent that its own result carries the session's tags.
_RESULT_LISTS_TAGS = re.compile(
    r"result reports the session's resulting tag|how you READ your own current tags",
    re.IGNORECASE,
)

_VOCAB = [
    {"id": "review", "name": "Review", "status": True},
    {"id": "done", "name": "Done", "status": True},
    {"id": "urgent", "name": "Urgent", "agent": "add-only"},
]


class _Slot:
    def __init__(self, tags):
        self.key = "dashboard:test-slot"
        self.tags = list(tags)
        self.tags_revision = "r0"


class _State:
    def __init__(self, tags):
        self._tags = tags
        self._tags_authoritative = True
        self._slots: dict = {}

    def push_slots_update(self):
        pass


@pytest.fixture
def grants_home(monkeypatch, tmp_path):
    """A throwaway crew home whose grants store holds review, done and urgent."""
    monkeypatch.setattr(token_secret, "_get_secret", lambda: b"test-signing-key")
    home = tmp_path / "crew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setattr(paths, "_resolved_home", None, raising=False)
    for name, value in (
        ("_cache", None),
        ("_degraded", None),
        ("_quarantined_this_boot", False),
        ("_quarantine_repaired", False),
    ):
        monkeypatch.setattr(chat_tag_grants, name, value)
    chat_tag_grants.seed_default_grants([])
    chat_tag_grants.mint_grant("review", policy="add-remove", status=True)
    chat_tag_grants.mint_grant("done", policy="add-remove", status=True)
    chat_tag_grants.mint_grant("urgent", policy="add-only", status=False)
    chat_tag_grants.refresh_cache()

    async def _save(state, slot, force=False, expected_history_key=None):
        return True

    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.save_slot_off_loop", _save)
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils.slot_history_key", lambda slot: slot.key)


def _description() -> str:
    return next(s for s in schemas() if s["name"] == "chat_tag")["description"]


@pytest.mark.asyncio
async def test_the_read_call_does_not_promise_tags_its_result_lacks(grants_home) -> None:
    slot = _Slot(["review", "urgent"])
    # A call that only reads: "a no-op add of a tag already present".
    args = {"add": ["urgent"]}
    agent_reads = session_directive.strip_marker(control.chat_tag("chat_tag", dict(args)))
    applied = await apply_session_directive(
        _State(_VOCAB), slot, slot.key, "chat_tag", args, producer_is_user_facing=True
    )
    # The applier knows the tags; its text goes to the dashboard row only.
    assert applied == "No change. This session currently carries: Review, Urgent."
    assert "Review" not in agent_reads
    told = [
        where
        for where, text in (("description", _description()), ("result", agent_reads))
        if _RESULT_LISTS_TAGS.search(text)
    ]
    assert not told, (
        f"the {' and '.join(told)} tell the agent its result lists the session's tags, "
        f"but the result it reads lists none: {agent_reads[:240]!r}"
    )
    assert "[BOARD]" in _description(), "the description must name where the tags are"
    assert "[BOARD]" in agent_reads, "the reply must name where the tags are"


@pytest.mark.asyncio
async def test_a_set_state_result_does_not_promise_tags_it_does_not_carry(grants_home) -> None:
    slot = _Slot(["review"])
    args = {"set_state": "done"}
    agent_reads = session_directive.strip_marker(control.chat_tag("chat_tag", dict(args)))
    applied = await apply_session_directive(
        _State(_VOCAB), slot, slot.key, "chat_tag", args, producer_is_user_facing=True
    )
    assert applied == "Board tags updated. This session now carries: Done."
    assert "Done." not in agent_reads
    assert not _RESULT_LISTS_TAGS.search(agent_reads), agent_reads[:240]


@pytest.mark.parametrize(
    ("tool", "args", "claim"),
    [
        ("chat_rename", {"title": "Audit"}, "result reports the title"),
        (
            "suggest_followup",
            {"items": [{"title": "t", "description": "d", "prompt": "p"}]},
            "tool result tells you",
        ),
    ],
)
def test_sibling_directive_texts_do_not_promise_an_outcome_in_the_result(tool, args, claim) -> None:
    """The same cause: their outcomes also reach only the dashboard row."""
    description = next(s for s in schemas() if s["name"] == tool)["description"]
    agent_reads = session_directive.strip_marker(getattr(control, tool)(tool, dict(args)))
    assert claim not in description
    assert claim not in agent_reads
