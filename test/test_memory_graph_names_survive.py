"""A topic keeps its name through forgets and moves while the rows that gave the
name remain, and loses it when they are gone: a forgotten memory's title or
words never stay on the graph as a topic's name."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np
from test_memory_graph_layout import _episode, _fact, _make_store, _topic

from kiro_crew import memory_graph_layout as gl
from kiro_crew.memory_graph_sidecar import LayoutSidecar, PlaceItem

#: Eight topics, each tagged with its own word that no other topic carries.
WORDS = ["otters", "zebras", "herons", "walruses", "badgers", "ferrets", "lemurs", "toucans"]
ROWS = 40


def _named(side: LayoutSidecar) -> dict[int, str]:
    return {c["id"]: c["label"] for c in side.clusters() if c["id"] >= 0 and c["label"]}


def _cluster_of(side: LayoutSidecar, rid: str) -> int:
    db = sqlite3.connect(side.path)
    try:
        return db.execute("SELECT cluster FROM nodes WHERE id = ?", (rid,)).fetchone()[0]
    finally:
        db.close()


def _tagged_store(tmp_path: Path) -> LayoutSidecar:
    rng = np.random.default_rng(11)
    store = tmp_path / "memory.db"
    db = _make_store(store)
    for t, word in enumerate(WORDS):
        for i, v in enumerate(_topic(rng, t, ROWS)):
            _episode(db, f"t{t}r{i}", v, tags=["kirocrew", word])
    # Rows that make "kirocrew" too common to name anything.
    for i in range(900):
        _fact(db, f"kirocrew.filler.f{i}", None)
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    gl.build_sidecar(store, side.path)
    return side


def _titled_store(tmp_path: Path) -> tuple[LayoutSidecar, dict[str, str]]:
    """One topic of rows that share no term: it is named by a memory's title."""
    rng = np.random.default_rng(5)
    store = tmp_path / "memory.db"
    db = _make_store(store)
    db.execute("ALTER TABLE episodic_memories ADD COLUMN text TEXT DEFAULT ''")
    texts = {
        f"w{i}": text
        for i, text in enumerate(
            [
                "Dentist appointment moved to Tuesday",
                "Bought paint for the garage door",
                "Renewed the passport online",
                "Called the plumber about the sink",
                "Booked train seats for March",
                "Returned the library books",
            ]
        )
    }
    for (rid, text), v in zip(texts.items(), _topic(rng, 0, len(texts))):
        db.execute(
            "INSERT INTO episodic_memories (id, embedding, tags, is_deleted, text) "
            "VALUES (?, ?, '[]', 0, ?)",
            (rid, v.tobytes(), text),
        )
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    gl.build_sidecar(store, side.path)
    return side, texts


def test_forgetting_100_memories_spread_over_named_topics_keeps_their_names(tmp_path) -> None:
    side = _tagged_store(tmp_path)
    before = _named(side)
    assert len(before) >= len(WORDS)
    # Every third memory of every topic: no topic loses all the rows its name came from.
    gone = [f"t{t}r{i}" for t in range(len(WORDS)) for i in range(0, ROWS, 3)][:100]
    assert len(gone) == 100
    side.remove(gone)
    assert _named(side) == before


def test_a_topic_named_by_a_memorys_title_loses_that_name_when_the_memory_is_forgotten(
    tmp_path,
) -> None:
    side, texts = _titled_store(tmp_path)
    (cid, name), *_ = _named(side).items()
    titled = [rid for rid, text in texts.items() if gl.topic_name([gl.memory_title(text)]) == name]
    assert titled, name
    side.remove(titled)
    assert _named(side).get(cid) != name
    assert name not in _named(side).values()


def test_a_topic_whose_memories_are_all_forgotten_has_no_name(tmp_path) -> None:
    side = _tagged_store(tmp_path)
    cid = _cluster_of(side, "t0r0")
    assert cid in _named(side)
    db = sqlite3.connect(side.path)
    try:
        members = [r for (r,) in db.execute("SELECT id FROM nodes WHERE cluster = ?", (cid,))]
    finally:
        db.close()
    side.remove(members)
    assert cid not in _named(side)


def test_a_topic_a_memory_leaves_keeps_its_name_while_the_rows_that_gave_it_remain(
    tmp_path,
) -> None:
    side = _tagged_store(tmp_path)
    rng = np.random.default_rng(3)
    old = _cluster_of(side, "t0r0")
    before = _named(side)
    assert old in before
    # Its vector changed: it now belongs with another topic.
    side.place([PlaceItem("t0r0", "episode", _topic(rng, 1, 1)[0].tobytes())])
    assert _cluster_of(side, "t0r0") != old
    assert _named(side).get(old) == before[old]


def test_a_topic_a_memory_leaves_loses_the_name_that_memorys_title_gave_it(tmp_path) -> None:
    side, texts = _titled_store(tmp_path)
    (cid, name), *_ = _named(side).items()
    titled = [rid for rid, text in texts.items() if gl.topic_name([gl.memory_title(text)]) == name]
    rng = np.random.default_rng(9)
    # Moved far, into a topic of its own.
    side.place([PlaceItem(titled[0], "episode", _topic(rng, 5, 1)[0].tobytes())])
    assert _cluster_of(side, titled[0]) != cid
    assert _named(side).get(cid) != name


def test_an_edited_memory_gives_its_topics_name_no_more(tmp_path) -> None:
    side, texts = _titled_store(tmp_path)
    (cid, name), *_ = _named(side).items()
    titled = [rid for rid, text in texts.items() if gl.topic_name([gl.memory_title(text)]) == name]
    assert titled, name
    # The memory that gave the title is edited: its vector goes until it is embedded again.
    store = tmp_path / "memory.db"
    db = sqlite3.connect(store)
    db.execute(
        "UPDATE episodic_memories SET embedding = NULL, text = 'Unrelated words' WHERE id IN "
        f"({','.join('?' * len(titled))})",
        titled,
    )
    db.commit()
    db.close()
    side.drop_edited_name_sources(store)
    assert _named(side).get(cid) != name


def test_a_name_s_sources_are_the_tokens_it_is_made_of() -> None:
    """A phrase names a topic alone ("Otter Den"): a second token picked with it
    is not a source. Both tokens of an "&" name are, whatever spelling the name
    gives them ("Kiro Crew" for ``kirocrew``)."""
    assert gl._topic_name_from(["otter-den", "pond"]) == ("Otter Den", ["otter-den"])
    assert gl._topic_name_from(["git", "rebase"]) == ("Git & Rebase", ["git", "rebase"])
    assert gl._topic_name_from(["kirocrew", "otters"])[1] == ["kirocrew", "otters"]
