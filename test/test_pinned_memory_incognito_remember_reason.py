"""remember_and_pin refused for the chat's mode says nothing was saved, not that pins are locked.

An incognito chat may list, pin and unpin existing memories and saves none
(``pinned_memory`` module docstring, the system spec's pinned-memory tool entry). The
route refuses remember_and_pin there with ``restricted_session``, the code it also
gives a temporary chat for every op and a chat whose mode turned stricter before the
save. The tool must not answer that save with "Pinned memory cannot be changed in this
session mode.": an incognito chat pins and unpins in the next call, so an agent told
that would stop pinning in a chat where pins work. What is saved and pinned stays as
the route left it: nothing.
"""

from __future__ import annotations

import pytest
from test_pinned_memory import _KEY, _fact, _route_call, _semantic_count, world  # noqa: F401

from kiro_crew import mcp_core
from kiro_crew import pinned_memory as pm
from kiro_crew.mcp_tools import learn

_SAVES_NONE = "Nothing saved or pinned: this chat's session mode saves no new memories."
_PINS_LOCKED = "Pinned memory cannot be changed in this session mode."


def _tool(world, monkeypatch, args, **mode):  # noqa: F811
    """The real ``pinned_memory`` tool, its gateway calls answered by the real route."""
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda refusal: (_KEY, None))
    monkeypatch.setattr(mcp_core, "_vet_memory_writes_governance", lambda sk, tool="": None)
    posted: list[str] = []

    def _post(path, body, session_key=""):
        posted.append(path)
        assert path == "/api/pinned-memory", path
        return _route_call(world, monkeypatch, body, **mode)

    monkeypatch.setattr(mcp_core, "_post", _post)
    return learn.pinned_memory("pinned_memory", args), posted


def _episode_count(store) -> int:
    return store.db.execute("SELECT count(*) FROM episodic_memories").fetchone()[0]


def test_an_incognito_chat_is_told_it_saves_none_and_still_pins(world, monkeypatch):  # noqa: F811
    store = world.store("")
    _fact(store)
    facts, episodes = _semantic_count(store), _episode_count(store)
    long_rule = "x" * (learn._lesson_rule_max() + 1)
    for kind, content in (
        ("fact", "The host is s2 here."),
        ("episode", "The deploy ran on s2."),
        ("directive", "Reply in Chinese."),
        # Longer than a lesson holds: saved as a fact instead, so the fact path answers.
        ("directive", long_rule),
    ):
        args = {"op": "remember_and_pin", "kind": kind, "content": content}
        answer, posted = _tool(world, monkeypatch, args, restricted=True)
        assert answer == _SAVES_NONE, (kind, answer)
        # Only the route's check ran: no lesson write was asked for.
        assert posted == ["/api/pinned-memory"], kind
    assert (_semantic_count(store), _episode_count(store)) == (facts, episodes)
    assert pm.load(_KEY).pins == ()
    # The same incognito chat pins and unpins an existing memory right after.
    pin = {"op": "pin", "kind": "fact", "id": "user.target"}
    assert _tool(world, monkeypatch, pin, restricted=True)[0] == "Pinned fact user.target."
    unpin = {"op": "unpin", "kind": "fact", "id": "user.target"}
    assert _tool(world, monkeypatch, unpin, restricted=True)[0] == "Unpinned."


def test_a_temporary_chat_is_told_it_saves_none_and_its_pin_answers_stay(
    world,  # noqa: F811
    monkeypatch,
):
    store = world.store("")
    _fact(store)
    facts = _semantic_count(store)
    temporary = {"blocks_reads": True, "restricted": True}
    remember = {"op": "remember_and_pin", "kind": "fact", "content": "The host is s2 here."}
    assert _tool(world, monkeypatch, remember, **temporary)[0] == _SAVES_NONE
    for args in (
        {"op": "list"},
        {"op": "pin", "kind": "fact", "id": "user.target"},
        {"op": "unpin", "kind": "fact", "id": "user.target"},
    ):
        assert _tool(world, monkeypatch, args, **temporary)[0] == _PINS_LOCKED, args
    assert _semantic_count(store) == facts and pm.load(_KEY).pins == ()


def test_a_chat_turned_incognito_before_the_save_is_told_it_saves_none(
    world,  # noqa: F811
    monkeypatch,
):
    from kiro_crew.dashboard.handlers import pinned_memory as route

    store = world.store("")
    facts = _semantic_count(store)

    def _room_then_incognito(binding, current, kind):
        # The last check before the save; the chat turns incognito right after it, so the
        # route's ``still_bound`` re-check refuses the write.
        world.live = ("incognito", False)
        return True

    monkeypatch.setattr(route, "_room_for_one_more", _room_then_incognito)
    remember = {"op": "remember_and_pin", "kind": "fact", "content": "The host is s2 here."}
    assert _tool(world, monkeypatch, remember)[0] == _SAVES_NONE
    assert _semantic_count(store) == facts and pm.load(_KEY).pins == ()


@pytest.mark.parametrize("refused", ["off", "channel_chat"])
def test_a_refused_long_directive_is_not_told_it_was_saved_as_a_fact(
    world,  # noqa: F811
    monkeypatch,
    refused,
):
    # Longer than a lesson holds, so the fact path answers; these refusals' texts
    # begin "Pinned memory ...", which once read as that save.
    store = world.store("")
    facts = _semantic_count(store)
    if refused == "off":
        monkeypatch.setattr(pm, "configured_mode", lambda: pm.MODE_OFF)
    else:
        world.log.meta[_KEY]["channel_origin"] = True
    long_rule = "x" * (learn._lesson_rule_max() + 1)
    args = {"op": "remember_and_pin", "kind": "directive", "content": long_rule}
    answer, posted = _tool(world, monkeypatch, args)
    assert answer == learn._PIN_REFUSALS[refused], answer
    assert posted == ["/api/pinned-memory"]
    assert _semantic_count(store) == facts and pm.load(_KEY).pins == ()
