"""Which file a carried change is, and what two runs' changes to it amount to.

Regenerate keeps the files every run changed. Two runs' records are one file by the
file capture found on disk (``file_key``), not by how the path was spelled, and two
empty sides mean "nothing changed" only when the file was read at the turn's end.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlencode

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from dashboard_owner_helpers import as_owner
from file_change_snapshots_helpers import short_tmp_dir_fixture  # noqa: F401
from redaction_structured_cases import github_classic
from test_file_snapshot_store_capture import (  # noqa: F401
    _create_event,
    _diff,
    _flush,
    _recorded,
    _text,
    _turn,
    store,
)
from test_session_files import local_session, mock_sel  # noqa: F401

from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.dashboard import session_files, token_secret
from kiro_crew.dashboard.chat_turn.file_changes import carried_file_changes
from kiro_crew.dashboard.chat_utils_display import _redact_meta
from kiro_crew.dashboard.file_diff import blob_store, engine
from kiro_crew.dashboard.file_diff import handlers as routes
from kiro_crew.dashboard.handlers import files as files_mod

_MB = 1024 * 1024
#: Absolute on the machine that runs the test: a drive-less "/w" is not one on Windows.
_ROOT = os.path.abspath(os.sep + "w")
_TOKEN = github_classic(seed=71)  # a path holding it is stored redacted
_OTHER_TOKEN = github_classic(seed=72)


def _row(*changes: dict, ts: str = "2026-01-01T00:00:01") -> dict:
    return {"role": "assistant", "ts": ts, "meta": {"file_changes": list(changes)}}


def _carried(first: dict, last: dict) -> list[dict]:
    return carried_file_changes([_row(first)], _row(last))["file_changes"]


def _recorded_run(path: str, before: str, after: str, *, canonical: str | None = None) -> dict:
    """The entry one run records for a write to *path*, capture having found *canonical*."""
    found = canonical if canonical is not None else path
    snapshot = {"path": path, "canonical_path": found, "content": before, "truncated": False}
    meta, _demoted, _dropped = cr._prepare_file_changes(
        [snapshot], False, {found: (cr._Snapshot(after, False), None)}
    )
    (entry,) = meta["file_changes"]
    return entry


def _captured_run(path: Path | str, before: str, after: str) -> dict:
    """The same through the real capture and flush, on a file that is on disk."""
    Path(path).write_text(before, encoding="utf-8")
    (snapshot,) = cr._snapshot_tool_writes(_create_event(path, before))
    Path(path).write_text(after, encoding="utf-8")
    return _flush(_turn(snapshot))


def _sides(entry: dict) -> tuple[str, str, object]:
    return entry["before"], entry["after"], entry.get("after_read")


def _signed_with(monkeypatch: pytest.MonkeyPatch, secret: bytes) -> None:
    monkeypatch.setattr(token_secret, "_get_secret", lambda: secret)


# ── F1: one file is the file capture found ──────────────────────────────────


@pytest.mark.skipif(os.name == "nt", reason="Windows folds '..' before it follows a link")
def test_two_files_a_dotdot_past_a_link_spells_alike_stay_two(short_tmp_dir: Path) -> None:
    work, other = short_tmp_dir / "work", short_tmp_dir / "other"
    work.mkdir()
    (other / "src").mkdir(parents=True)
    (work / "link").symlink_to(other / "src", target_is_directory=True)
    past_the_link = f"{work}/link/../notes"  # other/notes on disk, work/notes by the text
    first = _captured_run(past_the_link, "one", "two")
    last = _captured_run(work / "notes", "two", "three")

    kept = _carried(first, last)

    assert [(e["path"], e["before"], e["after"]) for e in kept] == [
        (past_the_link, "one", "two"),
        (str(work / "notes"), "two", "three"),
    ]


@pytest.mark.skipif(os.name == "nt", reason="the link is made without developer mode")
def test_one_file_reached_through_a_link_is_one_entry(short_tmp_dir: Path) -> None:
    real, alias = short_tmp_dir / "real.txt", short_tmp_dir / "alias.txt"
    real.write_text("one", encoding="utf-8")
    alias.symlink_to(real)
    first = _captured_run(alias, "one", "two")
    last = _captured_run(real, "two", "three")

    [entry] = _carried(first, last)

    assert (entry["path"], entry["before"], entry["after"]) == (str(real), "one", "three")


def test_a_mapped_drive_and_its_share_are_one_file() -> None:
    # Stands for Windows, where a mapped drive's letter and the share behind it are
    # two spellings for which capture finds one canonical value. No drive can be
    # mapped here, so the two records are fed that one value.
    share = os.path.join(_ROOT, "srv", "share", "notes.txt")
    first = _recorded_run(os.path.join(_ROOT, "z", "notes.txt"), "one", "two", canonical=share)
    last = _recorded_run(os.path.join(_ROOT, "unc", "notes.txt"), "two", "three", canonical=share)

    [entry] = _carried(first, last)

    assert (entry["path"], entry["before"], entry["after"]) == (last["path"], "one", "three")


def test_two_paths_that_redact_to_one_text_stay_two() -> None:
    first = _recorded_run(os.path.join(_ROOT, _TOKEN, "a.txt"), "one", "two")
    last = _recorded_run(os.path.join(_ROOT, _OTHER_TOKEN, "a.txt"), "two", "three")
    assert first["path"] == last["path"] and "[REDACTED" in first["path"]

    assert [_sides(e)[:2] for e in _carried(first, last)] == [("one", "two"), ("two", "three")]


def test_a_new_signing_key_does_not_split_one_spelling(monkeypatch: pytest.MonkeyPatch) -> None:
    path = os.path.join(_ROOT, "a.txt")
    _signed_with(monkeypatch, b"first key")
    first = _recorded_run(path, "one", "two")
    _signed_with(monkeypatch, b"second key")
    last = _recorded_run(path, "two", "three")

    [entry] = _carried(first, last)

    assert (entry["before"], entry["after"]) == ("one", "three")


def test_a_redacted_spelling_under_two_signing_keys_stays_two(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = os.path.join(_ROOT, _TOKEN, "a.txt")
    _signed_with(monkeypatch, b"first key")
    first = _recorded_run(path, "one", "two")
    _signed_with(monkeypatch, b"second key")
    last = _recorded_run(path, "two", "three")
    assert first["path"] == last["path"] and "[REDACTED" in first["path"]

    assert len(_carried(first, last)) == 2


@pytest.mark.parametrize("junk", ["[REDACTED: credential]", "abc", "0" * 72, 7])
def test_a_field_that_is_not_a_key_is_no_field(junk: object) -> None:
    first = {**_recorded_run(os.path.join(_ROOT, "a.txt"), "one", "two"), "file_key": junk}
    last = {**_recorded_run(os.path.join(_ROOT, "b.txt"), "two", "three"), "file_key": junk}

    assert len(_carried(first, last)) == 2


def test_two_keyed_files_under_one_spelling_leave_a_record_without_a_key_alone() -> None:
    path = os.path.join(_ROOT, "a.txt")
    one = _recorded_run(path, "one", "two", canonical=os.path.join(_ROOT, "one"))
    two = _recorded_run(path, "three", "four", canonical=os.path.join(_ROOT, "two"))
    bare = {k: v for k, v in _recorded_run(path, "four", "five").items() if k != "file_key"}

    kept = carried_file_changes([_row(one), _row(two)], _row(bare))["file_changes"]

    assert [_sides(e)[:2] for e in kept] == [("one", "two"), ("three", "four"), ("four", "five")]


def test_no_signing_key_writes_no_field(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable() -> bytes:
        raise OSError("the key cannot be read")

    monkeypatch.setattr(token_secret, "_get_secret", unreadable)

    entry = _recorded_run(os.path.join(_ROOT, "a.txt"), "one", "two")

    assert "file_key" not in entry
    assert _sides(entry) == ("one", "two", True)


def test_a_relative_path_gets_no_field() -> None:
    # Capture resolves it against the gateway's folder, which need not be the chat's.
    entry = _recorded_run("a.txt", "one", "two", canonical=os.path.join(_ROOT, "a.txt"))
    assert "file_key" not in entry


@pytest.mark.skipif(os.name == "nt", reason="the link is made without developer mode")
def test_a_rerun_that_changes_nothing_leaves_a_path_that_still_opens(short_tmp_dir: Path) -> None:
    release, current = short_tmp_dir / "release", short_tmp_dir / "current"
    real = release / "notes"
    release.mkdir()
    current.symlink_to(release, target_is_directory=True)
    first = _captured_run(current / "notes", "one", "two")
    current.unlink()
    last = _captured_run(real, "two", "two")

    [entry] = _carried(first, last)

    assert (entry["path"], entry["before"], entry["after"]) == (str(real), "one", "two")


def test_an_identity_outlives_a_run_that_recorded_none() -> None:
    real, alias = os.path.join(_ROOT, "a.txt"), os.path.join(_ROOT, "alias", "a.txt")
    first = _recorded_run(real, "one", "two")
    relative = _recorded_run("a.txt", "two", "three", canonical=real)
    last = _recorded_run(alias, "three", "four", canonical=real)
    assert "file_key" in first and "file_key" not in relative

    [joined] = carried_file_changes([_row(first)], _row(relative), _ROOT)["file_changes"]
    both = [_row(first), _row(relative)]
    [entry] = carried_file_changes(both, _row(last), _ROOT)["file_changes"]

    assert (joined["path"], joined["file_key"]) == ("a.txt", first["file_key"])
    assert (entry["path"], entry["before"], entry["after"]) == (alias, "one", "four")


def test_the_redaction_of_a_saved_record_keeps_the_field() -> None:
    entries = [_recorded_run(os.path.join(_ROOT, f"f{n}"), "one", "two") for n in range(200)]

    saved = _redact_meta({"file_changes": entries})["file_changes"]

    assert [e["file_key"] for e in saved] == [e["file_key"] for e in entries]
    assert len({e["file_key"] for e in entries}) == len(entries)


# ── F2: equal empty sides mean nothing only when the end was read ───────────

_FAILED = {"truncated": True, "content_omitted": True, "omitted_reason": "unverified_write"}


def _text_change(before: str, after: str, read: bool = True) -> dict:
    path = os.path.join(_ROOT, "a.txt")
    return {
        "path": path,
        "before": before,
        "after": after,
        "before_fragment": False,
        "after_read": read,
    }


def _failed_change() -> dict:
    return {"path": os.path.join(_ROOT, "a.txt"), "before": "", "after": "", **_FAILED}


def _blob_id(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _stored_change(before: str, after: str) -> dict:
    """A large file's record: a cut of each side, the whole sides named by id."""
    cut = {"truncated": True} if before or after else {}
    return {
        **_text_change(before and f"{before} (cut)", after and f"{after} (cut)"),
        **cut,
        "before_blob": _blob_id(before),
        "after_blob": _blob_id(after),
    }


#: How the first run left the file: (before, after, read at the end).
_FIRSTS = {
    "changed": ("X", "Y", True),
    "created": ("", "Y", True),
    "emptied": ("X", "", True),
    "deleted": ("X", "", False),
}


def _rerun(first: str, what: str, make) -> dict | None:
    """The rerun's record when it starts where the first run ended, or None for no such case."""
    end, there = _FIRSTS[first][1], _FIRSTS[first][2]
    if what == "gone":
        return _text_change(end, "", read=False)
    if what == "failed":
        return _failed_change()
    if what == "made again":
        return None if there else make("", "Z")
    if not there:
        return None
    return make(end, end) if what == "no change" else make(end, "Z")


_RERUNS = ("no change", "changed", "made again", "gone", "failed")

#: The entry wanted, per first run and rerun: "first", "last", or (before, after, read).
_TEXTS = {
    "changed": ("first", ("X", "Z", True), None, ("X", "", False), "first"),
    "created": ("first", ("", "Z", True), None, ("", "", False), "first"),
    "emptied": ("first", ("X", "Z", True), None, ("X", "", False), "first"),
    "deleted": (None, None, ("X", "Z", True), ("X", "", False), "first"),
}


def _cells(table: dict) -> list:
    return [
        pytest.param(first, what, wanted, id=f"{first}-{what.replace(' ', '-')}")
        for first, row in table.items()
        for what, wanted in zip(_RERUNS, row, strict=True)
        if wanted is not None
    ]


@pytest.mark.parametrize(("first", "what", "wanted"), _cells(_TEXTS))
def test_two_runs_texts_give_the_entry_the_table_names(
    first: str, what: str, wanted: object
) -> None:
    before = _text_change(*_FIRSTS[first])
    after = _rerun(first, what, _text_change)

    [entry] = _carried(before, after)

    if wanted == "first":
        assert entry == before
    else:
        assert _sides(entry) == wanted


def test_a_deleted_file_made_again_empty_is_there_again() -> None:
    # Two empty texts, and still a change: the file was gone and is there.
    [entry] = _carried(_text_change("X", "", read=False), _text_change("", ""))

    assert _sides(entry) == ("X", "", True)


def test_stored_copies_of_a_deleted_file_made_again_empty_are_no_proof_of_no_change() -> None:
    empty = blob_store.captured_text_id("", raw=False)
    last = {**_text_change("", ""), "before_blob": empty, "after_blob": empty}

    [entry] = _carried(_text_change("X", "", read=False), last)

    assert entry == last


@pytest.mark.parametrize("make", [_text_change, _stored_change], ids=["texts", "stored"])
def test_a_deletion_outlives_a_rerun_that_left_the_restored_file_alone(make) -> None:
    # Somebody put the file back between the runs, and the rerun changed nothing in it.
    first = _text_change("X", "", read=False)

    [entry] = _carried(first, make("R", "R"))

    assert entry == first


def test_a_deletion_outlives_an_idle_rerun_through_the_real_capture(short_tmp_dir: Path) -> None:
    path = short_tmp_dir / "a.txt"
    path.write_text("X", encoding="utf-8")
    (snapshot,) = cr._snapshot_tool_writes(_create_event(path, "X"))
    path.unlink()
    first = _flush(_turn(snapshot))

    [entry] = _carried(first, _captured_run(path, "R", "R"))

    assert _sides(entry) == ("X", "", False)


@pytest.mark.parametrize("what", _RERUNS)
def test_after_a_failed_first_run_the_reruns_entry_stands(what: str) -> None:
    end = "Y"
    last = {
        "no change": _text_change(end, end),
        "changed": _text_change(end, "Z"),
        "made again": _text_change("", "Z"),
        "gone": _text_change(end, "", read=False),
        "failed": _failed_change(),
    }[what]

    [entry] = _carried(_failed_change(), last)

    assert entry == last


@pytest.mark.parametrize("first", ["changed", "created"])
@pytest.mark.parametrize("make", [_text_change, _stored_change], ids=["texts", "stored"])
def test_a_file_that_vanished_between_the_runs_is_not_said_to_be_there(first: str, make) -> None:
    # The rerun found nothing and read nothing: that proves no chain.
    last = _text_change("", "", read=False)

    [entry] = _carried(make(*_FIRSTS[first][:2]), last)

    assert entry == last


#: With stored copies. "F3": the rerun's record is text alone, so its entry stands, as
#: before this change. "gone" in the emptied row keeps the first run's pair, marked gone.
_STORED = {
    "changed": ("first", ("ids", "X", "Z"), None, "last F3", "first"),
    "created": ("first", ("ids", "", "Z"), None, "last F3", "first"),
    "emptied": ("first", ("ids", "X", "Z"), None, "first, gone", "first"),
    "deleted": (None, None, "last F3", "first", "first"),
}


@pytest.mark.parametrize(("first", "what", "wanted"), _cells(_STORED))
def test_two_runs_stored_copies_give_the_entry_the_table_names(
    first: str, what: str, wanted: object
) -> None:
    sides = _FIRSTS[first]
    # A deleted file never has a stored pair: its record is the cut before alone.
    before = (
        {**_text_change("X (cut)", "", read=False), "truncated": True}
        if first == "deleted"
        else _stored_change(*sides[:2])
    )
    after = _rerun(first, what, _stored_change)
    if what == "no change" and first == "emptied":
        after = _text_change("", "")

    [entry] = _carried(before, after)

    if wanted == "first":
        assert entry == before
    elif wanted == "first, gone":
        assert entry == {**before, "after_read": False}
    elif wanted == "last F3":
        assert entry == after
    else:
        _, start, end = wanted
        assert (entry["before_blob"], entry["after_blob"]) == (_blob_id(start), _blob_id(end))


def test_a_budget_notice_that_ended_empty_is_shown_as_gone() -> None:
    # No text is left to read: the stored side's id says it was empty.
    ids = {"before_blob": _blob_id("X"), "after_blob": blob_store.captured_text_id("", raw=False)}
    first = {**_text_change("", ""), "truncated": True, "content_omitted": True, **ids}

    [entry] = _carried(first, _text_change("", "", read=False))

    assert entry == {**first, "after_read": False}


def test_a_large_file_found_unchanged_is_not_taken_for_an_empty_one() -> None:
    # Whole sides proven equal are stored as two empty texts.
    ids = {"before_blob": _blob_id("Y"), "after_blob": _blob_id("Y")}
    first = {**_text_change("", ""), **ids}
    last = _text_change("", "", read=False)

    [entry] = _carried(first, last)

    assert entry == last


def test_a_record_without_after_read_is_read_as_before() -> None:
    old = {k: v for k, v in _text_change("", "").items() if k != "after_read"}
    first = _text_change("X", "")

    [entry] = _carried(first, old)

    assert entry == first


@pytest.mark.asyncio
async def test_a_large_file_emptied_then_deleted_is_shown_as_deleted(
    store: Path,  # noqa: F811
    short_tmp_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    local_session: None,  # noqa: F811
) -> None:
    """Through the summary route the page reads, not only ``snapshot_sides``."""

    def submit(req):
        job = engine.Job()
        job.future.set_result(engine.compute(req, job))
        return job

    monkeypatch.setattr(engine, "submit", submit)
    monkeypatch.setattr(files_mod, "_sel", lambda: MagicMock())
    monkeypatch.setattr(
        files_mod, "_owner_view_bypasses_credential_pass", AsyncMock(return_value=False)
    )
    big = short_tmp_dir / "big.py"
    text = _text(_MB, "before")

    def two_runs() -> dict:
        (emptying,) = cr._snapshot_tool_writes(_create_event(big, text))
        big.write_text("", encoding="utf-8")
        first = _flush(_turn(emptying))
        (deleting,) = cr._snapshot_tool_writes(_create_event(big, ""))
        big.unlink()
        [joined] = _carried(first, _flush(_turn(deleting)))
        assert (first["after"], first["after_read"]) == ("", True) and "after_blob" in first
        return joined

    entry = await asyncio.to_thread(two_runs)
    state, _slot = _recorded(tmp_path, str(big), entry)
    before, after, reason = await asyncio.to_thread(
        session_files.snapshot_sides, "s", str(big), state=state
    )
    assert (reason, after) == ("ok", "") and before is not None

    app = web.Application()
    app["state"] = state
    query = urlencode({"path": str(big), "base": "snapshot", "slot": "s"})
    request = make_mocked_request("GET", f"/api/file-diff/summary?{query}", app=as_owner(app))
    request["user"], request["app"] = "local-app", ""
    response = await routes.api_file_diff_summary(request)
    body = json.loads(response.body)

    assert response.status == 200, body
    assert body["old"]["exists"] and not body["new"]["exists"], body


# ── the lookup behind Show changes ──────────────────────────────────────────

_PLAIN = os.path.join(_ROOT, "notes")
_PAST_A_LINK = os.path.join(_ROOT, "link", "..", "notes")


def _named(path: str, key: str, **fields: object) -> dict:
    return {"path": path, "file_key": f"{'a' * 8}.{key * 64}", **fields}


def _looked_up(row: dict, change_id: str | None = None):
    return session_files.latest_change([row], _PLAIN, _ROOT, change_id=change_id)


def test_the_newest_change_to_a_path_is_not_another_files() -> None:
    plain = _named(_PLAIN, "1", before="one", after="two")
    other = _named(_PAST_A_LINK, "2", before="three", after="four")

    assert _looked_up(_row(plain, other)) == plain


def test_a_dotdot_spelling_of_the_same_file_is_still_the_newest() -> None:
    plain = _named(_PLAIN, "1", before="one", after="two")
    same = _named(_PAST_A_LINK, "1", before="two", after="three")

    assert _looked_up(_row(plain, same)) == same


def test_an_id_naming_stored_copies_opens_that_edit() -> None:
    ids = {"before_blob": _blob_id("a"), "after_blob": _blob_id("b")}
    plain = _named(_PLAIN, "1", before_blob=_blob_id("c"), after_blob=_blob_id("d"))
    other = _named(_PAST_A_LINK, "2", **ids)
    row = _row(plain, other)

    asked = f"{row['ts']}|{ids['before_blob']}|{ids['after_blob']}"

    assert _looked_up(row, asked) == other


@pytest.mark.parametrize(
    "held",
    [
        {"before": "three", "after": "four"},
        {"truncated": True, "content_omitted": True},
    ],
    ids=["small texts", "no content left"],
)
def test_an_id_that_cannot_tell_two_files_apart_shows_neither(held: dict) -> None:
    # A change with no stored side is named by its row time alone. No chip sends such
    # an id today: a chip shows its own texts, and the Files list sends an id only for
    # stored copies.
    plain = _named(_PLAIN, "1", before="one", after="two")
    other = _named(_PAST_A_LINK, "2", **held)
    row = _row(plain, other)

    assert _looked_up(row, f"{row['ts']}||") is None
    assert _looked_up(row) == plain


@pytest.mark.skipif(os.name == "nt", reason="Windows folds '..' before it follows a link")
@pytest.mark.asyncio
async def test_an_older_spelling_does_not_hide_an_edit_behind_a_switched_link(
    short_tmp_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    local_session: None,  # noqa: F811
    mock_sel: MagicMock,  # noqa: F811
) -> None:
    """Through each of the three places that look a change up."""
    current = short_tmp_dir / "current"
    target = str(current / "notes")

    def lead_to(name: str) -> None:
        current.unlink(missing_ok=True)
        current.symlink_to(short_tmp_dir / name, target_is_directory=True)

    def two_releases() -> tuple[dict, dict]:
        for name in "ab":
            (short_tmp_dir / name / "src").mkdir(parents=True)
        lead_to("a")
        older = _captured_run(target, "one", "two")
        lead_to("b")
        return older, _captured_run(f"{current}/src/../notes", "three", "four")

    older, newer = await asyncio.to_thread(two_releases)
    state, slot = _recorded(tmp_path, target, older)
    rows = [_row(older), _row(newer, ts="2026-01-01T00:00:02")]
    monkeypatch.setattr(session_files, "_read_rows", lambda *_a, **_k: rows)

    async def shown() -> list:
        sides = await asyncio.to_thread(session_files.snapshot_sides, "s", target, state=state)
        _why, change, _spelling = await asyncio.to_thread(
            routes._recorded_change, state, slot, target
        )
        _status, body = await _diff(state, target)
        return [sides[:2], (change["before"], change["after"]), (body["before"], body["after"])]

    assert await shown() == [("three", "four")] * 3
    # A link that leads nowhere says nothing: the older spelling decides, as before.
    lead_to("gone")
    assert await shown() == [("one", "two")] * 3
    lead_to("current")
    assert await asyncio.to_thread(session_files.file_key_now, target) is None


def test_the_identity_now_is_the_one_capture_finds(short_tmp_dir: Path) -> None:
    path = short_tmp_dir / "notes"
    entry = _captured_run(path, "one", "two")

    assert session_files.file_key_now(str(path)) == entry["file_key"]
    path.unlink()
    assert session_files.file_key_now(str(path)) is None


@pytest.mark.parametrize("key", [None, "3"], ids=["not told", "a third file"])
def test_only_the_file_the_path_leads_to_now_is_let_in(key: str | None) -> None:
    today = key and _named(_PLAIN, key)["file_key"]
    plain = _named(_PLAIN, "1", before="one", after="two")
    other = _named(_PAST_A_LINK, "2", before="three", after="four")

    found = session_files.latest_change([_row(plain, other)], _PLAIN, _ROOT, now=lambda: today)

    assert found == plain
