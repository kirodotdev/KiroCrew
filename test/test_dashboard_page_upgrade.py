"""The upgrade note: a Bot is told once per page version which fields go stale."""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew.dashboard import goal_reminder, page_upgrade

#: The shape of a Bot page seen on a pod before refresh scripts: PRs, CI and a
#: headline all written by hand, one field already bound to a fold.
STALE_PAGE: dict[str, Any] = {
    "model": {
        "types": {
            "open_prs": {"type": "array", "source": {"agentic": True}},
            "ci_status": {"type": "text", "source": {"agentic": True}},
            "headline": {"type": "text", "source": {"agentic": True}},
            "workers": {"type": "array", "source": {"fold": "workers", "path": "items"}},
        }
    }
}


@pytest.fixture
def page(monkeypatch, tmp_path):
    """The page in force, switchable per test; the book lives in tmp_path."""
    current: dict[str, Any] = {"version": 4, "package": STALE_PAGE}
    monkeypatch.setattr(
        page_upgrade, "_page_in_force", lambda _slug: (current["version"], current["package"])
    )
    monkeypatch.setattr(page_upgrade, "_book_path", lambda: tmp_path / page_upgrade.BOOK_NAME)
    return current


def test_a_stale_page_gets_one_note_naming_each_field_and_its_fix(page) -> None:
    note, version = page_upgrade.note_for("ada-bot")
    assert version == 4
    assert "ci_status (add a refresh script)" in note
    assert 'open_prs (bind {"fold": "work", "path": "items"})' in note
    assert "headline" not in note and "workers" not in note
    assert "dashboard_rollback" in note and "one new page version" in note
    page_upgrade.mark_noted("ada-bot", version)
    # The same version is not noted again.
    assert page_upgrade.note_for("ada-bot") == ("", 4)


def test_a_new_version_is_read_again_and_a_fixed_page_carries_no_note(page) -> None:
    page_upgrade.mark_noted("ada-bot", 4)
    page["version"] = 5
    page["package"] = {
        "model": {
            "types": {
                "open_prs": {"type": "array", "source": {"fold": "work", "path": "items"}},
                "ci_status": {"type": "object", "source": {"fold": "custom", "path": "latest.ci"}},
            }
        }
    }
    assert page_upgrade.note_for("ada-bot") == ("", 5)


def test_the_noted_version_is_kept_on_disk_across_a_restart(page, tmp_path) -> None:
    page_upgrade.mark_noted("ada-bot", 4)
    assert (tmp_path / page_upgrade.BOOK_NAME).is_file()
    # A restarted gateway starts with nothing in memory and reads the book from disk.
    assert page_upgrade._read_book() == {"ada-bot": 4}
    assert page_upgrade.note_for("ada-bot") == ("", 4)


def test_a_deleted_bots_noted_version_is_forgotten(page) -> None:
    page_upgrade.mark_noted("ada-bot", 4)
    page_upgrade.mark_noted("bea-bot", 2)
    page_upgrade.forget("ada-bot")
    assert page_upgrade._read_book() == {"bea-bot": 2}
    assert page_upgrade.note_for("ada-bot")[0]  # a Bot re-made under the slug is told


def test_a_rewrite_for_one_bot_keeps_another_bots_broken_row(page, tmp_path) -> None:
    import json

    (tmp_path / page_upgrade.BOOK_NAME).write_text(
        json.dumps({"ada-bot": 4, "zed-bot": "four"}), encoding="utf-8"
    )
    page_upgrade.mark_noted("bea-bot", 2)
    page_upgrade.forget("ada-bot")
    assert page_upgrade._read_book() == {"bea-bot": 2, "zed-bot": "four"}


def test_a_count_field_is_never_told_to_bind_a_list(page) -> None:
    page["package"] = {
        "model": {
            "types": {
                "workerCount": {"type": "number", "source": {"agentic": True}},
                "prCount": {"type": "number", "source": {"agentic": True}},
            }
        }
    }
    note, _version = page_upgrade.note_for("ada-bot")
    assert 'workerCount (bind {"fold": "workers", "path": "total"})' in note
    # The work fold has no count: the fold is named, and no list path is offered.
    assert "prCount (bind a work path of its type; see dashboard_types)" in note
    assert '"path": "items"' not in note


def test_a_template_page_carries_no_note(page) -> None:
    page["package"] = None
    assert page_upgrade.note_for("ada-bot")[0] == ""


def test_the_note_is_work_for_the_heartbeat_wake() -> None:
    rec = {"goals": [{"id": "g1", "text": "Keep CI green"}], "key_results": [], "schedules": {}}
    prompt = goal_reminder.heartbeat_prompt(
        rec, has_session_tools=False, upgrade="[Dashboard upgrade] x"
    )
    assert prompt.index("[Dashboard upgrade] x") < prompt.index("call nothing_to_do at once")
    assert "[Dashboard upgrade]" not in goal_reminder.heartbeat_prompt(rec, has_session_tools=False)


def test_an_unreadable_page_or_a_template_page_carries_no_note(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    from kiro_crew.dashboard_templates import instance as instance_store

    monkeypatch.setattr(page_upgrade, "_book_path", lambda: tmp_path / page_upgrade.BOOK_NAME)

    def unreadable(_slug):
        raise instance_store.InstanceError("instance.json is not an object")

    monkeypatch.setattr(instance_store, "read", unreadable)
    assert page_upgrade.note_for("ada") == ("", 0)
    record = SimpleNamespace(instance_version=3)
    monkeypatch.setattr(instance_store, "read", lambda _slug: record)
    monkeypatch.setattr(instance_store, "pinned_package", lambda _record: None)
    assert page_upgrade._page_in_force("ada") == (3, None)  # a template page
    pinned = SimpleNamespace(content="{not a package")
    monkeypatch.setattr(instance_store, "pinned_package", lambda _record: pinned)
    assert page_upgrade._page_in_force("ada") == (3, None)  # a pin that does not parse


def test_a_note_that_cannot_be_recorded_raises_nothing(monkeypatch, tmp_path) -> None:
    folder = tmp_path / "book-is-a-folder"
    folder.mkdir()
    monkeypatch.setattr(page_upgrade, "_book_path", lambda: folder)
    page_upgrade.mark_noted("ada", 4)  # logged, not raised


# ── The book: one writer at a time across processes, and an unreadable one is not empty ──


def _mp_mark(prefix: str, n: int, drop: bool) -> None:
    for i in range(n):
        page_upgrade.mark_noted(f"{prefix}-{i}", i + 1)
        if drop:
            page_upgrade.forget(f"{prefix}-{i}")


@pytest.mark.skipif(__import__("os").name == "nt", reason="fork and flock are POSIX")
def test_two_processes_writing_the_book_lose_no_row(page) -> None:
    import multiprocessing

    # Fork carries the fixture's book path into both children.
    ctx = multiprocessing.get_context("fork")
    n = 120
    marker = ctx.Process(target=_mp_mark, args=("a", n, False))
    dropper = ctx.Process(target=_mp_mark, args=("b", n, True))
    marker.start()
    dropper.start()
    for child in (marker, dropper):
        child.join(timeout=120)
        if child.is_alive():  # stopped by its own pid, never left running
            child.terminate()
            child.join(timeout=10)
    assert marker.exitcode == 0 and dropper.exitcode == 0
    book = page_upgrade._read_book()
    assert sorted(book) == sorted(f"a-{i}" for i in range(n))


@pytest.mark.parametrize(
    "body",
    ["{not json", "[1, 2]", ""],
    ids=["invalid-json", "not-an-object", "empty-file"],
)
def test_an_unreadable_book_skips_the_hint_and_is_left_alone(page, tmp_path, caplog, body) -> None:
    book = tmp_path / page_upgrade.BOOK_NAME
    book.write_text(body, encoding="utf-8")
    with caplog.at_level("WARNING", logger=page_upgrade.__name__):
        assert page_upgrade.note_for("ada-bot") == ("", 4)
        assert page_upgrade.note_for("ada-bot") == ("", 4)  # said once
    said = [
        r
        for r in caplog.records
        if r.name == page_upgrade.__name__ and "not readable" in r.getMessage()
    ]
    assert len(said) == 1
    page_upgrade.mark_noted("ada-bot", 4)
    page_upgrade.forget("bea-bot")
    assert book.read_text(encoding="utf-8") == body


@pytest.mark.skipif(
    __import__("os").name == "nt" or __import__("os").geteuid() == 0,
    reason="POSIX permissions, and root reads any file",
)
def test_a_book_that_cannot_be_read_skips_the_hint(page, tmp_path) -> None:
    book = tmp_path / page_upgrade.BOOK_NAME
    book.write_text('{"bea-bot": 2}', encoding="utf-8")
    book.chmod(0)
    try:
        assert page_upgrade.note_for("ada-bot") == ("", 4)
    finally:
        book.chmod(0o600)
    assert book.read_text(encoding="utf-8") == '{"bea-bot": 2}'
