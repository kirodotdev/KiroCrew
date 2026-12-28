"""A lesson the pinned block sends whole is not ranked again after the same compaction.

Pinned memory goes first and whole; the ranked lessons block after it leaves out the
lessons it sent, by key, so the budget goes to the next lesson. A pin the size guard
left out is not sent, so it can still come back through the ranked block.
"""

from __future__ import annotations

import pytest
from test_pinned_memory import _KEY, _pin_now, world  # noqa: F401  (fixture)

from kiro_crew import pinned_memory as pm
from kiro_crew.context_assembly import store_admission
from kiro_crew.context_assembly import turn as turn_mod

_ALPHA = "Always run the alpha checks before a deploy"
_BRAVO = "Bravo builds need the bravo flag set"


def _lesson(store, text: str) -> str:
    return store.write_lesson(text, "knowledge", "", "user_explicit", None, None, None).key


def _ranked(store, **kwargs) -> str:
    return store.get_lessons_context("alpha deploy", background=True, **kwargs)


def test_a_pinned_rule_sent_whole_appears_once(world):  # noqa: F811
    store = world.store("")
    alpha = _lesson(store, _ALPHA)
    _lesson(store, _BRAVO)
    _pin_now(world, "directive", alpha)

    block, sent = pm.compaction_send(_KEY)

    assert sent == frozenset({alpha})
    ranked = _ranked(store, exclude_keys=sent)
    assert (block + ranked).count(_ALPHA) == 1
    assert _BRAVO in ranked


def test_the_freed_budget_admits_the_next_rule(world):  # noqa: F811
    store = world.store("")
    alpha = _lesson(store, _ALPHA)
    _lesson(store, _BRAVO)
    whole = _ranked(store)
    assert _ALPHA in whole and _BRAVO in whole
    # Too little room for both rules and the omission line.
    room = len(whole) - 20

    assert _BRAVO not in _ranked(store, directive_budget=room)
    freed = _ranked(store, directive_budget=room, exclude_keys=frozenset({alpha}))
    assert _BRAVO in freed and _ALPHA not in freed


def test_a_pin_left_out_by_the_size_guard_stays_in_the_ranked_block(
    world, monkeypatch  # noqa: F811
):
    store = world.store("")
    alpha = _lesson(store, _ALPHA)
    _pin_now(world, "directive", alpha)
    monkeypatch.setattr(pm, "HARD_CHARS", 5)

    block, sent = pm.compaction_send(_KEY)

    assert sent == frozenset()
    assert _ALPHA not in block
    assert _ALPHA in _ranked(store, exclude_keys=sent)


def test_a_pinned_fact_frees_nothing_in_the_lessons_block(world):  # noqa: F811
    store = world.store("")
    assert store.set_semantic("user.target", "staging-2", 1.0, "user_explicit") is None
    _pin_now(world, "fact", "user.target")

    block, sent = pm.compaction_send(_KEY)

    assert "staging-2" in block and sent == frozenset()


@pytest.mark.parametrize("pinned", [True, False], ids=["pinned", "no-pins"])
def test_the_post_compaction_lessons_get_exactly_the_sent_keys(
    world, monkeypatch, pinned  # noqa: F811
):
    store = world.store("")
    alpha = _lesson(store, _ALPHA)
    if pinned:
        _pin_now(world, "directive", alpha)
    seen: list[frozenset[str]] = []

    def _capture(*args, exclude_keys=frozenset(), **kwargs):
        seen.append(exclude_keys)
        return ""

    monkeypatch.setattr(store_admission, "compaction_lessons_block", _capture)
    monkeypatch.setattr(store_admission, "compaction_preferences_block", lambda *a, **k: "")

    turn_mod.lessons_parts(
        None,
        session_key=_KEY,
        project=None,
        private_owner=False,
        blocks_reads=False,
        context_groups=None,
        workspace=None,
        memory_store=None,
        model_window=None,
        essentials="",
        query_text="alpha",
        held="",
    )

    assert seen == [frozenset({alpha}) if pinned else frozenset()]


@pytest.mark.parametrize("path", ["member", "vector"])
def test_the_real_renderer_drops_the_sent_keys_on_both_vector_paths(world, path):  # noqa: F811
    from types import SimpleNamespace

    from kiro_crew import context as ctx

    store = world.store("")
    alpha = _lesson(store, _ALPHA)
    _lesson(store, _BRAVO)
    member = store if path == "member" else None
    memory = None if path == "member" else SimpleNamespace(vector_store=store)

    def _render(keys: frozenset[str]) -> str:
        renderer = store_admission._lessons_renderer(
            None,
            memory=memory,
            member_vectors=member,
            activity_ranked=False,
            workspace=None,
            memory_store="",
            project=None,
            caps=ctx._resolve_caps(None),
            query_text="alpha deploy",
            exclude_keys=keys,
        )
        return renderer(100_000)

    assert _ALPHA in _render(frozenset())
    out = _render(frozenset({alpha}))
    assert _ALPHA not in out and _BRAVO in out


def test_a_recall_child_gets_the_sent_keys():
    from kiro_crew.recall_pool import lessons_args

    args = lessons_args(
        None,
        "q",
        0,
        None,
        None,
        True,
        0,
        0,
        0,
        "off",
        "off",
        "off",
        "off",
        frozenset({"lesson.b", "lesson.a"}),
    )
    assert args["exclude_keys"] == ["lesson.a", "lesson.b"]
    assert lessons_args(None, "q", 0, None, None, True, 0, 0, 0)["exclude_keys"] == []
