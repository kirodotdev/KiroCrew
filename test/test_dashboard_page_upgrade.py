"""The upgrade hint: a Bot is told once per page version which hand-written fields go
stale and could be fed, and it only asks its owner."""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.dashboard import page_upgrade
from kiro_crew.dashboard.handlers.member_dashboard_fields import package_manifest


def _page(types: dict[str, Any]) -> Any:
    return package_manifest({"model": {"types": types}})


#: A page from before refresh scripts: PRs and CI written by hand, a headline that is
#: the Bot's own verdict, one field already bound to a fold, one that never goes stale.
STALE = _page(
    {
        "open_prs": {"type": "array", "source": {"agentic": True}},
        "ci_status": {"type": "text", "source": {"agentic": True}},
        "headline": {"type": "text", "source": {"agentic": True}},
        "workers": {"type": "array", "source": {"fold": "workers", "path": "items"}},
        "deploys": {"type": "text", "source": {"agentic": True}, "stale_after_s": 0},
    }
)


@pytest.fixture
def page(_floor_monkeypatch, tmp_path):
    """The page in force, switchable per test; the book lives in tmp_path."""
    current: dict[str, Any] = {"version": 4, "manifest": STALE}
    _floor_monkeypatch.setattr(
        page_upgrade, "_page_in_force", lambda _slug: (current["version"], current["manifest"])
    )
    _floor_monkeypatch.setattr(page_upgrade, "_book_path", lambda: tmp_path / "book.json")
    return current


def test_a_stale_page_is_noted_once_with_each_field_and_what_could_feed_it(page) -> None:
    note, version = page_upgrade.note_for("ada-bot")
    assert version == 4
    assert "ci_status (a refresh script)" in note and "open_prs (bind the work fold)" in note
    # A verdict, a bound field and a field that never goes stale are not named.
    assert "headline" not in note and "workers" not in note and "deploys" not in note
    # A question to the owner, never a change made now.
    assert "Leave the page as it is" in note and "ask your owner once" in note
    assert "Only after they say yes" in note and "dashboard_rollback" in note
    page_upgrade.mark_noted("ada-bot", version)
    assert page_upgrade.note_for("ada-bot") == ("", 4)


def test_a_new_version_is_read_again_and_a_fed_page_carries_no_note(page) -> None:
    page_upgrade.mark_noted("ada-bot", 4)
    page["version"] = 5
    assert page_upgrade.note_for("ada-bot")[0]
    page["manifest"] = _page(
        {"open_prs": {"type": "array", "source": {"fold": "work", "path": "items"}}}
    )
    assert page_upgrade.note_for("ada-bot") == ("", 5)


def test_an_unreadable_book_gives_no_hint_and_is_left_as_it_is(page, tmp_path) -> None:
    """Not "nothing noted": read as empty, the hint would repeat on every Heartbeat."""
    book = tmp_path / "book.json"
    book.write_text("{not json", encoding="utf-8")
    assert page_upgrade.note_for("ada-bot") == ("", 4)
    page_upgrade.mark_noted("ada-bot", 4)
    assert book.read_text(encoding="utf-8") == "{not json"


def test_no_page_an_lts_build_or_an_unreachable_book_gives_no_hint(
    page, _floor_monkeypatch
) -> None:
    """Never a raise into the Heartbeat: the hint is optional, the wake is not."""
    from kiro_crew import dashboard_agentic

    def broken(*_a: Any) -> Any:
        raise OSError("damaged")

    _floor_monkeypatch.setattr(page_upgrade, "_book_path", broken)
    assert page_upgrade.note_for("ada-bot") == ("", 4)
    page_upgrade.mark_noted("ada-bot", 4)  # logged, never raised
    page["manifest"] = None
    assert page_upgrade.note_for("ada-bot") == ("", 4)
    _floor_monkeypatch.setattr(page_upgrade, "_page_in_force", broken)
    assert page_upgrade.note_for("ada-bot") == ("", 0)
    _floor_monkeypatch.setattr(dashboard_agentic, "stale_fields_enabled", lambda: False)
    assert page_upgrade.note_for("ada-bot") == ("", 0)


def test_a_bots_delete_drops_its_row_and_keeps_the_others(page) -> None:
    page_upgrade.mark_noted("ada-bot", 4)
    page_upgrade.mark_noted("bo-bot", 2)
    page_upgrade.forget("ada-bot")
    assert page_upgrade._read_book_strict() == {"bo-bot": 2}
    assert page_upgrade.note_for("ada-bot")[0]
    # Beside the panel records, under a name no slug can take (none starts with "_").
    assert page_upgrade.BOOK_NAME.startswith("_")


@pytest.mark.parametrize(
    "found,now,expected",
    [(5, 5, (5, STALE)), (5, 6, (0, None)), (0, 0, (0, None)), (None, 1, (0, None))],
)
def test_the_page_is_one_adopted_version_that_did_not_move_during_the_read(
    _floor_monkeypatch, found: Any, now: int, expected: Any
) -> None:
    """A page that changed mid-read is read whole next time; a default page never
    adopted (version 0) has no version a rollback could return to."""
    from types import SimpleNamespace

    from kiro_crew import dashboard_agentic
    from kiro_crew.dashboard_templates import instance as instance_store

    record = SimpleNamespace(instance_version=found)
    result = None if found is None else (record, STALE)
    _floor_monkeypatch.setattr(dashboard_agentic, "page_in_force", lambda _s: result)
    now_record = SimpleNamespace(instance_version=now)
    _floor_monkeypatch.setattr(instance_store, "read", lambda _s: now_record)
    assert page_upgrade._page_in_force("ada-bot") == expected


def test_a_book_that_cannot_be_written_does_not_repeat_the_question(
    page, _floor_monkeypatch
) -> None:
    from kiro_crew import atomic_write

    def refused(*_a: Any, **_k: Any) -> None:
        raise PermissionError("read-only directory")

    _floor_monkeypatch.setattr(atomic_write, "atomic_write", refused)
    assert page_upgrade.note_for("ada-bot")[0]
    page_upgrade.mark_noted("ada-bot", 4)
    assert page_upgrade.note_for("ada-bot") == ("", 4)


@pytest.mark.parametrize(
    "whole,narrowed,has",
    [
        (False, frozenset(), True),
        (True, frozenset(), False),
        (False, frozenset({("kirocrew-panel", "panel_publish")}), False),
        (False, frozenset({("kirocrew-core", "learn_add")}), True),
    ],
)
def test_the_page_tools_follow_the_panel_mount_of_the_bots_own_chat(
    _floor_monkeypatch, whole: bool, narrowed: Any, has: bool
) -> None:
    """The gateway mounts the panel on each member session unless the operator
    switched it off for that agent, whole or one tool."""
    from types import SimpleNamespace

    from kiro_crew import member_mate_tools
    from kiro_crew.acp import session_mcp
    from kiro_crew.config import loader

    cfg = SimpleNamespace(agents={"ada": SimpleNamespace(kiro_agent="ada")})
    _floor_monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda _c: cfg))
    _floor_monkeypatch.setattr(session_mcp, "session_mcp_server_is_disabled", lambda *_a: whole)
    _floor_monkeypatch.setattr(session_mcp, "session_mcp_disabled_tools", lambda *_a: narrowed)
    assert member_mate_tools.member_has_page_tools("ada") is has
    assert member_mate_tools.member_has_page_tools("nobody") is False
