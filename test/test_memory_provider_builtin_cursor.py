"""The built-in memory provider's list cursor: a keyset cursor a resumed move can trust.

Each section lists in the order of a key no edit changes, and the cursor is
``<section>>`` plus the last key a page read. A move saves it after each page and
resumes from it after a pause or a restart, so a row edited or deleted while the move
waited must never make it skip a live row. A ``<section>:<offset>`` cursor, which a move
saved before lists paged by key, reads its section again from the start. The cursor
also comes from the dashboard route's ``cursor`` query string, so any other string,
a key SQLite cannot bind included, lists the first page instead of raising.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from kiro_crew.learn import Lesson
from kiro_crew.memory_provider import migration
from kiro_crew.memory_provider.builtin import (
    BUILTIN,
    CAPABILITIES,
    _episode_item,
    _fact_item,
    _lesson_item,
)
from kiro_crew.memory_provider.contract import (
    BlockingProvider,
    Capabilities,
    Health,
    MemoryItem,
    ProviderScope,
    ProviderUnavailable,
    WriteResult,
)

pytestmark = pytest.mark.xdist_group("memory_provider")

SCOPE = ProviderScope("target", None, "persistent", "dashboard")
PAGE = CAPABILITIES.max_page
#: More rows than one page holds, so a second page follows.
ROWS = PAGE + PAGE // 2


class _RecordingIndex:
    """The three list readers of the memory index; each notes the key it was asked to start after."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    def get_lessons(self, limit: int, after_key: str) -> list:
        self.asked.append(("lesson", after_key))
        return []

    def get_all_semantic(self, limit: int, after_key: str, exclude_lessons: bool) -> list:
        self.asked.append(("fact", after_key))
        return []

    def get_episodic_list(self, limit: int, tag_filter: object, after_id: str) -> list:
        self.asked.append(("episode", after_id))
        return []


@pytest.fixture
def index(monkeypatch: pytest.MonkeyPatch) -> _RecordingIndex:
    recording = _RecordingIndex()
    monkeypatch.setattr(type(BUILTIN), "_vectors", lambda _self, _scope: recording)
    monkeypatch.setattr(type(BUILTIN), "_jsonl_lessons", lambda _self, _scope, _vectors: [])
    monkeypatch.setattr(type(BUILTIN), "_documents", lambda _self, _scope, _vectors: [])
    return recording


@pytest.mark.parametrize(
    "cursor",
    [
        None,
        "",
        "shelf:5",
        "shelf>x",
        ">x",
        "fact",
        "fact:abc",
        "fact:\u00b2",
        "fact:" + str(2**63),
        "fact:" + "9" * 5000,
        "fact>\udc80",
        "document>100",
        "jsonl>lesson:jsonl.abc|lesson:jsonl.def",
        "document>0|0000000000000000",
        f"document>{2**63}|0000000000000000",
    ],
    ids=[
        "none",
        "empty",
        "unknown",
        "unknown-keyed",
        "no-section",
        "bare-section",
        "junk-offset",
        "superscript",
        "one-past-64-bits",
        "5000-digits",
        "surrogate",
        "file-key-cut-short",
        "file-key-not-a-count",
        "file-key-no-rows",
        "file-key-past-64-bits",
    ],
)
def test_a_cursor_naming_no_section_or_offset_lists_the_first_page(index, cursor) -> None:
    page = BUILTIN.blocking_list(SCOPE, cursor, None, None)
    assert page.items == () and page.cursor is None
    assert index.asked[0] == ("lesson", "")


@pytest.mark.parametrize(
    ("cursor", "first_read"),
    [
        ("lesson:100", ("lesson", "")),
        ("fact:7", ("fact", "")),
        ("episode:0", ("episode", "")),
        ("fact:" + str(2**63 - 1), ("fact", "")),
        ("fact:\u0663\u0660", ("fact", "")),
    ],
    ids=["lesson", "fact", "episode", "largest-offset", "arabic-indic"],
)
def test_an_offset_cursor_saved_before_keyset_paging_reads_its_section_again(
    index, cursor, first_read
) -> None:
    BUILTIN.blocking_list(SCOPE, cursor, None, None)
    assert index.asked[0] == first_read


@pytest.mark.parametrize(
    ("cursor", "first_read"),
    [
        ("lesson>lesson.3f2a9c01be77", ("lesson", "lesson.3f2a9c01be77")),
        ("fact>project.k099", ("fact", "project.k099")),
        ("episode>7d1c", ("episode", "7d1c")),
        ("fact>", ("fact", "")),
        ("fact>a>b:c", ("fact", "a>b:c")),
    ],
    ids=["lesson", "fact", "episode", "section-start", "key-with-marks"],
)
def test_a_keyset_cursor_reads_its_section_after_its_key(index, cursor, first_read) -> None:
    BUILTIN.blocking_list(SCOPE, cursor, None, None)
    assert index.asked[0] == first_read


_TARGET_CAPS = Capabilities(
    **{
        **CAPABILITIES.__dict__,
        "provider_name": "target",
        "ops": frozenset(("get", "list", "put", "delete")),
        "preserves_timestamps": True,
        "keeps_origin": True,
    }
)


class _Target(BlockingProvider):
    """A move target that replays a repeated key and answers ``unavailable`` while down."""

    provider_id = "target"

    def __init__(self, down_after: int | None = None) -> None:
        self.items: dict[str, MemoryItem] = {}
        self.keys: dict[str, WriteResult] = {}
        self.down_after = down_after

    def capabilities(self) -> Capabilities:
        return _TARGET_CAPS

    def blocking_health(self) -> Health:
        return Health(True)

    def blocking_get(self, scope, item_id):
        return self.items.get(item_id)

    def blocking_put(self, scope, item, idempotency_key, item_id=None, **_k) -> WriteResult:
        if idempotency_key in self.keys:
            return replace(self.keys[idempotency_key], replayed=True)
        if self.down_after is not None and len(self.items) >= self.down_after:
            raise ProviderUnavailable("down")
        new_id = f"t{len(self.items)}"
        self.items[new_id] = MemoryItem(id=new_id, kind=item.kind, text=item.text)
        self.keys[idempotency_key] = WriteResult("inserted", id=new_id)
        return self.keys[idempotency_key]

    def blocking_delete(self, scope, item_id) -> WriteResult:
        return WriteResult("deleted" if self.items.pop(item_id, None) else "unchanged", id=item_id)

    def texts(self) -> set[str]:
        return {i.text for i in self.items.values()}


class _Crash(BaseException):
    """The process stops while the move lists its next page."""


async def _no_sleep(_secs: float) -> None:
    return None


@pytest.fixture
def memory(tmp_path, monkeypatch: pytest.MonkeyPatch, opened):
    """A real memory index, Global V1's lessons file rows and its documents as lists.

    The file rows go through the provider's own id scheme (a digest of the row, and a
    copy number for identical rows), so an edit or a removed copy changes ids as it does
    on disk.
    """
    from kiro_crew.context import ContextBuilder
    from kiro_crew.vector_memory import VectorMemoryStore

    rig = SimpleNamespace(vectors=opened(VectorMemoryStore(db_path=tmp_path / "memory.db")))
    rig.vectors.init()
    rig.file_lessons, rig.documents = [], []
    file = SimpleNamespace(load_all=lambda: list(rig.file_lessons))
    monkeypatch.setattr(type(BUILTIN), "_vectors", lambda _self, _scope: rig.vectors)
    monkeypatch.setattr(ContextBuilder, "get_lessons_for", staticmethod(lambda **_k: file))
    monkeypatch.setattr(type(BUILTIN), "_documents", lambda *_a: list(rig.documents))
    # This process's registry of running moves, private to the test.
    monkeypatch.setattr(migration, "_live", {})
    return rig


def _lesson_rule(n: int) -> str:
    return f"Always run the kilo alpha check number {n} before merging."


def _add_lesson(rig, n: int, category: str = "knowledge") -> None:
    value = {"rule": _lesson_rule(n), "category": category}
    assert rig.vectors.set_semantic(f"lesson.k{n:05d}", value, 0.9, "user_explicit") is None


def _add_fact(rig, n: int) -> None:
    text = f"Kilo value {n}."
    assert rig.vectors.set_semantic(f"project.k{n:05d}", text, 0.9, "user_explicit") is None


def _add_episode(rig, n: int) -> None:
    assert rig.vectors.write_episodic(f"The owner shelved crate number {n} in bay {n}.")


def _add_day(rig, n: int) -> None:
    day = (date(2026, 1, 1) + timedelta(days=n)).isoformat()
    rig.documents.append(MemoryItem(id=f"doc:history.{day}", kind="summary", text=f"Day {n}."))


def _add_file_lesson(rig, n: int) -> None:
    rig.file_lessons.append(Lesson(ts="2026-01-01", rule=f"File rule {n}.", category="tool"))


def _live_texts(rig) -> set[str]:
    vectors = rig.vectors
    lessons = [_lesson_item(row) for row in vectors.get_lessons()]
    facts = map(_fact_item, vectors.get_all_semantic(exclude_lessons=True))
    episodes = map(_episode_item, vectors.get_episodic_list(limit=10_000, tag_filter=None))
    rows = [i for i in lessons if i] + [*facts, *episodes, *rig.documents]
    return {i.text for i in rows} | {lesson.rule for lesson in rig.file_lessons}


def _new_move() -> migration.MigrationJob:
    return migration.new_job(
        source="builtin",
        target="target",
        store="default",
        kinds=None,
        include_retired=False,
        preserve_timestamps=True,
        dry_run=False,
        caller="owner",
    )


def _run(job: migration.MigrationJob, target: _Target) -> migration.MigrationJob:
    return asyncio.run(migration.run_job(job, BUILTIN, target, SCOPE, sleep=_no_sleep))


def _crash_on_the_second_page(monkeypatch: pytest.MonkeyPatch, target: _Target):
    """Start a move that stops while it lists its second page; return the job it saved."""
    listing = type(BUILTIN).blocking_list
    calls: list[str | None] = []

    def crash(self, scope, cursor, *args):
        calls.append(cursor)
        if len(calls) == 2:
            raise _Crash()
        return listing(self, scope, cursor, *args)

    monkeypatch.setattr(type(BUILTIN), "blocking_list", crash)
    job = _new_move()
    with pytest.raises(_Crash):
        _run(job, target)
    monkeypatch.setattr(type(BUILTIN), "blocking_list", listing)
    # A new process holds no move, so the job is read back from disk.
    monkeypatch.setattr(migration, "_live", {})
    saved = migration.get_job(job.id)
    assert saved is not None and saved.state == "paused"
    return saved


def test_a_full_page_names_its_last_key_and_a_short_one_starts_the_next_section(memory) -> None:
    for n in range(ROWS):
        _add_fact(memory, n)
    first = BUILTIN.blocking_list(SCOPE, None, None, None)
    assert len(first.items) == PAGE and first.cursor == f"fact>project.k{PAGE - 1:05d}"
    rest = BUILTIN.blocking_list(SCOPE, first.cursor, None, None)
    assert rest.items[0].title == f"project.k{PAGE:05d}" and rest.cursor == "episode>"


def test_a_file_section_resumes_only_while_the_rows_it_read_are_unchanged(memory) -> None:
    for n in range(ROWS):
        _add_file_lesson(memory, n)
    first = BUILTIN.blocking_list(SCOPE, None, None, None)
    assert len(first.items) == PAGE
    memory.file_lessons[PAGE] = replace(memory.file_lessons[PAGE], category="other")
    on = BUILTIN.blocking_list(SCOPE, first.cursor, None, None)
    assert on.items[0].text == f"File rule {PAGE}."
    memory.file_lessons[0] = replace(memory.file_lessons[0], category="other")
    again = BUILTIN.blocking_list(SCOPE, first.cursor, None, None)
    assert again.items[0].text == "File rule 0."


def test_an_unchanged_store_moves_every_row_once_across_pauses(memory) -> None:
    for n in range(ROWS + PAGE):
        _add_lesson(memory, n)
    for n in range(ROWS):
        _add_fact(memory, n)
        _add_episode(memory, n)
        _add_file_lesson(memory, n)
        _add_day(memory, n)
    live = _live_texts(memory)
    target = _Target(down_after=PAGE)
    job = _run(_new_move(), target)
    while job.state == "paused":
        target.down_after = len(target.items) + PAGE
        job = _run(job, target)
    assert job.state == "done"
    assert target.texts() == live and len(target.items) == len(live)
    assert job.listed == len(live) and job.outcomes == {"inserted": len(live)}


def test_a_lesson_edited_while_a_move_waits_is_still_copied(memory) -> None:
    for n in range(ROWS + PAGE):
        _add_lesson(memory, n)
    target = _Target(down_after=PAGE)
    paused = _run(_new_move(), target)
    assert paused.state == "paused" and len(target.items) == PAGE
    waiting = next(n for n in range(ROWS + PAGE) if _lesson_rule(n) not in target.texts())
    # The same key, so the lesson keeps its place by key; only its updated_at moves.
    _add_lesson(memory, waiting, category="preference")
    target.down_after = None
    done = _run(paused, target)
    assert done.state == "done"
    assert sorted(_live_texts(memory) - target.texts()) == []


@pytest.mark.parametrize("section", ["fact", "episode", "document", "file-edit", "file-pair"])
def test_a_row_changed_while_a_move_waits_skips_no_live_row_after_a_restart(
    memory, monkeypatch: pytest.MonkeyPatch, section: str
) -> None:
    seed = {"fact": _add_fact, "episode": _add_episode, "document": _add_day}
    for n in range(ROWS):
        seed.get(section, _add_file_lesson)(memory, n)
    pair = [Lesson(ts="2026-01-01", rule=f"Paired rule {k}.", category="tool") for k in (1, 2)]
    if section == "file-pair":
        # The first page ends on the first row of a pair the file holds twice.
        memory.file_lessons[PAGE - 1 : PAGE + 1] = pair
        memory.file_lessons[PAGE + 2 : PAGE + 4] = pair
    target = _Target()
    saved = _crash_on_the_second_page(monkeypatch, target)
    assert len(target.items) == PAGE
    if section == "fact":
        assert memory.vectors.delete_semantic(f"project.k{PAGE // 2:05d}", "user_explicit")
    elif section == "episode":
        rows = memory.vectors.get_episodic_list(limit=10_000, tag_filter=None)
        copied = next(r for r in rows if r["text"] in target.texts())
        assert memory.vectors.delete_episodic(copied["id"])
    elif section == "document":
        memory.documents.pop(PAGE // 2)
    elif section == "file-edit":
        # An edit rewrites the row in place, and its id, a digest of the row, changes.
        memory.file_lessons[PAGE + 1] = replace(memory.file_lessons[PAGE + 1], category="other")
    else:
        # Identical rows are numbered from the top, so the second pair takes the ids.
        del memory.file_lessons[PAGE - 1 : PAGE + 1]
    done = _run(saved, target)
    assert done.state == "done"
    assert sorted(_live_texts(memory) - target.texts()) == []


def test_a_move_saved_with_an_offset_cursor_resumes_without_a_skip(
    memory, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(ROWS):
        _add_fact(memory, n)
    target = _Target()
    saved = _crash_on_the_second_page(monkeypatch, target)
    # The checkpoint a move on an older Crew saved after the same first page.
    saved.cursor = f"fact:{PAGE}"
    migration.save(saved)
    monkeypatch.setattr(migration, "_live", {})
    reloaded = migration.get_job(saved.id)
    assert reloaded is not None and reloaded.cursor == f"fact:{PAGE}"
    assert memory.vectors.delete_semantic(f"project.k{PAGE // 2:05d}", "user_explicit")
    done = _run(reloaded, target)
    assert done.state == "done"
    assert sorted(_live_texts(memory) - target.texts()) == []
