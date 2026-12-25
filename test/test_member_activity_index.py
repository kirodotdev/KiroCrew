"""The activity dedupe answers from an index, exactly as a scan of the whole log would.

A scan of a member's whole log for every new session makes the Nth session read N
entries under the slug lock that the member's other ``ensure`` and ``append`` calls wait
on. ``members.record_activity(dedupe_session=True)`` asks the service's per-slug index
(``eventlog.activity_index``) instead. These tests pin that it reads only the entries
added since the last call, and that its answer equals the scan's in every case the scan
distinguishes.

``KIROCREW_HOME`` is pinned to a per-test tmp dir by the autouse
``_isolate_kirocrew_home`` fixture.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import members
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.eventlog import activity_index
from kiro_crew.eventlog import log as log_mod
from kiro_crew.eventlog.activity_index import recorded_in
from kiro_crew.eventlog.service import MemberEventLogService, get_service, set_service
from kiro_crew.eventlog.types import ACTIVITY_RECORD
from kiro_crew.members import read_activity, record_activity

# The index is Runtime Fabric behaviour; ``test_off_*`` pins main's whole-log scan.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


@pytest.fixture(autouse=True)
def _fresh_service():
    set_service(None)
    yield
    set_service(None)


@pytest.fixture
def rows_read(monkeypatch) -> list[int]:
    """Counts the events every whole-log or tail read of a member log hands back."""
    counts: list[int] = []

    def counted(name):
        real = getattr(log_mod.MemberLog, name)

        def wrapper(self, *args, **kwargs):
            out = list(real(self, *args, **kwargs))
            counts.append(len(out))
            return out

        return wrapper

    for name in ("history", "iter_events", "iter_held_events_after"):
        monkeypatch.setattr(log_mod.MemberLog, name, counted(name))
    return counts


def _scan(slug: str, session: str, member: str) -> bool:
    """The whole-log scan's answer, read from the file through a fresh service."""
    fresh = MemberEventLogService(get_service().root)
    try:
        for ev in fresh.history(slug, before=None, limit=None):
            rec = ev.get("data") or {}
            if (
                ev.get("type") == ACTIVITY_RECORD
                and rec.get("session") == session
                and rec.get("member") == member
            ):
                return True
        return False
    finally:
        fresh.close()


def _dedupe(member: str, session: str) -> bool:
    return record_activity(member, session, "persistent", via="chat", dedupe_session=True)


def test_the_nth_new_session_does_not_read_the_whole_log(rows_read):
    for i in range(40):
        assert _dedupe("M", f"s{i}")
    rows_read.clear()

    assert _dedupe("M", "s40")

    assert sum(rows_read) < 40, rows_read


def test_a_session_resumed_after_many_later_events_is_still_seen():
    assert _dedupe("M", "early")
    for i in range(60):
        assert record_activity("M", f"later-{i}", "persistent")

    assert _scan("m", "early", "M") is True
    assert _dedupe("M", "early") is False


def test_two_members_on_one_slug_stay_apart():
    assert _dedupe("Review_Agent", "s1")

    assert _scan("review-agent", "s1", "review-agent") is False
    assert _dedupe("review-agent", "s1") is True
    assert _dedupe("Review_Agent", "s1") is False


def test_a_pre_upgrade_row_folded_in_by_ensure_is_seen():
    legacy = members.member_dir("m") / members.ACTIVITY_FILE_NAME
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text(
        json.dumps({"ts": "2025-01-01T00:00:00Z", "member": "M", "session": "old"}) + "\n",
        encoding="utf-8",
    )

    assert _dedupe("M", "old") is False
    assert _scan("m", "old", "M") is True
    assert [r["session"] for r in read_activity("m")] == ["old"]


def test_a_row_another_service_instance_appended_is_seen():
    assert _dedupe("M", "mine")
    other = MemberEventLogService(get_service().root)
    try:
        other.ensure("m", "M")
        other.append("m", ACTIVITY_RECORD, {"ts": "t", "member": "M", "session": "theirs"})
    finally:
        other.close()

    assert _scan("m", "theirs", "M") is True
    assert _dedupe("M", "theirs") is False


def test_a_select_crew_row_is_never_a_participation_entry():
    assert record_activity("M", "s1", "persistent", via="select_crew")

    assert _scan("m", "s1", "M") is False
    assert _dedupe("M", "s1") is True


def test_a_session_whose_memory_mode_is_not_traceable_writes_nothing():
    assert record_activity("M", "s1", "incognito", dedupe_session=True) is False

    assert _dedupe("M", "s1") is True


def test_a_refused_append_adds_nothing_and_a_retry_writes(monkeypatch):
    from kiro_crew.crew_log.errors import CODE_ALREADY_OWNED

    class Refused(Exception):
        code = CODE_ALREADY_OWNED

    assert _dedupe("M", "first")
    real = MemberEventLogService.append

    def refuse(self, slug, type, data):
        raise Refused("another process owns writes")

    monkeypatch.setattr(MemberEventLogService, "append", refuse)
    assert _dedupe("M", "s2") is False
    monkeypatch.setattr(MemberEventLogService, "append", real)

    assert _scan("m", "s2", "M") is False
    assert _dedupe("M", "s2") is True
    assert _dedupe("M", "s2") is False


def _records(slug: str) -> list[tuple[object, object]]:
    return [(r.get("session"), r.get("member")) for r in read_activity(slug)]


@pytest.mark.parametrize(
    "member, session",
    [
        pytest.param("commit", "plain", id="member-is-the-chat-sites-commit-token"),
        pytest.param("plain", "commit", id="session-is-a-commit-token"),
        pytest.param("commit", "commit", id="both-are-commit-tokens"),
    ],
)
def test_a_pair_the_chat_site_passes_as_a_str_subclass_is_seen_after_its_own_append(
    member, session
):
    """``slot.agent`` is a ``_CommitToken`` once an agent switch committed it."""
    from kiro_crew.dashboard.chat_api.slot_guards import _CommitToken

    name = _CommitToken("M") if member == "commit" else "M"
    key = _CommitToken("s1") if session == "commit" else "s1"

    assert _dedupe(name, key) is True
    assert _dedupe(name, key) is False
    assert _dedupe(_CommitToken("M"), _CommitToken("s1")) is False
    assert _dedupe("M", "s1") is False

    assert _records("m") == [("s1", "M")]
    assert _scan("m", "s1", "M") is True


def test_a_pair_held_as_a_str_subclass_is_stored_as_the_plain_text_the_file_holds():
    from kiro_crew.dashboard.chat_api.slot_guards import _CommitToken

    assert _dedupe(_CommitToken("M"), "s1") is True
    recorded_in(get_service(), "m", "s1", "M")

    assert {(type(s), type(m)) for s, m in get_service()._activity["m"].pairs} == {(str, str)}


def test_a_row_whose_session_is_not_a_string_stays_unmatched_as_the_scan_leaves_it():
    svc = get_service()
    svc.ensure("m", "M")
    svc.append("m", ACTIVITY_RECORD, {"ts": "t", "member": "M", "session": 1})

    assert _scan("m", "1", "M") is False
    assert _dedupe("M", "1") is True
    assert _records("m") == [(1, "M"), ("1", "M")]


def _rewrite_without_session(slug: str, session: str) -> None:
    """Replace the log file with one whose ``session`` entries are renamed away."""
    path = log_mod.MemberLog(slug).path
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        data = entry.get("data")
        if isinstance(data, dict) and data.get("session") == session:
            data["session"] = "gone-" + session
            line = json.dumps(entry, separators=(",", ":"))
        lines.append(line)
    tmp = path.with_suffix(".rewrite")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    replace_with_retry(tmp, path)


def test_a_file_rewritten_without_a_session_makes_its_dedupe_write():
    assert _dedupe("M", "s1")
    assert _dedupe("M", "s2")
    assert recorded_in(get_service(), "m", "s1", "M") is True

    _rewrite_without_session("m", "s1")

    assert _scan("m", "s1", "M") is False
    assert _dedupe("M", "s1") is True
    assert _scan("m", "s1", "M") is True


def test_a_log_unloaded_then_rewritten_is_answered_from_the_new_file():
    assert _dedupe("M", "s1")
    assert _dedupe("M", "s2")
    svc = get_service()
    assert recorded_in(svc, "m", "s1", "M") is True

    svc._get_log("m").close()
    _rewrite_without_session("m", "s1")

    assert _scan("m", "s1", "M") is False
    assert recorded_in(svc, "m", "s1", "M") is False


def test_off_the_dedupe_is_main_s_whole_log_scan(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")

    def no_index(*_args, **_kwargs):
        raise AssertionError("the activity index is runtime fabric only")

    monkeypatch.setattr(activity_index, "recorded_in", no_index)
    assert record_activity("Off-Agent", "dashboard:chat-off-1", "persistent", dedupe_session=True)
    assert not record_activity(
        "Off-Agent", "dashboard:chat-off-1", "persistent", dedupe_session=True
    )
    assert record_activity("Off-Agent", "dashboard:chat-off-2", "persistent", dedupe_session=True)
    assert get_service()._activity == {}
