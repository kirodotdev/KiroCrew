"""Behaviour of the server-side memory graph layout and its sidecar file."""

from __future__ import annotations

import json
import math
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from kiro_crew import memory_graph_layout as gl
from kiro_crew.memory_graph_sidecar import PAGE_CAP, LayoutSidecar, PlaceItem, _Model, _Slots
from kiro_crew.testing import synthetic_credentials

DIM = 32
EVERYWHERE: tuple[float, float, float, float] = (-1e9, -1e9, 1e9, 1e9)


def _unit(v: np.ndarray) -> np.ndarray:
    return (v / np.linalg.norm(v, axis=-1, keepdims=True)).astype(np.float32)


def _topic(rng: np.random.Generator, axis: int, n: int) -> np.ndarray:
    centre = np.zeros(DIM, np.float32)
    centre[axis] = 1.0
    return _unit(centre + 0.05 * rng.standard_normal((n, DIM)).astype(np.float32))


def _make_store(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE episodic_memories (
            id TEXT PRIMARY KEY, embedding BLOB, tags TEXT DEFAULT '[]', is_deleted INTEGER DEFAULT 0
        );
        CREATE TABLE semantic_memory (key TEXT PRIMARY KEY, embedding BLOB, is_deleted INTEGER DEFAULT 0);
        """)
    return db


def _episode(db: sqlite3.Connection, rid: str, vec: np.ndarray | None, tags=(), deleted=0) -> None:
    db.execute(
        "INSERT INTO episodic_memories VALUES (?, ?, ?, ?)",
        (rid, None if vec is None else vec.tobytes(), json.dumps(list(tags)), deleted),
    )


def _fact(db: sqlite3.Connection, key: str, vec: np.ndarray | None, deleted=0) -> None:
    db.execute(
        "INSERT INTO semantic_memory VALUES (?, ?, ?)",
        (key, None if vec is None else vec.tobytes(), deleted),
    )


@pytest.fixture
def two_topics(tmp_path: Path):
    """60 experiences about topic A, 60 about B. Topic A rows carry tags
    ``alpha0``..``alpha11`` (5 rows each, rare enough to place by), B ``beta*``."""
    rng = np.random.default_rng(3)
    store = tmp_path / "memory.db"
    db = _make_store(store)
    for i, v in enumerate(_topic(rng, 0, 60)):
        _episode(db, f"a{i}", v, tags=[f"alpha{i % 12}"])
    for i, v in enumerate(_topic(rng, 1, 60)):
        _episode(db, f"b{i}", v, tags=[f"beta{i % 12}"])
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    gl.build_sidecar(store, side.path)
    return side, rng, store


def _centre_of(side: LayoutSidecar, prefix: str) -> np.ndarray:
    ids = [i for i in side.ids_in_box(EVERYWHERE) if i.startswith(prefix) and i[1:].isdigit()]
    return np.array(list(side.positions(ids).values())).mean(0)


def _placed_by(side: LayoutSidecar, rid: str) -> str:
    db = sqlite3.connect(side.path)
    try:
        return db.execute("SELECT placed_by FROM nodes WHERE id = ?", (rid,)).fetchone()[0]
    finally:
        db.close()


def _nearer(xy, a, b) -> bool:
    xy = np.asarray(xy)
    return bool(np.linalg.norm(xy - a) < np.linalg.norm(xy - b))


# --- full build -----------------------------------------------------------


def test_build_lays_out_every_live_row(tmp_path: Path) -> None:
    rng = np.random.default_rng(1)
    store = tmp_path / "memory.db"
    db = _make_store(store)
    vecs = _unit(rng.standard_normal((40, DIM)).astype(np.float32))
    for i, v in enumerate(vecs):
        _episode(db, f"e{i}", v)
    _fact(db, "lesson.x", vecs[0])
    _fact(db, "project.acme.owner", None)
    _fact(db, "fact.gone", vecs[1], deleted=1)
    _episode(db, "old_model", np.zeros(DIM * 2, np.float32))
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    stats = gl.build_sidecar(store, side.path)

    ids = set(side.ids_in_box(EVERYWHERE))
    assert "fact.gone" not in ids
    assert {"lesson.x", "project.acme.owner", "old_model"} <= ids
    assert len(ids) == stats["n"] == 43
    assert stats["placed_by"][gl.PLACED_VECTOR] == 41
    assert sum(c["count"] for c in side.clusters()) == 43


@pytest.mark.parametrize("source", ["experience", "fact", "lesson", "tags", "key"])
@pytest.mark.parametrize("credential", ["aws", "github"])
@pytest.mark.parametrize("code", ["", "\x01", "\x1b[31m"], ids=["plain", "control", "colour"])
def test_topic_names_redact_before_transforming_content(
    tmp_path: Path, source: str, credential: str, code: str
) -> None:
    secret = {
        "aws": synthetic_credentials.aws_secret(),
        "github": synthetic_credentials.github_classic(),
    }[credential]
    # The credential as stored: plain, or with a terminal control code inside it.
    stored = secret[:10] + code + secret[10:]
    content = f"aws_secret_access_key = {stored}" if credential == "aws" else stored
    store = tmp_path / "memory.db"
    db = _make_store(store)
    try:
        vec = np.eye(1, DIM, dtype=np.float32)[0]
        if source in {"experience", "tags"}:
            _episode(db, "episode", vec, tags=[content] if source == "tags" else [])
        else:
            key = f"project.{content}.detail" if source == "key" else f"{source}.detail"
            _fact(db, key, vec)
        db.execute("ALTER TABLE episodic_memories ADD COLUMN text TEXT DEFAULT ''")
        db.execute("ALTER TABLE semantic_memory ADD COLUMN value_json TEXT DEFAULT ''")
        if source == "experience":
            db.execute("UPDATE episodic_memories SET text = ?", (content,))
        elif source in {"fact", "lesson"}:
            value = {"rule": content} if source == "lesson" else content
            db.execute("UPDATE semantic_memory SET value_json = ?", (json.dumps(value),))
        db.commit()
    finally:
        db.close()

    rows = gl.read_store(store)
    assert len(rows.ids) == 1
    scored, row_terms = gl.cluster_terms(
        {0: rows.ids}, rows.tokens, rows.texts, set(), lambda t: True
    )
    # Check extracted terms as well as the winning name: a safe winner alone can mask a leak.
    derived = [t for terms in row_terms.values() for t in terms]
    derived += [t for terms in scored.values() for t, _ in terms]
    derived += [gl.topic_name([gl.memory_title(text)]) for text in rows.texts.values()]
    side = LayoutSidecar(gl.sidecar_path(store))
    gl.build_sidecar(store, side.path)
    labels = [c["label"] for c in side.clusters()]
    assert len(labels) == 1
    derived += [label or "" for label in labels]
    # Phrase extraction can expose only a letter run from a mixed-case token.
    fragments = [part.lower() for part in re.findall(r"[A-Za-z]{4,}", secret)]
    assert fragments
    for text in derived:
        assert secret.lower() not in text.lower()
        assert not any(part in text.lower() for part in fragments), text


@pytest.mark.parametrize("source", ["experience", "tags"])
def test_topic_names_read_a_document_inside_a_text_as_the_memory_chain_does(
    tmp_path: Path, source: str
) -> None:
    # A text that is itself a JSON document goes through the chain every other graph
    # string goes through, which reads the document's strings, not its escapes.
    secret = synthetic_credentials.github_classic()
    document = json.dumps({"note": secret[:10] + "\x01" + secret[10:] + " opens the build host"})
    assert "\\u0001" in document
    store = tmp_path / "memory.db"
    db = _make_store(store)
    try:
        vec = np.eye(1, DIM, dtype=np.float32)[0]
        _episode(db, "episode", vec, tags=[document] if source == "tags" else [])
        db.execute("ALTER TABLE episodic_memories ADD COLUMN text TEXT DEFAULT ''")
        if source == "experience":
            db.execute("UPDATE episodic_memories SET text = ?", (document,))
        db.commit()
    finally:
        db.close()

    rows = gl.read_store(store)
    read = rows.texts["episode"] if source == "experience" else " ".join(rows.tokens["episode"])
    fragments = [part.lower() for part in re.findall(r"[A-Za-z]{4,}", secret)]
    assert fragments
    assert not any(part in read.lower() for part in fragments), read
    assert "build host" in read


#: A text the chain reads further than the plain filter does: a control character, an
#: invisible character that is not default-ignorable, or a JSON document.
def _needs_the_chain() -> dict[str, str]:
    secret = synthetic_credentials.github_classic()
    return {
        "control-character": f"key {secret[:20]}\x00{secret[20:]} done",
        "control-character-outside-ascii": f"\u5bc6\u94a5 {secret[:20]}\x00{secret[20:]} done",
        "invisible-character": f"key {secret[:20]}\ufff9{secret[20:]} done",
        "document": json.dumps({"note": secret[:10] + "\ufff9" + secret[10:] + " opens it"}),
        "document-after-blanks": " \n" + json.dumps([secret[:10] + "\ufff9" + secret[10:]]),
        "document-string": json.dumps(secret[:10] + "\ufff9" + secret[10:]),
    }


@pytest.mark.parametrize("name", sorted(_needs_the_chain()))
def test_a_text_the_chain_reads_further_is_not_read_by_the_plain_filter_alone(name: str) -> None:
    from kiro_crew import memory_graph_redact
    from kiro_crew.security import redact

    text = _needs_the_chain()[name]
    secret = synthetic_credentials.github_classic()
    # The plain filter leaves this text as written, so only the chain answers for it.
    assert redact(text) == text
    out = memory_graph_redact.scrub(text)
    assert out == memory_graph_redact._chain(text) != text
    assert secret[:10] not in out and secret[20:] not in out


@pytest.mark.parametrize(
    "text",
    [
        "We agreed on Thursday for the deploy review.",
        "\u4eca\u5929\u6211\u4eec\u8ba8\u8bba\u4e86\u90e8\u7f72\u8ba1\u5212\uff0c\u5468\u56db\u518d\u8bc4\u5ba1\u3002",
        "the deploy key is " + synthetic_credentials.github_classic() + " for the build host",
        "two lines\nand a\ttab, then caf\u00e9",
    ],
    ids=["prose", "chinese-prose", "prose-with-a-credential", "line-break-tab-accent"],
)
def test_a_text_the_chain_could_not_change_is_read_once(monkeypatch, text: str) -> None:
    # Most rows of a store: the plain filter's answer is the chain's, and a layout
    # build that reads every row does not run the chain's walk over them.
    from kiro_crew import memory_graph_redact
    from kiro_crew.security import redact

    expected = memory_graph_redact._chain(text)
    monkeypatch.setattr(memory_graph_redact, "_chain", lambda _text: pytest.fail("the chain ran"))
    assert memory_graph_redact.scrub(text) == redact(text) == expected


def test_the_plain_filter_answers_as_the_chain_where_it_reads_alone() -> None:
    # Every sample of the detectors' own corpus that holds no control character, no
    # invisible character and no document: one answer, whichever of the two reads it.
    from redaction_structured_cases import benign_cases, secret_cases

    from kiro_crew import memory_graph_redact
    from kiro_crew.terminal_safe import reads_as_written

    texts = [text for _, text, _, _ in secret_cases()] + [text for _, text in benign_cases()]
    alone = [
        text
        for text in texts
        if reads_as_written(text) and text.lstrip()[:1] not in memory_graph_redact._DOCUMENT_STARTS
    ]
    assert len(alone) > 100
    for text in alone:
        assert memory_graph_redact.scrub(text) == memory_graph_redact._chain(text), text


def test_a_tag_the_scrub_leaves_nothing_of_is_no_token() -> None:
    assert gl.row_tokens("row", "episode", ["\x07"]) == []
    assert gl.row_tokens("row", "episode", ["\x07", "ops"]) == ["ops"]


def test_similar_rows_are_laid_out_together(two_topics) -> None:
    side, *_ = two_topics
    a, b = _centre_of(side, "a"), _centre_of(side, "b")
    pos = side.positions(side.ids_in_box(EVERYWHERE))
    a_rows = [pos[f"a{i}"] for i in range(60)]
    assert sum(_nearer(xy, a, b) for xy in a_rows) >= 57


def test_a_cluster_spreads_its_rows_evenly_over_its_disc(two_topics) -> None:
    side, *_ = two_topics
    db = sqlite3.connect(side.path)
    try:
        discs = {cid: (x, y, r) for cid, x, y, r in db.execute("SELECT id, x, y, r FROM clusters")}
        rows = db.execute("SELECT cluster, x, y FROM nodes WHERE placed_by = 'vector'").fetchall()
    finally:
        db.close()
    inner = [
        math.hypot(x - discs[c][0], y - discs[c][1]) < discs[c][2] / math.sqrt(2)
        for c, x, y in rows
    ]
    # Even density: about half the rows lie in the inner half of the disc's area.
    assert 0.3 < sum(inner) / len(inner) < 0.7


def test_cluster_discs_keep_a_gap_between_them(two_topics) -> None:
    side, *_ = two_topics
    discs = [c for c in side.clusters() if c["id"] >= 0]
    for i, a in enumerate(discs):
        for b in discs[i + 1 :]:
            gap = math.hypot(a["x"] - b["x"], a["y"] - b["y"]) - a["r"] - b["r"]
            assert gap >= 0.1 * (a["r"] + b["r"])


def test_rows_without_a_vector_are_placed_by_their_tags(tmp_path: Path) -> None:
    rng = np.random.default_rng(4)
    store = tmp_path / "memory.db"
    db = _make_store(store)
    for i, v in enumerate(_topic(rng, 0, 40)):
        _episode(db, f"a{i}", v, tags=[f"alpha{i % 20}"])
    for i, v in enumerate(_topic(rng, 1, 40)):
        _episode(db, f"b{i}", v, tags=[f"beta{i % 20}"])
    _episode(db, "tagged-a", None, tags=["alpha3"])
    _episode(db, "tagged-b", None, tags=["beta3"])
    # Only link-holder shares a tag with a vector row; via-tagged-a shares one
    # with link-holder alone, so a second round places it.
    _episode(db, "link-holder", None, tags=["alpha5", "rare-link"])
    _episode(db, "via-tagged-a", None, tags=["rare-link"])
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    stats = gl.build_sidecar(store, side.path)

    a, b = _centre_of(side, "a"), _centre_of(side, "b")
    pos = side.positions(["tagged-a", "tagged-b", "via-tagged-a"])
    assert _nearer(pos["tagged-a"], a, b)
    assert _nearer(pos["tagged-b"], b, a)
    assert _nearer(pos["via-tagged-a"], a, b)
    assert stats["placed_by"][gl.PLACED_TOKENS] == 4


def test_facts_are_placed_by_their_key_namespace(tmp_path: Path) -> None:
    rng = np.random.default_rng(6)
    store = tmp_path / "memory.db"
    db = _make_store(store)
    for i, v in enumerate(_topic(rng, 0, 30)):
        _fact(db, f"project.acme.f{i}", v)
    for i, v in enumerate(_topic(rng, 1, 30)):
        _fact(db, f"project.zeta.f{i}", v)
    _fact(db, "project.acme.no_vector", None)
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    gl.build_sidecar(store, side.path)

    pos = side.positions(side.ids_in_box(EVERYWHERE))
    acme = np.mean([pos[f"project.acme.f{i}"] for i in range(30)], axis=0)
    zeta = np.mean([pos[f"project.zeta.f{i}"] for i in range(30)], axis=0)
    assert _nearer(pos["project.acme.no_vector"], acme, zeta)
    assert _placed_by(side, "project.acme.no_vector") == gl.PLACED_TOKENS


def test_rows_with_nothing_to_place_them_by_share_one_named_disc(tmp_path: Path) -> None:
    rng = np.random.default_rng(7)
    store = tmp_path / "memory.db"
    db = _make_store(store)
    for i, v in enumerate(_topic(rng, 0, 30)):
        _episode(db, f"a{i}", v)
    for i in range(3):
        _fact(db, f"orphan_ns.k{i}", None)
    _fact(db, "lesson.deadbeef", None)
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    stats = gl.build_sidecar(store, side.path)
    assert stats["placed_by"][gl.PLACED_BAND] == 4

    # One disc a user can read, not a ring of raw keys.
    rest = [c for c in side.clusters() if c["id"] < 0]
    assert [(c["label"], c["count"]) for c in rest] == [(gl.NO_TOPIC_LABEL, 4)]
    disc = rest[0]
    pos = side.positions(["orphan_ns.k0", "orphan_ns.k1", "orphan_ns.k2", "lesson.deadbeef"])
    for x, y in pos.values():
        assert math.hypot(x - disc["x"], y - disc["y"]) <= disc["r"] + 1e-6


def test_each_cluster_is_named_by_its_most_distinctive_tag(tmp_path: Path) -> None:
    rng = np.random.default_rng(9)
    store = tmp_path / "memory.db"
    db = _make_store(store)
    for i, v in enumerate(_topic(rng, 0, 40)):
        _episode(db, f"a{i}", v, tags=["kirocrew", "otters"])
    for i, v in enumerate(_topic(rng, 1, 40)):
        _episode(db, f"b{i}", v, tags=["kirocrew", "zebras"])
    # Rows that make "kirocrew" too common to name anything.
    for i in range(900):
        _fact(db, f"kirocrew.filler.f{i}", None)
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    gl.build_sidecar(store, side.path)

    pos = side.positions([f"a{i}" for i in range(40)] + [f"b{i}" for i in range(40)])
    sdb = sqlite3.connect(side.path)
    labels = dict(sdb.execute("SELECT id, label FROM clusters WHERE id >= 0"))
    node_cluster = dict(sdb.execute("SELECT id, cluster FROM nodes"))
    sdb.close()
    a_labels = {labels.get(node_cluster[f"a{i}"]) for i in range(40)}
    b_labels = {labels.get(node_cluster[f"b{i}"]) for i in range(40)}
    assert a_labels == {"Otters"}
    assert b_labels == {"Zebras"}
    assert len(pos) == 80


def test_bot_store_views_are_read(tmp_path: Path) -> None:
    rng = np.random.default_rng(8)
    store = tmp_path / "memory.db"
    db = sqlite3.connect(store)
    db.executescript("""
        CREATE TABLE memory_items (
            id TEXT PRIMARY KEY, kind TEXT, key TEXT, embedding BLOB,
            tags TEXT DEFAULT '[]', is_deleted INTEGER DEFAULT 0
        );
        CREATE VIEW episodic_memories AS
            SELECT id, embedding, tags, is_deleted FROM memory_items WHERE kind = 'episode';
        CREATE VIEW semantic_memory AS
            SELECT key, embedding, is_deleted FROM memory_items WHERE kind IN ('fact', 'directive');
        """)
    for i, v in enumerate(_topic(rng, 0, 20)):
        db.execute(
            "INSERT INTO memory_items VALUES (?, 'episode', NULL, ?, '[]', 0)",
            (f"e{i}", v.tobytes()),
        )
    db.execute("INSERT INTO memory_items VALUES ('x', 'directive', 'lesson.1', NULL, '[]', 0)")
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    stats = gl.build_sidecar(store, side.path)
    assert stats["n"] == 21
    assert "lesson.1" in side.ids_in_box(EVERYWHERE, kinds=["lesson"])


# --- incremental placement --------------------------------------------------


def test_new_row_with_a_vector_lands_with_its_topic_and_nothing_else_moves(two_topics) -> None:
    side, rng, _ = two_topics
    before = side.positions(side.ids_in_box(EVERYWHERE))
    vec = _topic(rng, 0, 1)[0]
    placed = side.place([PlaceItem("new-a", "episode", vec.tobytes())])

    assert _nearer(placed["new-a"], _centre_of(side, "a"), _centre_of(side, "b"))
    assert side.positions(list(before)) == before
    assert side.meta()["incr_count"] == 1


def test_new_row_lands_where_a_full_build_puts_it(two_topics) -> None:
    """The cluster map reproduces the build: a row placed again with its own
    vector lands within a few dots of where the build put it. The build moves
    each row from its map position onto the nearest free slot of the disc's
    sunflower (:func:`gl.sunflower_fit`), which a single new row cannot take,
    so "next to" is measured in slots: the mean distance between neighbours."""
    side, _, store = two_topics
    centres = {c["id"]: np.array([c["x"], c["y"]]) for c in side.clusters()}
    sdb = sqlite3.connect(side.path)
    rows = sdb.execute("SELECT id, x, y, cluster FROM nodes WHERE id LIKE 'a%'").fetchall()
    sdb.close()
    # The row farthest from its cluster's centre: a map that ignored the row's
    # own offset would put it at the centre instead.
    rid, x, y, cid = max(rows, key=lambda r: np.linalg.norm(np.array(r[1:3]) - centres[r[3]]))
    built = np.array([x, y])
    offset = np.linalg.norm(built - centres[cid])
    assert offset > 0

    db = sqlite3.connect(store)
    blob = db.execute("SELECT embedding FROM episodic_memories WHERE id = ?", (rid,)).fetchone()[0]
    db.close()
    placed = np.array(side.place([PlaceItem(rid, "episode", blob)])[rid])
    assert np.linalg.norm(placed - built) < 3 * gl.SLOT_SPACING


def test_new_row_without_a_vector_is_placed_by_its_tags(two_topics) -> None:
    side, *_ = two_topics
    placed = side.place([PlaceItem("tag-only", "episode", None, tags=["beta4"])])
    assert _nearer(placed["tag-only"], _centre_of(side, "b"), _centre_of(side, "a"))
    assert _placed_by(side, "tag-only") == gl.PLACED_TOKENS


def test_backfilled_vector_moves_a_tag_placed_row_to_its_topic(two_topics) -> None:
    side, rng, _ = two_topics
    side.place([PlaceItem("late", "episode", None, tags=["beta4"])])
    assert _placed_by(side, "late") == gl.PLACED_TOKENS
    moved = side.place(
        [PlaceItem("late", "episode", _topic(rng, 0, 1)[0].tobytes(), tags=["beta4"])]
    )
    assert side.ids_in_box(EVERYWHERE).count("late") == 1
    assert _nearer(moved["late"], _centre_of(side, "a"), _centre_of(side, "b"))
    assert _placed_by(side, "late") == gl.PLACED_VECTOR


def _empty_slots(side: LayoutSidecar, cid: int) -> int:
    """Slots of topic *cid*'s sunflower with no row of it within half a spacing."""
    n = side.meta()["slots"][str(cid)]
    c = next(c for c in side.clusters() if c["id"] == cid)
    slots = gl.sunflower_disc(n, c["r"]) + np.array([c["x"], c["y"]])
    every = side.placed(side.ids_in_box(EVERYWHERE)).values()
    pts = np.array([(x, y) for x, y, k in every if k == cid])
    tol = 0.5 * math.sqrt(math.pi) * c["r"] / math.sqrt(n)
    d = np.sqrt(((slots[:, None, :] - pts[None, :, :]) ** 2).sum(-1)).min(1)
    return int((d > tol).sum())


def _blob(store: Path, rid: str) -> bytes:
    db = sqlite3.connect(store)
    try:
        row = db.execute("SELECT embedding FROM episodic_memories WHERE id = ?", (rid,))
        return row.fetchone()[0]
    finally:
        db.close()


def test_rows_placed_again_in_their_topic_leave_no_empty_slot(two_topics) -> None:
    side, _, store = two_topics
    every = side.placed(side.ids_in_box(EVERYWHERE))
    cid = every["a0"][2]
    members = sorted(i for i, (_, _, k) in every.items() if k == cid)
    assert _empty_slots(side, cid) == 0
    moved = members[:5]
    placed = side.place([PlaceItem(rid, "episode", _blob(store, rid)) for rid in moved])

    now = side.placed(list(placed))
    assert all(now[rid][2] == cid for rid in moved)
    after = side.placed(side.ids_in_box(EVERYWHERE)).values()
    assert sum(k == cid for _, _, k in after) == len(members)
    assert _empty_slots(side, cid) == 0


def test_the_slot_a_row_leaves_for_another_topic_is_taken_next(two_topics) -> None:
    side, rng, store = two_topics
    cid = side.placed(["a0"])["a0"][2]
    side.place([PlaceItem("a0", "episode", _topic(rng, 1, 1)[0].tobytes())])
    assert side.placed(["a0"])["a0"][2] != cid
    assert _empty_slots(side, cid) == 1

    side.place([PlaceItem("new-a", "episode", _blob(store, "a0"))])
    assert side.placed(["new-a"])["new-a"][2] == cid
    assert _empty_slots(side, cid) == 0


def test_a_slot_two_rows_share_stays_taken_when_one_leaves() -> None:
    """An overflow row on a taken slot: re-placing it frees that slot only for
    itself, so it takes the slot a row left, not its neighbour's."""
    r = math.sqrt(3) * gl.DISC_UNIT
    slots = gl.sunflower_disc(3, r)
    over = slots[0] + 0.1
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE nodes (id TEXT, x REAL, y REAL, cluster INTEGER)")
    db.executemany(
        "INSERT INTO nodes VALUES (?, ?, ?, 0)",
        [("s0", *slots[0]), ("s1", *slots[1]), ("over", *over)],
    )
    model = _Model((0, 0), None, [gl.Cluster(0, 0.0, 0.0, r, 3, "t")], {})
    side = _Slots(db, model, {"0": 3})
    # The row on slot 2 is placed again (the batch reads the disc without it).
    assert np.allclose(side.take(0, *slots[2]), slots[2])
    side.release(0, *slots[1])  # the row on slot 1 leaves for another topic
    side.release(0, *over)
    assert np.allclose(side.take(0, *over), slots[1])
    db.close()


def test_row_with_nothing_to_place_it_by_stays_inside_the_layout(two_topics) -> None:
    side, *_ = two_topics
    pos = side.positions(side.ids_in_box(EVERYWHERE))
    inner = max(np.hypot(*xy) for xy in pos.values())
    placed = side.place([PlaceItem("lesson.abc", "lesson", None)])
    # A file with no no-topic disc puts it in a topic's disc, not off the shape.
    assert np.hypot(*placed["lesson.abc"]) < inner
    assert _placed_by(side, "lesson.abc") == gl.PLACED_BAND


def test_a_store_still_embedding_keeps_one_round_shape(tmp_path: Path) -> None:
    """Rows waiting for their vector, with no tag another row shares, fill the
    no-topic disc; it sits inside the topics' round outline, never beside it."""
    rng = np.random.default_rng(11)
    store = tmp_path / "memory.db"
    db = _make_store(store)
    for axis in range(12):
        for i, v in enumerate(_topic(rng, axis, 40)):
            _episode(db, f"t{axis}_{i}", v)
    # Half the store has no vector yet and nothing to place it by.
    for i in range(480):
        _fact(db, f"pending{i}.k", None)
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    gl.build_sidecar(store, side.path)
    pos = side.positions(side.ids_in_box(EVERYWHERE))
    vec = np.array([xy for rid, xy in pos.items() if rid.startswith("t")])
    centre = vec.mean(0)
    reach = float(np.hypot(*(vec - centre).T).max())
    pending = np.array([xy for rid, xy in pos.items() if rid.startswith("pending")])
    assert len(pending) == 480
    assert float(np.hypot(*(pending - centre).T).max()) <= reach * 1.05


def test_a_forgotten_row_takes_its_filed_redactions_with_it(two_topics) -> None:
    side, *_ = two_topics

    def filed(rid: str) -> int:
        db = sqlite3.connect(side.path)
        try:
            return db.execute("SELECT count(*) FROM redacted WHERE node = ?", (rid,)).fetchone()[0]
        finally:
            db.close()

    # The build files each node's redacted id (and label, when the store has text).
    assert filed("a0") >= 1
    side.remove(["a0"])
    assert filed("a0") == 0
    assert filed("a1") >= 1
    # A read still in flight files nothing for the memory a reconcile just forgot.
    side.redacted_put([("a0", "label", b"k", "v")])
    assert filed("a0") == 0


def test_forgetting_the_memory_a_topic_is_named_after_drops_that_name(two_topics) -> None:
    side, *_ = two_topics
    db = sqlite3.connect(side.path)
    try:
        (cid,) = db.execute("SELECT cluster FROM nodes WHERE id = 'a0'").fetchone()
        # A weak topic takes the short title of its most typical memory (_label_clusters).
        db.execute("UPDATE clusters SET label = 'Dentist on Tuesday' WHERE id = ?", (cid,))
        db.commit()
    finally:
        db.close()
    before = {c["id"]: c for c in side.clusters()}
    assert before[cid]["label"] == "Dentist on Tuesday"
    incr = side.meta()["incr_count"]

    side.remove(["a0"])

    after = {c["id"]: c for c in side.clusters()}
    assert after[cid]["label"] is None
    assert "Dentist on Tuesday" not in [c["label"] for c in after.values()]
    # The topic stays, one memory smaller, and the forget counts toward the next build.
    assert after[cid]["count"] == before[cid]["count"] - 1
    assert side.meta()["incr_count"] == incr + 1
    # Every topic the forget did not touch keeps its name.
    assert {i: c["label"] for i, c in after.items() if i != cid} == {
        i: c["label"] for i, c in before.items() if i != cid
    }


def test_a_memory_that_moves_topic_takes_the_old_topics_name_with_it(two_topics) -> None:
    side, rng, _ = two_topics

    def cluster_of(rid: str) -> int:
        db = sqlite3.connect(side.path)
        try:
            return db.execute("SELECT cluster FROM nodes WHERE id = ?", (rid,)).fetchone()[0]
        finally:
            db.close()

    old = cluster_of("a0")
    db = sqlite3.connect(side.path)
    try:
        db.execute("UPDATE clusters SET label = 'Dentist on Tuesday' WHERE id = ?", (old,))
        db.commit()
    finally:
        db.close()
    # Its vector changed: it now belongs with topic B.
    side.place([PlaceItem("a0", "episode", _topic(rng, 1, 1)[0].tobytes())])
    assert cluster_of("a0") != old
    side.remove(["a0"])
    assert "Dentist on Tuesday" not in [c["label"] for c in side.clusters()]


def test_a_file_from_before_forgets_cleared_names_is_rebuilt_once(two_topics) -> None:
    side, *_ = two_topics
    assert side.meta()[gl.FORGET_CLEARS_NAMES] == 1
    assert not side.needs_rebuild(DIM)
    db = sqlite3.connect(side.path)
    try:
        db.execute("UPDATE clusters SET label = 'Dentist on Tuesday' WHERE id >= 0")
        db.commit()
    finally:
        db.close()
    named = side.clusters()
    assert all(c["label"] == "Dentist on Tuesday" for c in named if c["id"] >= 0)
    db = sqlite3.connect(side.path)
    try:
        db.execute("DELETE FROM meta WHERE key = ?", (gl.FORGET_CLEARS_NAMES,))
        db.commit()
    finally:
        db.close()
    # It may name a topic after a memory forgotten since; it still serves meanwhile,
    # with its topics unnamed until the rebuild lands.
    assert side.meta() is not None
    assert side.needs_rebuild(DIM)
    assert side.needs_rebuild(DIM, hold_drift=True)
    served = side.clusters()
    assert served and all(c["label"] is None for c in served if c["id"] >= 0)
    assert [c["count"] for c in served] == [c["count"] for c in named]


def test_drift_waits_while_the_store_is_still_embedding(two_topics) -> None:
    side, rng, _ = two_topics
    batch = int(120 * gl.REBUILD_DRIFT) + 1
    vecs = _topic(rng, 0, batch)
    side.place([PlaceItem(f"n{i}", "episode", v.tobytes()) for i, v in enumerate(vecs)])
    assert side.needs_rebuild(DIM)
    assert not side.needs_rebuild(DIM, hold_drift=True)
    # A width change still rebuilds at once.
    assert side.needs_rebuild(DIM * 2, hold_drift=True)


def test_row_of_another_width_falls_back_to_its_tags(two_topics) -> None:
    side, *_ = two_topics
    wide = np.zeros(DIM * 2, np.float32).tobytes()
    placed = side.place([PlaceItem("wide", "episode", wide, tags=["alpha2"])])
    assert _nearer(placed["wide"], _centre_of(side, "a"), _centre_of(side, "b"))
    assert _placed_by(side, "wide") == gl.PLACED_TOKENS


def test_replacing_a_linked_node_drops_only_its_incident_links(two_topics) -> None:
    side, rng, _ = two_topics
    ids = side.ids_in_box(EVERYWHERE)
    before = side.links(ids)
    rid = next(
        i
        for i, links in sorted(before.items())
        if any(other < i for other, _ in links) and any(other > i for other, _ in links)
    )
    expected = {
        i: [(other, sim) for other, sim in links if other != rid]
        for i, links in before.items()
        if i != rid and any(other != rid for other, _ in links)
    }
    assert expected

    side.place([PlaceItem(rid, "episode", _topic(rng, 1, 1)[0].tobytes())])

    assert rid in side.positions([rid])
    assert side.links(ids) == expected


def test_links_across_query_chunks_are_returned_once(two_topics, monkeypatch) -> None:
    side, *_ = two_topics
    ids = side.ids_in_box(EVERYWHERE)
    expected = side.links(ids)
    assert expected
    assert all(len(links) == len(set(links)) for links in expected.values())
    monkeypatch.setattr("kiro_crew.memory_graph_sidecar._IN_CHUNK", 1)

    assert side.links(ids) == expected


def test_removed_rows_leave_the_layout_and_their_cluster_count(two_topics) -> None:
    side, *_ = two_topics
    total = sum(c["count"] for c in side.clusters())
    side.remove(["a1", "b2", "not-there"])
    assert not {"a1", "b2"} & set(side.ids_in_box(EVERYWHERE))
    assert sum(c["count"] for c in side.clusters()) == total - 2


# --- box queries ------------------------------------------------------------


def test_box_pages_cover_every_node_once_heaviest_first(two_topics) -> None:
    side, *_ = two_topics
    ids = side.ids_in_box(EVERYWHERE)
    side.set_weights({i: (n % 7) / 7 for n, i in enumerate(ids)})

    seen: list[str] = []
    weights: list[float] = []
    cursor = None
    for _ in range(len(ids)):  # one page per node at most, so a stuck cursor fails
        page, cursor = side.nodes_in_box(EVERYWHERE, limit=13, cursor=cursor)
        assert len(page) <= 13
        seen += [n["id"] for n in page]
        weights += [n["weight"] for n in page]
        if cursor is None:
            break
    assert cursor is None
    assert sorted(seen) == sorted(ids)
    assert weights == sorted(weights, reverse=True)


def test_a_cursor_from_older_weights_reads_the_box_again(two_topics) -> None:
    side, *_ = two_topics
    ids = side.ids_in_box(EVERYWHERE)
    side.set_weights({i: n / len(ids) for n, i in enumerate(ids)})
    first, cursor = side.nodes_in_box(EVERYWHERE, limit=13)
    assert cursor is not None
    # A decay-rate change reverses the order: the old cursor's position would
    # skip every row that moved above it.
    side.set_weights({i: 1 - n / len(ids) for n, i in enumerate(ids)})

    seen = [n["id"] for n in first]
    for _ in range(len(ids)):
        page, cursor = side.nodes_in_box(EVERYWHERE, limit=13, cursor=cursor)
        seen += [n["id"] for n in page]
        if cursor is None:
            break
    assert cursor is None
    assert set(seen) == set(ids)


@pytest.mark.parametrize("rowid", [10**20, -(10**20), 2**63, -(2**63) - 1])
def test_a_cursor_row_id_past_the_sqlite_integer_range_is_malformed(two_topics, rowid) -> None:
    side, *_ = two_topics
    _first, cursor = side.nodes_in_box(EVERYWHERE, limit=13)
    assert cursor is not None
    gen, weight, _rowid = cursor.split(":", 2)
    with pytest.raises(ValueError):
        side.nodes_in_box(EVERYWHERE, limit=13, cursor=f"{gen}:{weight}:{rowid}")


def test_a_cursor_row_id_at_the_integer_edges_still_pages(two_topics) -> None:
    side, *_ = two_topics
    _first, cursor = side.nodes_in_box(EVERYWHERE, limit=13)
    assert cursor is not None
    gen, weight, _rowid = cursor.split(":", 2)
    for rowid in (-(2**63), 2**63 - 1):
        side.nodes_in_box(EVERYWHERE, limit=13, cursor=f"{gen}:{weight}:{rowid}")


def test_box_page_is_capped(two_topics) -> None:
    side, *_ = two_topics
    page, _ = side.nodes_in_box(EVERYWHERE, limit=10**9)
    assert len(page) == min(PAGE_CAP, len(side.ids_in_box(EVERYWHERE)))


def test_box_select_returns_nodes_a_client_never_loaded(two_topics) -> None:
    side, *_ = two_topics
    first_page, _ = side.nodes_in_box(EVERYWHERE, limit=5)
    every = side.ids_in_box(EVERYWHERE)
    assert len(every) == 120 > len(first_page)

    pos = side.positions(every)
    a_xy = np.array([pos[f"a{i}"] for i in range(60)])
    box = (*a_xy.min(0), *a_xy.max(0))
    assert {f"a{i}" for i in range(60)} <= set(side.ids_in_box(box))


def test_kind_filter_applies_to_box_queries(two_topics) -> None:
    side, rng, _ = two_topics
    side.place([PlaceItem("lesson.n", "lesson", _topic(rng, 0, 1)[0].tobytes())])
    assert side.ids_in_box(EVERYWHERE, kinds=["lesson"]) == ["lesson.n"]
    page, _ = side.nodes_in_box(EVERYWHERE, kinds=["lesson"])
    assert [n["id"] for n in page] == ["lesson.n"]


def test_rows_missing_from_the_file_are_reported(two_topics) -> None:
    side, *_ = two_topics
    assert side.missing(["a0", "written-during-rebuild"]) == ["written-during-rebuild"]


# --- rebuild triggers and file trust ----------------------------------------


def test_drift_past_threshold_asks_for_a_rebuild(two_topics) -> None:
    side, rng, _ = two_topics
    assert not side.needs_rebuild(DIM)
    batch = int(120 * gl.REBUILD_DRIFT) + 1
    vecs = _topic(rng, 0, batch)
    side.place([PlaceItem(f"n{i}", "episode", v.tobytes()) for i, v in enumerate(vecs)])
    assert side.needs_rebuild(DIM)


def test_width_change_asks_for_a_rebuild(two_topics) -> None:
    side, *_ = two_topics
    assert side.needs_rebuild(DIM * 2)


def test_a_layout_built_on_an_empty_store_rebuilds_once_memories_arrive(tmp_path: Path) -> None:
    store = tmp_path / "memory.db"
    _make_store(store).close()
    side = LayoutSidecar(gl.sidecar_path(store))
    gl.build_sidecar(store, side.path)
    assert not side.needs_rebuild(None)

    vec = _topic(np.random.default_rng(5), 0, 1)[0]
    assert side.needs_rebuild(DIM)
    side.place([PlaceItem("late", "episode", vec.tobytes())])
    assert side.needs_rebuild(None)


def test_missing_corrupt_or_old_file_is_not_trusted(tmp_path: Path, two_topics) -> None:
    assert LayoutSidecar(tmp_path / "absent.sqlite").needs_rebuild()
    bad = tmp_path / "bad.sqlite"
    bad.write_bytes(b"not a database")
    assert LayoutSidecar(bad).meta() is None

    side, *_ = two_topics
    db = sqlite3.connect(side.path)
    db.execute("UPDATE meta SET value = '1' WHERE key = 'version'")
    db.commit()
    db.close()
    assert side.needs_rebuild()


def test_a_layout_of_version_15_is_not_served(two_topics) -> None:
    # A version 15 file must not serve topic names: it is rebuilt.
    side, *_ = two_topics
    db = sqlite3.connect(side.path)
    db.execute("UPDATE meta SET value = '15' WHERE key = 'version'")
    db.commit()
    db.close()
    assert side.meta() is None
    assert side.needs_rebuild()


def _page_size(head: bytes) -> int:
    size = int.from_bytes(head[16:18], "big")
    return 65536 if size == 1 else size


def _root_pages(path: Path) -> dict[str, int]:
    """Each table's and index's root page in the SQLite file at *path*."""
    db = sqlite3.connect(path)
    try:
        return dict(db.execute("SELECT name, rootpage FROM sqlite_schema WHERE rootpage > 0"))
    finally:
        db.close()


def _leaf_under(path: Path, page: int) -> int:
    """A leaf page of the b-tree rooted at *page*: its right-most child, followed down."""
    data = path.read_bytes()
    size = _page_size(data)
    # 0x0A and 0x0D mark an index and a table leaf; an interior page names its
    # right-most child at byte 8.
    while data[(page - 1) * size] not in (0x0A, 0x0D):
        at = (page - 1) * size + 8
        page = int.from_bytes(data[at : at + 4], "big")
    return page


def _smash(path: Path, page: int) -> None:
    """Write bytes no b-tree page holds over page *page* of the SQLite file at
    *path*, in place, as a failing disk or a torn copy can leave it."""
    with open(path, "r+b") as f:
        size = _page_size(f.read(100))
        f.seek((page - 1) * size)
        f.write(bytes((i * 37 + 11) % 256 for i in range(size)))


def test_a_page_damaged_past_the_meta_table_makes_the_file_unusable(
    tmp_path: Path, two_topics
) -> None:
    side, *_ = two_topics
    roots = _root_pages(side.path)
    # The meta table's own page is not here: a file whose meta does not read is
    # already unusable.
    pages = {name: page for name, page in roots.items() if name != "meta"}
    pages["a leaf of nodes"] = _leaf_under(side.path, roots["nodes"])
    assert pages["a leaf of nodes"] != roots["nodes"]
    for name, page in pages.items():
        damaged = LayoutSidecar(tmp_path / f"damaged-{page}.sqlite")
        shutil.copy(side.path, damaged.path)
        _smash(damaged.path, page)
        assert damaged.meta() is not None, name
        assert damaged.find_damage(), name
        assert damaged.meta() is None and damaged.needs_rebuild(), name
    assert not side.find_damage()
    assert side.meta() is not None and not side.needs_rebuild(DIM)


def test_an_index_out_of_step_with_its_table_makes_the_file_unusable(two_topics) -> None:
    side, *_ = two_topics
    page = _root_pages(side.path)["idx_nodes_x"]
    old = side.path.read_bytes()
    size = _page_size(old)
    db = sqlite3.connect(side.path)
    db.execute("UPDATE nodes SET x = x + 0.5")
    db.commit()
    db.close()
    # A torn copy: the index on x (one leaf page) from before the write, the rest after it.
    assert old[(page - 1) * size] == side.path.read_bytes()[(page - 1) * size] == 0x0A
    with open(side.path, "r+b") as f:
        f.seek((page - 1) * size)
        f.write(old[(page - 1) * size : page * size])
    assert side.meta() is not None and side.find_damage()
    assert side.meta() is None and side.needs_rebuild()


def test_each_file_is_checked_once_and_again_only_when_asked(tmp_path: Path, two_topics) -> None:
    side, _rng, store = two_topics
    assert not side.find_damage()
    # Damaged in place after its check: the same file, so it is not read again...
    _smash(side.path, _root_pages(side.path)["nodes"])
    assert not side.find_damage()
    assert side.meta() is not None
    # ...until asked again, as a forced pass or a pass that failed on SQLite asks.
    assert side.find_damage(again=True)
    assert side.meta() is None and side.needs_rebuild()
    # Found once: a file that reads as unusable is not checked again.
    assert not side.find_damage(again=True)
    # A finished build replaces it, and is a new file to check.
    built = tmp_path / "rebuild.sqlite"
    gl.build_sidecar(store, built)
    side.adopt(built)
    assert side.meta() is not None and not side.needs_rebuild(DIM)
    assert not side.find_damage()


def test_a_file_whose_meta_does_not_read_is_rebuilt_unchecked(tmp_path: Path, two_topics) -> None:
    side, *_ = two_topics
    data = side.path.read_bytes()
    empty = LayoutSidecar(tmp_path / "empty.sqlite")
    empty.path.write_bytes(b"")
    short = LayoutSidecar(tmp_path / "short.sqlite")
    short.path.write_bytes(data[: len(data) // 2 // _page_size(data) * _page_size(data)])
    old = LayoutSidecar(tmp_path / "old.sqlite")
    shutil.copy(side.path, old.path)
    db = sqlite3.connect(old.path)
    db.execute("UPDATE meta SET value = '1' WHERE key = 'version'")
    db.commit()
    db.close()
    for unusable in (empty, short, old):
        assert unusable.meta() is None, unusable.path.name
        assert not unusable.find_damage(), unusable.path.name
        assert unusable.needs_rebuild(), unusable.path.name


def test_a_check_that_cannot_take_the_files_lock_finds_nothing(two_topics, monkeypatch) -> None:
    from kiro_crew._sqlite_compat import sqlite3 as layout_sqlite

    side, *_ = two_topics
    # The layout's own SQLite library, so the two connections see each other's locks.
    holder = layout_sqlite.connect(str(side.path), isolation_level=None)
    opened: list[object] = []
    connect = side._connect

    def connect_then_lock():
        db = connect()
        opened.append(db)
        if len(opened) == 2:
            # The check's own connection (the first read the meta): another writer
            # holds the file now, and this connection does not wait for it.
            holder.execute("BEGIN EXCLUSIVE")
            db.execute("PRAGMA busy_timeout = 0")
        return db

    monkeypatch.setattr(side, "_connect", connect_then_lock)
    try:
        assert not side.find_damage()
    finally:
        if holder.in_transaction:
            holder.execute("ROLLBACK")
        holder.close()
    assert len(opened) == 2
    assert side.meta() is not None and not side.needs_rebuild(DIM)
    # A check that could not answer is not taken as sound: the next one reads the file.
    _smash(side.path, _root_pages(side.path)["nodes"])
    assert side.find_damage()


def test_a_file_cut_short_under_its_check_is_found_damaged(two_topics, monkeypatch) -> None:
    side, *_ = two_topics
    data = side.path.read_bytes()
    half = len(data) // 2 // _page_size(data) * _page_size(data)
    opened: list[object] = []
    connect = side._connect

    def connect_then_cut():
        db = connect()
        opened.append(db)
        if len(opened) == 2:
            # Between its meta read and its check: SQLite stops the check itself.
            with open(side.path, "r+b") as f:
                f.truncate(half)
        return db

    monkeypatch.setattr(side, "_connect", connect_then_cut)
    assert side.find_damage()
    assert side.meta() is None and side.needs_rebuild()


def test_adopt_swaps_in_a_finished_build(tmp_path: Path, two_topics) -> None:
    side, rng, store = two_topics
    side.place([PlaceItem("new", "episode", _topic(rng, 0, 1)[0].tobytes())])
    assert side.meta()["incr_count"] == 1
    assert side.meta()["positions"] == 1

    built = tmp_path / "rebuild.sqlite"
    gl.build_sidecar(store, built)
    side.adopt(built)
    assert side.meta()["incr_count"] == 0
    assert side.meta()["positions"] == 0
    assert side.revision() == f"{side.meta()['built_at']}.0"
    assert side.place([]) == {}
    assert side.meta()["positions"] == 0
    assert not built.exists()
    # Placement after the swap uses the new file's maps.
    assert side.place([PlaceItem("after", "episode", _topic(rng, 1, 1)[0].tobytes())])


def test_adopt_retries_a_windows_sharing_violation(tmp_path: Path, monkeypatch) -> None:
    from windows_sim import replace_sharing_violation

    from kiro_crew import atomic_write, platform_compat

    built = tmp_path / "build.sqlite"
    built.write_bytes(b"finished layout")
    side = LayoutSidecar(tmp_path / "graph_layout.sqlite")
    side.path.write_bytes(b"previous layout")
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
    with replace_sharing_violation(match="graph_layout.sqlite", times=2) as attempts:
        side.adopt(built)
    assert attempts["n"] == 3
    assert side.path.read_bytes() == b"finished layout"
    assert not built.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_layout_file_is_owner_only(two_topics) -> None:
    side, *_ = two_topics
    assert stat.S_IMODE(side.path.stat().st_mode) == 0o600


def test_a_vector_of_another_width_keeps_its_fingerprint(tmp_path: Path) -> None:
    store = tmp_path / "memory.db"
    db = _make_store(store)
    rng = np.random.default_rng(9)
    for i, v in enumerate(_topic(rng, 0, 20)):
        _episode(db, f"a{i}", v)
    odd = _unit(rng.standard_normal(DIM * 2).astype(np.float32))
    _episode(db, "odd", odd, tags=["t"])
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    gl.build_sidecar(store, side.path)
    assert side.fingerprints()["odd"] == gl.vector_fingerprint(odd.tobytes())

    late = _unit(rng.standard_normal(DIM * 2).astype(np.float32))
    side.place([PlaceItem("late", "episode", late.tobytes(), json.dumps(["t"]))])
    assert side.fingerprints()["late"] == gl.vector_fingerprint(late.tobytes())


def test_both_build_passes_read_one_snapshot(tmp_path: Path, monkeypatch) -> None:
    store = tmp_path / "memory.db"
    db = _make_store(store)
    db.execute("PRAGMA journal_mode=WAL")
    for i, v in enumerate(_topic(np.random.default_rng(4), 0, 30)):
        _episode(db, f"a{i}", v)
    db.commit()
    db.close()
    clean = gl.read_store(store)

    real, passes = gl._iter_rows, []

    def rows_then_write(conn):
        yield from real(conn)
        passes.append(1)
        if len(passes) == 1:
            # A memory write that commits between the covariance and projection passes.
            writer = sqlite3.connect(store)
            writer.execute("UPDATE episodic_memories SET embedding = NULL WHERE id = 'a3'")
            writer.commit()
            writer.close()

    monkeypatch.setattr(gl, "_iter_rows", rows_then_write)
    got = gl.read_store(store)

    assert len(passes) == 2
    assert got.ids == clean.ids
    np.testing.assert_allclose(got.vectors, clean.vectors, atol=1e-5)


def test_the_build_child_opens_no_console_window(tmp_path: Path, monkeypatch) -> None:
    from kiro_crew.embeddings_child import _child_creationflags

    seen = {}
    monkeypatch.setattr(gl.subprocess, "Popen", lambda argv, **kw: seen.update(kw) or "child")
    assert gl.spawn_rebuild(tmp_path / "memory.db", tmp_path / "out.sqlite") == "child"
    assert seen["creationflags"] == _child_creationflags()
    # Its output goes nowhere: no pipe that a chatty child could fill.
    assert seen["stdout"] is gl.subprocess.DEVNULL


def test_the_spawn_is_the_child_tied_to_the_gateway(tmp_path: Path, monkeypatch) -> None:
    from kiro_crew.embeddings_child import parent_identity_argv
    from kiro_crew.platform_compat import isolated_python_argv

    seen: dict = {}
    monkeypatch.setattr(
        gl.subprocess, "Popen", lambda argv, **kw: seen.update(argv=argv, **kw) or "child"
    )
    db, out = tmp_path / "memory.db", tmp_path / "out.sqlite"
    assert gl.spawn_rebuild(db, out) == "child"

    assert seen["argv"] == isolated_python_argv(
        "-P",
        "-m",
        "kiro_crew.memory_graph_build_child",
        "build",
        str(db),
        str(out),
        *parent_identity_argv(),
    )
    assert seen["stdin"] is subprocess.PIPE
    assert seen["env"] == {**gl.os.environ, **gl.ONE_THREAD_ENV}
    assert seen["stderr"] is subprocess.DEVNULL


def _output_state(out: Path) -> str:
    """What a stalled build left in *out*, for the failure message. Best effort:
    it opens the file read-only once, waits for no lock, and reports whatever
    goes wrong reading it, so it never replaces the timeout with another error."""
    from kiro_crew.sqlite_uri import read_only_uri

    try:
        if not out.exists():
            return "its output does not exist"
        size = out.stat().st_size
        db = sqlite3.connect(read_only_uri(out), uri=True, timeout=0)
        try:
            tables = sorted(
                r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
            )
            seconds = None
            if "meta" in tables:
                row = db.execute(
                    "SELECT value FROM meta WHERE key = ?", (gl.BUILD_SECONDS,)
                ).fetchone()
                seconds = row[0] if row else None
        finally:
            db.close()
    except Exception as exc:
        return f"its output could not be read ({exc!r})"
    # The child's CPU time is not read: psutil is not a dependency.
    return f"its output has {size} bytes, tables {tables}, build_seconds {seconds}"


def test_build_in_a_child_process_writes_the_file(tmp_path: Path, two_topics) -> None:
    _, _, store = two_topics
    out = tmp_path / "child.sqlite"
    proc = gl.spawn_rebuild(store, out)
    try:
        # Half the per-test timeout, so a stalled child fails here, not by pytest-timeout.
        try:
            rc = proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            # Read before the kill: the child's time is its last write, so
            # this tells "finished, then did not exit" from "never finished".
            pytest.fail(f"the build child did not exit in 60 s; {_output_state(out)}")
        assert rc == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        if proc.stdin is not None:
            proc.stdin.close()
    meta = LayoutSidecar(out).meta()
    assert meta is not None
    assert meta["n"] == 120
    # Its own time, for the gateway's log line on adoption.
    assert meta[gl.BUILD_SECONDS] > 0


def test_a_topic_is_named_by_words_not_numbers_and_never_twice() -> None:
    cluster = gl.Cluster(0, 0.0, 0.0, 1.0, 6)
    tokens = ["issue-12", "pr-7", "notes-2026-q4", "42", "beehive-hub", "beehive_hub", "release"]
    nodes = {f"r{i}": gl.Placed("fact", 0.0, 0.0, 0, "vector", tokens) for i in range(6)}
    gl._label_clusters([cluster], nodes, {t: 1.0 for t in tokens})
    # A phrase names the topic alone, so "release" is not added after it.
    assert cluster.label == "Beehive Hub"


def _link_rows(vectors: list[list[float]]) -> tuple[gl.StoreRows, dict, list]:
    unit = np.array(vectors, np.float32)
    unit /= np.linalg.norm(unit, axis=1, keepdims=True)
    ids = [f"r{i}" for i in range(len(vectors))]
    rows = gl.StoreRows(proj=None, ids=ids, kinds=["fact"] * len(ids), unit=unit.astype(np.float16))
    nodes = {rid: gl.Placed("fact", 0.0, 0.0, 0, "vector", []) for rid in ids}
    cluster = gl.Cluster(0, 0.0, 0.0, 1.0, len(ids), centre=np.zeros(gl.PROJ_DIM, np.float32))
    return rows, nodes, [cluster]


def test_memory_links_are_undirected_nearest_neighbours_above_recall_floor() -> None:
    # r0..r3 point the same way give or take; r4 is orthogonal to them all.
    rows, nodes, clusters = _link_rows(
        [[1, 0.05, 0], [1, 0, 0.05], [1, 0.1, 0.1], [1, -0.05, 0], [0, 0, 1]]
    )
    links = gl.memory_links(rows, nodes, clusters)
    pairs = [(a, b) for a, b, _ in links]
    assert all(a < b for a, b in pairs)
    assert len(pairs) == len(set(pairs))
    assert all(sim >= gl.LINK_FLOOR for _, _, sim in links)
    assert not any("r4" in p for p in pairs)
    degree: dict[str, int] = {}
    for a, b in pairs:
        degree[a] = degree.get(a, 0) + 1
        degree[b] = degree.get(b, 0) + 1
    # Each of the four related rows reaches its LINK_K = 3 others, and no row links itself.
    assert set(degree) == {"r0", "r1", "r2", "r3"}
    assert len(pairs) == 6


def test_memory_links_floor_matches_recall_admission() -> None:
    from kiro_crew.vector_memory_runtime import episodic_search

    assert gl.LINK_FLOOR == episodic_search._EPISODIC_RELEVANCE_THRESHOLD


def test_rows_without_a_vector_get_no_links(tmp_path: Path) -> None:
    rows, nodes, clusters = _link_rows([[1, 0, 0], [1, 0.01, 0]])
    rows.unit = np.empty((0, 0), np.float16)
    assert gl.memory_links(rows, nodes, clusters) == []


def test_a_cluster_fills_its_sunflower_disc_with_no_two_dots_on_top_of_each_other() -> None:
    """Rows move onto the disc's sunflower slots (golden angle 137.508 degrees
    apart), one row a slot: the disc fills evenly and dots never pile up, which
    the raw map did (a fifth of the rows of a 23k store within 1 unit of another)."""
    assert math.degrees(gl.GOLDEN_ANGLE) == pytest.approx(137.508, abs=1e-3)
    rng = np.random.default_rng(5)
    n = 200
    p = rng.normal(size=(n, 2)) * [1.0, 0.2]
    radius = gl.DISC_UNIT * math.sqrt(n)
    raw = gl.spread_disc(p, 1 / float(np.median(np.hypot(p[:, 0], p[:, 1]))), radius)
    fitted = gl.sunflower_fit(raw, radius)
    slots = gl.sunflower_disc(n, radius)
    assert sorted(map(tuple, fitted.round(9))) == sorted(map(tuple, slots.round(9)))
    gaps = np.hypot(*(fitted[:, None, :] - fitted[None, :, :]).transpose(2, 0, 1))
    np.fill_diagonal(gaps, np.inf)
    assert gaps.min() > 0.3 * gl.SLOT_SPACING
    # The outermost row of the map stays at the rim, on its own side.
    far = int(np.argmax(np.hypot(raw[:, 0], raw[:, 1])))
    assert np.linalg.norm(fitted[far] - raw[far]) < gl.SLOT_SPACING


@pytest.mark.parametrize(
    ("tokens", "name"),
    [
        # A phrase names the topic alone, acronyms in capitals.
        (["pr-review", "security"], "PR Review"),
        # One word takes the next tag after an "&", never repeating a word.
        (["git", "rebase"], "Git & Rebase"),
        (["review", "pr-review"], "Review & PR"),
        (["security", "pr-review"], "Security & PR Review"),
        # Too long for two short lines: the first tag alone, never cut.
        (["userscriptkit", "kirocrewteamcapabilities"], "Userscriptkit"),
        (["i18n", "github_issues"], "i18n & GitHub Issues"),
        ([], ""),
    ],
)
def test_a_topic_is_named_in_a_few_whole_words(tokens: list[str], name: str) -> None:
    assert gl.topic_name(tokens) == name
    assert "…" not in gl.topic_name(tokens)


def test_tag_placed_and_unplaceable_rows_overlap_no_disc_and_build_alike(tmp_path: Path) -> None:
    """A store where a fifth of the rows have no vector, and their tags sit in
    two topics at once (so the tag mean lands between them), plus rows with
    nothing at all: every row sits inside its own disc, no two discs overlap,
    and two builds put every row in the same place."""
    rng = np.random.default_rng(11)
    store = tmp_path / "memory.db"
    db = _make_store(store)
    for t in range(4):
        for i, v in enumerate(_topic(rng, t, 40)):
            _episode(db, f"t{t}.{i}", v, tags=[f"tag{t}", f"tag{(t + 1) % 4}", f"own{t}.{i % 5}"])
    for i in range(60):
        _episode(db, f"novec{i}", None, tags=[f"own{i % 4}.{i % 5}", f"own{(i + 2) % 4}.{i % 5}"])
    for i in range(30):
        _fact(db, f"loose{i}.only", None)
    db.commit()
    db.close()
    side = LayoutSidecar(gl.sidecar_path(store))
    gl.build_sidecar(store, side.path)
    discs = side.clusters()
    for i, a in enumerate(discs):
        for b in discs[i + 1 :]:
            assert math.hypot(a["x"] - b["x"], a["y"] - b["y"]) >= a["r"] + b["r"] - 1e-6
    at = {c["id"]: c for c in discs}
    ids = side.ids_in_box(EVERYWHERE)
    first = side.positions(ids)
    for n in side.nodes_in_box(EVERYWHERE, limit=10**6)[0]:
        c = at[n["cluster"]]
        assert math.hypot(n["x"] - c["x"], n["y"] - c["y"]) <= c["r"] * 1.001
    # The stored token places are where the rows sit now, so a later row joins their topic.
    rows_by_token: dict[str, list[tuple[float, float]]] = {}
    for n in side.nodes_in_box(EVERYWHERE, limit=10**6)[0]:
        for t in json.loads(
            sqlite3.connect(side.path)
            .execute("SELECT tokens FROM nodes WHERE id = ?", (n["id"],))
            .fetchone()[0]
        ):
            rows_by_token.setdefault(t, []).append((n["x"], n["y"]))
    stored = {
        t: (n, sx, sy)
        for t, n, sx, sy in sqlite3.connect(side.path).execute("SELECT * FROM tokens")
    }
    assert stored
    for t, (n, sx, sy) in stored.items():
        pts = rows_by_token[t]
        assert n == len(pts)
        assert abs(sx - sum(p[0] for p in pts)) < 1e-6 and abs(sy - sum(p[1] for p in pts)) < 1e-6
    again = LayoutSidecar(tmp_path / "again.sqlite")
    gl.build_sidecar(store, again.path)
    assert again.positions(ids) == first
