"""``memory_recall`` modes in a session with no Bot: database rows and the notebook."""

from __future__ import annotations

import json

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import request
from test_memory_edit import store  # noqa: F401  (the v1 / v2 store fixture)

from kiro_crew import memory_recall_notebook as notebook
from kiro_crew import memory_recall_tools as tools
from kiro_crew.dashboard.handlers import memory_member

env = _member_env

NO_CHECK = lambda: None  # noqa: E731


def _entries(documents):
    return list(notebook.entries(documents, NO_CHECK))


def _daily(*entries: tuple[str, str]) -> str:
    return "# 2026-01-03\n" + "".join(f"\n#### {time} UTC\n{text}\n" for time, text in entries)


def test_a_daily_file_splits_at_its_headings_and_a_fixed_file_is_one_undated_entry():
    found = _entries(
        [
            ("/m/history/2026-01-03.md", _daily(("09:05", "alpha plan"), ("14:30", "beta plan"))),
            ("/m/preferences.md", "prefers tabs"),
            ("/m/history/notes.md", "not a day file"),
            ("/m/history/2026-01-04.md", "# 2026-01-04\n"),
        ],
    )
    assert [(e.source, e.when, e.text) for e in found] == [
        ("history/2026-01-03.md", "2026-01-03 09:05", "alpha plan"),
        ("history/2026-01-03.md", "2026-01-03 14:30", "beta plan"),
        ("preferences.md", "", "prefers tabs"),
    ]


def test_notebook_entries_are_newest_first_and_undated_ones_last():
    found = _entries(
        [
            ("/m/projects.md", "plan shared"),
            ("/m/history/2026-01-03.md", _daily(("09:05", "plan a"), ("14:30", "plan b"))),
            ("/m/history/2026-02-01.md", _daily(("08:00", "plan c"))),
        ],
    )
    listed, more, _ = notebook.holding_words(found, ["plan"], 3)
    assert [e.text for e in listed] == ["plan c", "plan b", "plan a"] and more


@pytest.fixture
def seeded(env):
    """A session with no Bot: one database row and a notebook (synthetic text only)."""
    assert env.tiers[""].set_semantic("project.alpha", "alpha row", 1, "user_explicit") is None
    memory = env.state.context_builder.memory
    memory.write_preferences("prefers tabs over spaces")
    day = memory._history_dir / "2026-01-03.md"
    day.write_text(
        _daily(("09:05", "decided on zebra rollout, PR #777"), ("14:30", "alpha follow-up")),
        encoding="utf-8",
    )
    return env


async def _answer(env, **query):
    response = await memory_member.api_memory_recall(
        request(env, query={"store": "default", **query}, owner=True)
    )
    return response.status, json.loads(response.text)


@pytest.mark.asyncio
async def test_words_lists_a_notebook_only_hit_in_its_own_block(seeded):
    # The file was written on disk, outside the store: the catch-up finds it.
    status, body = await _answer(seeded, q="zebra rollout", mode="words")
    assert status == 200 and body["ids"] == []
    assert tools.NOTE_NOTEBOOK_BLOCK in body["context"]
    assert "[notebook:history/2026-01-03.md] recorded 2026-01-03 09:05" in body["context"]
    assert tools.NOTE_NO_WORDS not in body["context"]
    assert tools.NOTE_NO_ROW_WORDS in body["context"]


@pytest.mark.asyncio
async def test_none_is_said_only_after_the_rows_and_the_notebook_were_read(seeded):
    for mode in ("words", "latest"):
        status, body = await _answer(seeded, q="quokka", mode=mode)
        assert status == 200 and tools.NOTE_NO_WORDS in body["context"]
        assert tools.NOTE_NOTEBOOK_BLOCK not in body["context"]
    # A row and a notebook entry both hold "alpha": the rows come first.
    status, body = await _answer(seeded, q="alpha", mode="latest")
    assert body["ids"] == ["key:project.alpha"]
    assert body["context"].index("[memory:") < body["context"].index("[notebook:")


@pytest.mark.asyncio
async def test_exact_finds_an_identifier_only_the_notebook_holds(seeded):
    status, body = await _answer(seeded, q="PR 777", mode="exact")
    assert status == 200 and body["ids"] == []
    assert "[notebook:history/2026-01-03.md]" in body["context"]
    assert tools.NOTE_NOT_MENTIONED.format("") not in body["context"]
    status, body = await _answer(seeded, q="PR 888", mode="exact")
    assert "No stored memory mentions" in body["context"]


@pytest.mark.asyncio
async def test_meaning_and_browse_answer_from_the_rows_and_say_what_they_skipped(seeded):
    status, body = await _answer(seeded, q="project.", mode="browse")
    assert status == 200 and body["ids"] == ["key:project.alpha"]
    assert tools.NOTE_NOTEBOOK_NO_KEYS in body["context"]
    # The "meaning" model is not loaded in tests: the notebook line is the one under test.
    assert tools.NOTE_NOTEBOOK_NO_VECTORS not in body["context"]


@pytest.mark.asyncio
async def test_an_unreadable_notebook_index_refuses_instead_of_answering_none(seeded, monkeypatch):
    memory = seeded.state.context_builder.memory
    monkeypatch.setattr(memory, "index_row_count", lambda: 0)
    monkeypatch.setattr(memory, "rebuild_index", lambda: 0)
    for mode in ("words", "exact", "latest", "meaning", "browse"):
        status, body = await _answer(seeded, q="zebra", mode=mode)
        assert (status, body["code"]) == (503, "notebook_index_unavailable")
        assert "absence of results is not absence of memory" in body["error"]


@pytest.mark.asyncio
async def test_notebook_text_is_redacted_and_cut_like_a_row(seeded):
    memory = seeded.state.context_builder.memory
    (memory._history_dir / "2026-01-05.md").write_text(
        _daily(("10:00", "zebra " + "long sentence. " * 200)), encoding="utf-8"
    )
    status, body = await _answer(seeded, q="zebra", mode="words")
    assert status == 200 and "[cut]" in body["context"]


def test_meaning_says_the_notebook_was_not_compared(store):  # noqa: F811
    store.embed_fn = lambda text: [1.0, 0.0, 0.05]
    documents = [("/m/preferences.md", "prefers tabs")]
    reply = tools.run(store, "meaning", "tabs", None, str, lambda: iter(documents))
    assert tools.NOTE_NOTEBOOK_NO_VECTORS in reply["context"]
    assert tools.NOTE_NO_ROW_MEANING in reply["context"]
    # Without a notebook the rows are all of the memory, and say so.
    plain = tools.run(store, "meaning", "tabs", None, str)
    assert tools.NOTE_NOTEBOOK_NO_VECTORS not in plain["context"]
    assert tools.NOTE_NO_MEANING in plain["context"]


def test_entries_of_one_minute_list_the_later_one_in_the_file_first():
    found = _entries(
        [("/m/history/2026-01-03.md", _daily(*[("09:05", f"plan n{n}") for n in range(10)]))],
    )
    listed, more, _ = notebook.holding_words(found, ["plan"], 8)
    assert [e.text for e in listed][:2] == ["plan n9", "plan n8"] and more


def test_a_search_holds_one_document_and_a_bounded_set_of_matches_at_a_time():
    held: list[int] = []
    best = notebook._Newest(3)
    original = best.offer

    def offer(entry, rank=0):
        original(entry, rank)
        held.append(len(best._held))

    best.offer = offer  # type: ignore[method-assign]
    read: list[str] = []

    def documents():
        for day in range(1, 29):
            read.append(f"day {day}")
            yield f"/m/history/2026-02-{day:02d}.md", _daily(("09:00", f"plan {day}"))

    # Documents are pulled as the entries are tested, not read all first.
    stream = notebook.entries(documents(), NO_CHECK)
    first = next(stream)
    assert first.text == "plan 1" and read == ["day 1"]
    for entry in stream:
        best.offer(entry)
    best.offer(first)
    listed, more = best.result()
    assert [e.text for e in listed] == ["plan 28", "plan 27", "plan 26"] and more
    assert max(held) <= 2 * (3 + 1)


def test_a_titled_heading_and_a_titled_lead_line_stay_searchable():
    content = (
        "# 2026-01-03\n# Rollout notes\n\n#### 10:00 PR #777 rollout\nbody\n\n"
        "#### 11:00 UTC\nplain\n"
    )
    found = _entries([("/m/history/2026-01-03.md", content)])
    assert [(e.when, e.text) for e in found] == [
        ("2026-01-03", "# Rollout notes"),
        ("2026-01-03 10:00", "#### 10:00 PR #777 rollout\n\nbody"),
        ("2026-01-03 11:00", "plain"),
    ]


@pytest.mark.asyncio
async def test_a_notebook_with_no_files_answers_from_the_rows(env):
    memory = env.state.context_builder.memory
    for path in memory._memory_dir.glob("*.md"):
        path.unlink()
    assert env.tiers[""].set_semantic("project.alpha", "alpha row", 1, "user_explicit") is None
    status, body = await _answer(env, q="alpha", mode="words")
    assert (status, body["ids"]) == (200, ["key:project.alpha"])
    status, body = await _answer(env, q="quokka", mode="words")
    assert status == 200 and tools.NOTE_NO_WORDS in body["context"]


@pytest.mark.asyncio
async def test_a_file_the_index_cannot_be_updated_for_refuses_instead_of_answering_none(
    seeded, monkeypatch
):
    memory = seeded.state.context_builder.memory
    memory.catch_up_index()
    assert list(memory.iter_index_documents())  # the index is readable
    # An edit on disk, and an index that can be read but not written.
    day = memory._history_dir / "2026-01-03.md"
    day.write_text(_daily(("09:05", "decided on quokka rollout")), encoding="utf-8")
    monkeypatch.setattr(memory, "_write_index_row", lambda *_a, **_k: False)
    with pytest.raises(ValueError):
        memory.catch_up_index()
    for mode in ("words", "latest", "exact"):
        status, body = await _answer(seeded, q="quokka", mode=mode)
        assert (status, body["code"]) == (503, "notebook_index_unavailable")
