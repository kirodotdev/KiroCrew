"""Server-side 2D layout of every memory in one store, kept in a sidecar file.

This module lays out ALL memories of a store once, on the server, so the
dashboard's memory graph never samples or lays out in the browser. The result
lives in ``graph_layout.sqlite`` next to the store's database, and
:mod:`kiro_crew.memory_graph_sidecar` serves it.

:func:`build_sidecar` runs these steps (the method comparison behind them is in
the memory-graph design doc, section 11):

1. Read the store read-only, twice, in :data:`READ_CHUNK` blocks: the first
   pass sums the covariance of the unit-length embeddings, the second projects
   each row onto the top :data:`PROJ_DIM` principal components. The full-width
   matrix is never in memory.
2. Group the projected rows with k-means, place the cluster centres with
   classical MDS, push overlapping clusters apart, and spread each cluster's
   rows over a disc with that cluster's own 2-axis PCA. The centre, the two
   axes and the scale are kept per cluster, so a new row is placed by the same
   linear map (:func:`project_row`, :func:`local_position`).
3. Rows with no usable embedding are placed by their tokens: an experience's
   tags and a fact's key namespace. Each token's position is the mean of the
   rows already placed that carry it, and a row goes to the mean of its
   tokens' positions weighted by rarity. Up to :data:`TOKEN_ROUNDS` rounds let
   rows placed by tokens place others.
4. What is still unplaced goes into a band outside the layout, one arc per
   group (a fact's key namespace, else its kind).

The sidecar is derived data: it holds positions, cluster maps, token positions
and the projection basis, never memory text. A missing, corrupt or older-version
file is rebuilt, never trusted.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence

import numpy as np

# The store's own SQLite library: a second copy in the gateway keeps its own lock
# table, so its close drops the store connections' POSIX locks on memory.db.
from kiro_crew._sqlite_compat import sqlite3
from kiro_crew.memory_graph_files import GRAPH_LAYOUT_FILE as SIDECAR_NAME
from kiro_crew.memory_graph_names import (
    cluster_terms,
    is_weak,
    known_names,
    memory_title,
    mentions,
    name_terms,
)
from kiro_crew.memory_graph_progress import (
    NO_PROGRESS,
    PHASE_GROUP,
    PHASE_LINK,
    PHASE_NAME,
    PHASE_READ,
    PHASE_SAVE,
    PHASE_TITLES,
    BuildProgress,
)
from kiro_crew.memory_graph_redact import scrub
from kiro_crew.sqlite_uri import read_only_uri

#: Bumped when the file's tables or the meaning of a column change; an older
#: file is rebuilt rather than read.
LAYOUT_VERSION = 17
#: The meta key of a build's own time in seconds, filed by the build child.
BUILD_SECONDS = "build_seconds"
#: Principal components each embedding is projected onto.
PROJ_DIM = 64
#: Rows read from the store per fetch; keeps a 100k-row build under 150 MB.
READ_CHUNK = 1024
#: Rows per distance block in k-means, so no n-by-k matrix is held at once.
DIST_CHUNK = 8192
KMEANS_ITERS = 8
#: k-means makes ``CLUSTER_SCALE * sqrt(n / 2)`` clusters. 2 gave the most
#: similar 2D neighbours on real store copies (design doc section 11); fewer
#: clusters put several topics on one disc.
CLUSTER_SCALE = 2.0
#: Rounds of token placement after the first, in which rows placed by tokens
#: may place others.
TOKEN_ROUNDS = 3
#: A token on more than this share of rows says nothing about place
#: (``kirocrew`` and ``project`` on a busy bot's store)...
TOKEN_MAX_SHARE = 0.05
#: ...but in a small store a real topic is a large share, so the cap never
#: drops below this many rows.
TOKEN_MIN_CAP = 50
#: Share of rows placed incrementally since the last full build past which a
#: full rebuild is due.
REBUILD_DRIFT = 0.2

#: Meta key a build writes once forgetting a memory clears the names of the topics
#: it was in; a file without it is rebuilt once, since a name there may still be
#: a forgotten memory's.
FORGET_CLEARS_NAMES = "forget_clears_names"
#: Meta key a build writes once it records, in ``name_parts`` and ``name_rows``,
#: the rows each topic's name came from: one part per term of the name (the
#: rows that carry it) or the one row whose title it is. A forget or a move
#: then clears a name only when a part has no row left. A file without it
#: clears the name of every topic a forget touches.
NAME_ROWS = "name_rows"

PLACED_VECTOR = "vector"
PLACED_TOKENS = "tokens"
PLACED_BAND = "band"

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE projection (dim INTEGER NOT NULL, mean BLOB NOT NULL, basis BLOB NOT NULL);
CREATE TABLE clusters (
    id INTEGER PRIMARY KEY, x REAL NOT NULL, y REAL NOT NULL, r REAL NOT NULL,
    count INTEGER NOT NULL, label TEXT,
    centre BLOB, axes BLOB, scale REAL
);
CREATE TABLE tokens (token TEXT PRIMARY KEY, n INTEGER NOT NULL, sx REAL NOT NULL, sy REAL NOT NULL);
CREATE TABLE nodes (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, x REAL NOT NULL, y REAL NOT NULL,
    cluster INTEGER NOT NULL, weight REAL NOT NULL DEFAULT 1.0,
    placed_by TEXT NOT NULL, placed_incr INTEGER NOT NULL DEFAULT 0,
    tokens TEXT NOT NULL DEFAULT '[]', fp TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_nodes_x ON nodes(x);
CREATE INDEX idx_nodes_weight ON nodes(weight DESC);
CREATE TABLE links (a TEXT NOT NULL, b TEXT NOT NULL, sim REAL NOT NULL, PRIMARY KEY (a, b));
CREATE INDEX idx_links_b ON links(b);
CREATE TABLE redacted (
    node TEXT NOT NULL, part TEXT NOT NULL, k BLOB NOT NULL, v TEXT NOT NULL,
    PRIMARY KEY (node, part)
) WITHOUT ROWID;
CREATE INDEX idx_redacted_k ON redacted(k);
CREATE TABLE name_parts (cluster INTEGER NOT NULL, part INTEGER NOT NULL, PRIMARY KEY (cluster, part)) WITHOUT ROWID;
CREATE TABLE name_rows (
    cluster INTEGER NOT NULL, part INTEGER NOT NULL, id TEXT NOT NULL, PRIMARY KEY (cluster, part, id)
) WITHOUT ROWID;
CREATE INDEX idx_name_rows_id ON name_rows(id);
"""
#: The index a box select by disc reads (``LayoutSidecar.ids_in_discs``); made
#: on a file built without it by the background pass (``ensure_disc_index``).
DISC_INDEX = "CREATE INDEX IF NOT EXISTS idx_nodes_cluster_x ON nodes(cluster, x)"
SCHEMA += DISC_INDEX + ";\n"

#: ``(rows query, table kind)``: each query yields ``(id, embedding, tags)``.
#: A bot store answers both through views over ``memory_items``.
_TAG_TABLE_QUERIES = (
    ("SELECT id, embedding, tags FROM episodic_memories WHERE is_deleted = 0", None),
    ("SELECT key, embedding, NULL FROM semantic_memory WHERE is_deleted = 0", "semantic"),
)


def sidecar_path(db_path: Path) -> Path:
    """The layout file that belongs to the store database at *db_path*."""
    return Path(db_path).parent / SIDECAR_NAME


def row_kind(row_id: str, table_kind: str | None) -> str:
    """``episode`` for an experience, ``lesson`` or ``fact`` for a semantic row."""
    if table_kind is None:
        return "episode"
    return "lesson" if row_id.startswith("lesson.") else "fact"


def row_tokens(row_id: str, kind: str, tags: object) -> list[str]:
    """The tokens that place a row with no vector: its tags, and for a fact the
    namespace parts of its key (``project.acme_bug.root_cause`` gives
    ``project`` and ``acme_bug``; the leaf names one fact, not a topic)."""
    out: set[str] = set()
    raw = tags
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            raw = []
    # Scrub each tag or namespace before case folding removes credential syntax.
    if isinstance(raw, list):
        out |= {scrub(t).strip().lower() for t in raw if isinstance(t, str) and t.strip()}
    if kind == "fact":
        out |= {scrub(p).lower() for p in row_id.split(".")[:-1] if len(p) > 2}
    # A tag or namespace the scrub leaves nothing of names nothing.
    out.discard("")
    return sorted(out)


def vector_fingerprint(blob: bytes | None) -> str:
    """A cheap mark of a row's vector: its first 16 bytes in upper-case hex,
    which SQLite computes as ``hex(substr(embedding, 1, 16))`` without reading
    the rest. A re-embedded row changes it."""
    return blob[:16].hex().upper() if blob else ""


def usable_vector(blob: bytes | None, dim: int) -> np.ndarray | None:
    """*blob* as *dim* floats, or None: a vector of another width cannot be projected, and
    one holding a NaN or an infinity has no direction (the store index reads it as none,
    memory_index.store_index._unit), so it cannot turn a build's covariance NaN."""
    vec = np.frombuffer(blob, np.float32) if dim and blob and len(blob) == dim * 4 else None
    return vec if vec is not None and np.isfinite(vec).all() else None


def band_group(row_id: str, kind: str) -> str:
    """The band arc a row with nothing to place it by goes on."""
    if kind == "fact" and "." in row_id:
        return row_id.rsplit(".", 1)[0]
    return kind


def jitter(row_id: str, radius: float) -> tuple[float, float]:
    """A small fixed offset per id, so rows with the same tokens do not stack."""
    h = hashlib.blake2b(row_id.encode(), digest_size=8).digest()
    a = int.from_bytes(h[:4], "little") / 2**32 * 2 * math.pi
    r = radius * math.sqrt(int.from_bytes(h[4:], "little") / 2**32)
    return r * math.cos(a), r * math.sin(a)


@dataclass
class Projection:
    """Unit-normalise, subtract the mean, project onto the basis."""

    dim: int
    mean: np.ndarray  # (dim,) float32
    basis: np.ndarray  # (dim, PROJ_DIM) float32

    def project(self, raw: np.ndarray) -> np.ndarray:
        """Rows of width :attr:`dim` to :data:`PROJ_DIM` columns.

        ``einsum`` rather than ``@``: placement runs in the gateway, whose BLAS
        pool is not capped, and a product through it ran 4x slower on a loaded
        host.
        """
        a = raw.astype(np.float32, copy=False)
        norms = np.linalg.norm(a, axis=1, keepdims=True)
        a = a / np.where(norms > 0, norms, 1) - self.mean
        return np.einsum("ij,jk->ik", a, self.basis)


@dataclass
class StoreRows:
    """What :func:`read_store` read."""

    proj: Projection | None
    #: The store's vector width (:func:`_store_width`), also when no vector was usable.
    dim: int = 0
    #: Rows with a usable vector, in the order of :attr:`vectors`.
    ids: list[str] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    vectors: np.ndarray = field(default_factory=lambda: np.empty((0, PROJ_DIM), np.float32))
    #: ``(id, kind)`` of rows with no usable vector (:func:`usable_vector`).
    unembedded: list[tuple[str, str]] = field(default_factory=list)
    #: Tokens of every row, embedded or not.
    tokens: dict[str, list[str]] = field(default_factory=dict)
    #: :func:`vector_fingerprint` of each row with a vector.
    fps: dict[str, str] = field(default_factory=dict)
    #: Each vector row's unit embedding at full width, in the order of
    #: :attr:`ids`, as float16: what the links between memories are scored on.
    unit: np.ndarray = field(default_factory=lambda: np.empty((0, 0), np.float16))
    #: Each row's text (an experience's, a lesson's rule, a fact's value), read
    #: only to name the topics (:mod:`memory_graph_names`); never written out.
    texts: dict[str, str] = field(default_factory=dict)
    #: Names that read as a person, not a subject: the bots that keep stores
    #: beside this one and the ``@handles`` in its text.
    names: set[str] = field(default_factory=set)


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(read_only_uri(Path(db_path).resolve()), uri=True)


def _iter_rows(db: sqlite3.Connection) -> Iterable[tuple[str, str, bytes | None, object]]:
    for sql, table_kind in _TAG_TABLE_QUERIES:
        try:
            cur = db.execute(sql)
        except sqlite3.OperationalError:
            continue  # a store without this table has no rows of its kind
        while rows := cur.fetchmany(READ_CHUNK):
            for rid, blob, tags in rows:
                rid = str(rid)
                yield rid, row_kind(rid, table_kind), blob, tags


def _store_width(db: sqlite3.Connection) -> int:
    """The embedding width of the store: that of its most common width."""
    widths: dict[int, int] = defaultdict(int)
    for sql in (
        "SELECT length(embedding), COUNT(*) FROM episodic_memories "
        "WHERE is_deleted = 0 AND embedding IS NOT NULL GROUP BY 1",
        "SELECT length(embedding), COUNT(*) FROM semantic_memory "
        "WHERE is_deleted = 0 AND embedding IS NOT NULL GROUP BY 1",
    ):
        try:
            for nbytes, count in db.execute(sql):
                if nbytes and nbytes % 4 == 0:
                    widths[nbytes // 4] += count
        except sqlite3.OperationalError:
            continue
    return max(widths, key=lambda w: widths[w]) if widths else 0


def _live_count(db: sqlite3.Connection) -> int:
    """How many live rows the build lays out."""
    n = 0
    for sql in (
        "SELECT COUNT(*) FROM episodic_memories WHERE is_deleted = 0",
        "SELECT COUNT(*) FROM semantic_memory WHERE is_deleted = 0",
    ):
        try:
            n += int(db.execute(sql).fetchone()[0])
        except sqlite3.OperationalError:
            continue
    return n


#: Times :func:`read_store` reads each row of a store with vectors: two vector
#: passes, then the text. A store with no vectors is read once.
READ_PASSES = 3


def read_store(db_path: Path, progress: BuildProgress = NO_PROGRESS) -> StoreRows:
    """Read every live experience, fact and lesson from the store, read-only.

    Two streaming passes (covariance, then projection), so peak memory is the
    projected matrix plus one :data:`READ_CHUNK` block. *progress* hears the
    row reads done out of those the passes this store needs will make.
    """
    db = _connect_ro(db_path)
    try:
        # One read transaction, so the width query and both passes see one
        # snapshot even while memory writes commit (the store runs in WAL mode).
        db.execute("BEGIN")
        n_rows = _live_count(db)
        dim = _store_width(db)
        # With no vector width the first pass finds nothing to project and the
        # read ends after it.
        progress.phase(PHASE_READ, total=n_rows * (READ_PASSES if dim else 1), rows=n_rows)
        reads = 0

        def read_one() -> None:
            nonlocal reads
            reads += 1
            if reads % READ_CHUNK == 0:
                progress.advance(reads)

        cov = np.zeros((dim, dim))
        total = np.zeros(dim)
        count = 0
        out = StoreRows(proj=None, dim=dim)
        batch: list[np.ndarray] = []

        def flush_cov() -> None:
            nonlocal cov, total, count
            if not batch:
                return
            a = np.stack(batch).astype(np.float64)
            norms = np.linalg.norm(a, axis=1, keepdims=True)
            a /= np.where(norms > 0, norms, 1)
            cov += a.T @ a
            total += a.sum(0)
            count += len(a)
            batch.clear()

        for rid, kind, blob, tags in _iter_rows(db):
            read_one()
            out.tokens[rid] = row_tokens(rid, kind, tags)
            vec = usable_vector(blob, dim)
            if vec is not None:
                out.ids.append(rid)
                out.kinds.append(kind)
                out.fps[rid] = vector_fingerprint(blob)
                batch.append(vec)
                if len(batch) >= READ_CHUNK:
                    flush_cov()
            else:
                if blob:
                    # A vector of another width, or a non-finite one, cannot be projected, but its
                    # fingerprint is filed so the reconcile does not place it again.
                    out.fps[rid] = vector_fingerprint(blob)
                out.unembedded.append((rid, kind))
        flush_cov()
        if not count:
            # No vectors: the one pass was the whole read.
            progress.end()
            return out
        mean = total / count
        _, vecs = np.linalg.eigh(cov / count - np.outer(mean, mean))
        k = min(PROJ_DIM, dim)
        basis = np.zeros((dim, PROJ_DIM), np.float32)
        basis[:, :k] = vecs[:, ::-1][:, :k]
        out.proj = Projection(dim=dim, mean=mean.astype(np.float32), basis=basis)

        index = {rid: i for i, rid in enumerate(out.ids)}
        out.vectors = np.empty((len(out.ids), PROJ_DIM), np.float32)
        # shortcut: holds every vector at full width (float16, 47 MB for 23k rows
        # of 1024); score links per cluster from the store if stores grow past ~200k rows.
        out.unit = np.zeros((len(out.ids), dim), np.float16)
        pending: list[tuple[int, bytes]] = []

        def flush_proj() -> None:
            if not pending or out.proj is None:
                return
            raw = np.frombuffer(b"".join(b for _, b in pending), np.float32).reshape(-1, dim)
            at = [i for i, _ in pending]
            out.vectors[at] = out.proj.project(raw)
            norms = np.linalg.norm(raw, axis=1, keepdims=True)
            out.unit[at] = (raw / np.where(norms > 0, norms, 1)).astype(np.float16)
            pending.clear()

        for rid, _, blob, _ in _iter_rows(db):
            read_one()
            i = index.get(rid)
            if i is not None and blob and len(blob) == dim * 4:
                pending.append((i, blob))
                if len(pending) >= READ_CHUNK:
                    flush_proj()
        flush_proj()
        out.texts = _read_texts(db, read_one)
        out.names = known_names(Path(db_path)) | mentions(out.texts.values())
        # After the scan of every text for names, the read's last work.
        progress.end()
        return out
    finally:
        db.close()


def _read_texts(
    db: sqlite3.Connection, on_row: Callable[[], None] = lambda: None
) -> dict[str, str]:
    """Each live row's text, for naming topics: an experience's text, a fact's
    or lesson's value (a lesson's rule when its value is a record). *on_row* is
    called once per row read."""
    out: dict[str, str] = {}
    for sql in (
        "SELECT id, text FROM episodic_memories WHERE is_deleted = 0",
        "SELECT key, value_json FROM semantic_memory WHERE is_deleted = 0",
    ):
        try:
            cur = db.execute(sql)
        except sqlite3.OperationalError:
            continue
        while rows := cur.fetchmany(READ_CHUNK):
            for rid, raw in rows:
                on_row()
                text = raw if isinstance(raw, str) else ""
                if sql.startswith("SELECT key"):
                    try:
                        value = json.loads(text) if text else ""
                    except ValueError:
                        value = text
                    if isinstance(value, dict):
                        value = value.get("rule") or value.get("text") or ""
                    text = value if isinstance(value, str) else ""
                # Both term extraction and fallback titles consume this scrubbed text.
                out[str(rid)] = scrub(text)
    return out


def _nearest(x: np.ndarray, c: np.ndarray) -> np.ndarray:
    """Index of the nearest centre for each row, in :data:`DIST_CHUNK` blocks."""
    lab = np.empty(len(x), dtype=np.int32)
    cc = (c * c).sum(1)
    for s in range(0, len(x), DIST_CHUNK):
        lab[s : s + DIST_CHUNK] = (cc[None, :] - 2 * x[s : s + DIST_CHUNK] @ c.T).argmin(1)
    return lab


def _kmeans(x: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(1)
    c = x[rng.choice(len(x), k, replace=False)].copy()
    for _ in range(KMEANS_ITERS):
        lab = _nearest(x, c)
        sums = np.zeros_like(c)
        np.add.at(sums, lab, x)
        cnt = np.bincount(lab, minlength=k)
        keep = cnt > 0
        c[keep] = sums[keep] / cnt[keep, None]
    return c, _nearest(x, c)


@dataclass
class Cluster:
    id: int
    x: float
    y: float
    r: float
    count: int
    label: str | None = None
    #: The rows the label came from, one list per part (see :data:`NAME_ROWS`).
    label_rows: list[list[str]] = field(default_factory=list)
    #: The cluster's linear map for a vector row; None on a band arc.
    centre: np.ndarray | None = None  # (PROJ_DIM,)
    axes: np.ndarray | None = None  # (2, PROJ_DIM)
    scale: float = 0.0


def spread_disc(p: np.ndarray, scale: float, radius: float) -> np.ndarray:
    """Offsets for rows at 2-axis positions *p* (n x 2) in a disc of *radius*.

    Each row keeps its direction from the centre. Its distance goes through the
    radial distribution of a 2-D normal whose median is ``1 / scale``, then to
    the radius that holds that share of the disc's area, so a cluster's rows
    cover the disc at an even density instead of piling up at the middle. Every
    row stays inside the disc.
    """
    d = np.hypot(p[:, 0], p[:, 1])
    share = 1.0 - np.exp(-math.log(2) * (d * scale) ** 2)
    r = radius * np.sqrt(share)
    with np.errstate(invalid="ignore", divide="ignore"):
        unit = np.where(d[:, None] > 0, p / d[:, None], 0.0)
    return unit * r[:, None]


def local_position(cluster: Cluster, vec: np.ndarray) -> tuple[float, float]:
    """Where the cluster's own map puts the projected row *vec*.

    The same map the build used for the cluster's members (its 2-axis
    projection, then :func:`spread_disc`), so a new row lands where a full
    build would have put it, give or take the cluster's drift.
    """
    assert cluster.centre is not None and cluster.axes is not None
    raw = np.einsum("ij,j->i", cluster.axes, vec - cluster.centre)
    off = spread_disc(raw[None, :], cluster.scale, cluster.r)[0]
    return cluster.x + float(off[0]), cluster.y + float(off[1])


def nearest_cluster(clusters: Sequence[Cluster], vec: np.ndarray) -> Cluster | None:
    """The vector cluster whose centre is nearest *vec*; None when there is none."""
    best: Cluster | None = None
    best_d = math.inf
    for c in clusters:
        if c.centre is None:
            continue
        diff = c.centre - vec
        d = float(np.einsum("i,i->", diff, diff))
        if d < best_d:
            best, best_d = c, d
    return best


@dataclass
class Placed:
    kind: str
    x: float
    y: float
    cluster: int
    placed_by: str
    tokens: list[str]
    fp: str = ""


@dataclass
class Layout:
    nodes: dict[str, Placed]
    clusters: list[Cluster]
    proj: Projection | None
    token_sums: dict[str, tuple[int, float, float]]
    #: ``(a, b, cosine)`` with ``a < b``: see :func:`memory_links`.
    links: list[tuple[str, str, float]] = field(default_factory=list)
    #: :attr:`StoreRows.dim`, which :attr:`proj` lacks when no vector was usable.
    dim: int = 0


#: The golden ratio: the client's zoom levels step by it (graphView.ts PHI),
#: so the layout's spiral and the view's levels share one rhythm.
PHI = (1.0 + math.sqrt(5.0)) / 2.0
#: The golden angle, 2*pi / PHI**2 (137.508 degrees): consecutive slots at this
#: turn never line up, so a sunflower spiral fills a disc evenly whatever the count.
GOLDEN_ANGLE = 2.0 * math.pi / PHI**2
#: A cluster's disc radius is ``DISC_UNIT * sqrt(count)``: about 20 square
#: units a row, whatever the cluster's size.
DISC_UNIT = 2.5
#: The mean distance between neighbours on such a disc's sunflower: one row's
#: share of the area, ``sqrt(pi) * DISC_UNIT`` (about 4.4 units).
SLOT_SPACING = math.sqrt(math.pi) * DISC_UNIT


def _mds2(c: np.ndarray) -> np.ndarray:
    """Classical MDS of the centres onto 2 axes, each scaled to span [-1, 1]."""
    k = len(c)
    d2 = ((c[:, None, :] - c[None, :, :]) ** 2).sum(-1).astype(np.float64)
    j = np.eye(k) - 1.0 / k
    w, v = np.linalg.eigh(-0.5 * j @ d2 @ j)
    cp = v[:, -2:] * np.sqrt(np.maximum(w[-2:], 1e-9))
    # Each axis to the same span, so the map fills a square view instead of a strip.
    return cp / (np.abs(cp).max(0) + 1e-9)


def _separate(cp: np.ndarray, rad: np.ndarray, gap: float, rounds: int = 60) -> np.ndarray:
    """Push discs apart until none overlaps, with *gap* between neighbours.

    Each overlap moves the two discs by their area: the small one gives way, so a
    big disc keeps the place it was packed at instead of drifting off the shape.
    """
    area = rad**2 + 1e-9
    share = area[None, :] / (area[:, None] + area[None, :])
    for _ in range(rounds):
        diff = cp[:, None, :] - cp[None, :, :]
        dist = np.sqrt((diff**2).sum(-1)) + 1e-9
        push = np.clip(rad[:, None] + rad[None, :] + gap - dist, 0, None)
        np.fill_diagonal(push, 0)
        if not push.any():
            break
        cp = cp + ((diff / dist[..., None]) * (push * share)[..., None]).sum(1)
    return cp


def _assign(want: np.ndarray, slots: np.ndarray, order: np.ndarray) -> np.ndarray:
    """Give each of *want* (a cluster, or a row of one), in *order*, the free
    slot nearest the place it wants; returns each one's slot index."""
    free = np.ones(len(slots), bool)
    got = np.empty(len(want), np.int64)
    for i in order:
        d = ((slots - want[i]) ** 2).sum(1)
        d[~free] = np.inf
        got[i] = int(d.argmin())
        free[got[i]] = False
    return got


def _spiral_centres(c: np.ndarray, rad: np.ndarray) -> np.ndarray:
    """Cluster centres on a sunflower spiral: slot *i* at angle
    ``i * GOLDEN_ANGLE`` and radius ``sqrt(i)``. Each cluster, biggest first,
    takes the free slot nearest its place in a classical MDS of the centres, so
    topics that sit together by similarity sit together on the spiral; then the
    discs are pushed apart until none overlaps."""
    return _pack(_mds2(c) * math.sqrt(len(c)), rad)


def _pack(want: np.ndarray, rad: np.ndarray, rounds: int = 60) -> np.ndarray:
    """Discs of radius *rad* on one sunflower spiral, so together they make one
    round shape: each, biggest first, takes the free slot nearest *want* (in
    slot units, slot *i* at radius ``sqrt(i)``), then the discs are pushed apart
    until none overlaps."""
    k = len(want)
    gap = float(np.median(rad)) * 0.35
    i = np.arange(k, dtype=np.float64)
    slots = np.stack(
        [np.sqrt(i + 0.5) * np.cos(i * GOLDEN_ANGLE), np.sqrt(i + 0.5) * np.sin(i * GOLDEN_ANGLE)],
        1,
    )
    got = _assign(want, slots, np.argsort(-rad, kind="stable"))
    # Slot i encloses area pi * i * step**2, so one slot holds about one mean
    # disc with its gap: the spiral starts packed and _separate fixes the rest.
    step = (2.0 * float(rad.mean()) + gap) / math.sqrt(math.pi)
    return _separate(slots[got] * step, rad, gap, rounds)


def sunflower_disc(count: int, radius: float) -> np.ndarray:
    """*count* offsets on a sunflower disc of *radius*: slot 0 at the middle,
    later slots further out, at an even density."""
    i = np.arange(count, dtype=np.float64)
    r = radius * np.sqrt((i + 0.5) / max(count, 1))
    a = i * GOLDEN_ANGLE
    return np.stack([r * np.cos(a), r * np.sin(a)], 1)


def sunflower_fit(offsets: np.ndarray, radius: float) -> np.ndarray:
    """Move each of *offsets* (a cluster's rows, from :func:`spread_disc`) onto
    the free sunflower slot nearest it, outermost rows first, so related rows
    stay side by side, the most typical stay in the middle, and the disc fills
    at an even density with no two dots on top of each other."""
    slots = sunflower_disc(len(offsets), radius)
    order = np.argsort(-np.hypot(offsets[:, 0], offsets[:, 1]), kind="stable")
    return slots[_assign(offsets, slots, order)]


def _vector_layout(rows: StoreRows) -> tuple[dict[str, Placed], list[Cluster]]:
    x = rows.vectors
    n = len(x)
    if not n:
        return {}, []
    k = max(1, min(n, int(round(CLUSTER_SCALE * math.sqrt(n / 2)))))
    centres, lab = _kmeans(x, k)
    counts = np.bincount(lab, minlength=k)
    # Disc area grows with the row count, about 20 square units a row.
    rad = np.sqrt(np.maximum(counts, 1)) * DISC_UNIT
    cp = _spiral_centres(centres, rad) if k > 1 else np.zeros((1, 2))
    nodes: dict[str, Placed] = {}
    clusters: list[Cluster] = []
    for jj in range(k):
        m = np.flatnonzero(lab == jj)
        if not len(m):
            continue
        centre = x[m].mean(0)
        loc = x[m] - centre
        if len(m) > 2:
            _, _, vt = np.linalg.svd(loc[:2000], full_matrices=False)
            axes = vt[:2] if len(vt) >= 2 else np.vstack([vt, np.zeros_like(vt)])
        else:
            axes = np.zeros((2, PROJ_DIM), np.float32)
            axes[0, 0] = axes[1, 1] = 1.0
        p = loc @ axes.T
        # 1 / the median distance from the centre: spread_disc maps that median
        # to the radius holding half the disc, so rows sit evenly, not in a clump.
        scale = 1.0 / (float(np.median(np.hypot(p[:, 0], p[:, 1]))) + 1e-9)
        cl = Cluster(
            id=jj,
            x=float(cp[jj, 0]),
            y=float(cp[jj, 1]),
            r=float(rad[jj]),
            count=len(m),
            centre=centre.astype(np.float32),
            axes=axes.astype(np.float32),
            scale=scale,
        )
        clusters.append(cl)
        offsets = sunflower_fit(spread_disc(p, scale, float(rad[jj])), float(rad[jj]))
        for i, (px, py) in zip(m, offsets):
            rid = rows.ids[i]
            nodes[rid] = Placed(
                rows.kinds[i],
                cl.x + float(px),
                cl.y + float(py),
                jj,
                PLACED_VECTOR,
                rows.tokens.get(rid, []),
                rows.fps.get(rid, ""),
            )
    return nodes, clusters


def token_cap(n_rows: int) -> float:
    """Most rows a token may carry and still place a row."""
    return max(float(TOKEN_MIN_CAP), TOKEN_MAX_SHARE * n_rows)


def usable_tokens(tokens: dict[str, list[str]]) -> dict[str, float]:
    """Rarity weight (IDF) of each token worth placing by: on two rows or more,
    on at most :func:`token_cap` of them, and not on every row."""
    n = len(tokens)
    df: dict[str, int] = defaultdict(int)
    for toks in tokens.values():
        for t in toks:
            df[t] += 1
    cap = token_cap(n)
    return {t: math.log(n / c) for t, c in df.items() if 2 <= c <= cap and c < n}


def token_position(
    toks: Iterable[str],
    sums: dict[str, tuple[int, float, float]],
    idf: dict[str, float],
) -> tuple[float, float] | None:
    """IDF-weighted mean of the positions of *toks*, or None when none is known."""
    ax = ay = wsum = 0.0
    for t in toks:
        w = idf.get(t)
        s = sums.get(t)
        if not w or not s or not s[0]:
            continue
        ax += w * s[1] / s[0]
        ay += w * s[2] / s[0]
        wsum += w
    return (ax / wsum, ay / wsum) if wsum else None


def _add_to_sums(
    sums: dict[str, tuple[int, float, float]], toks: Iterable[str], x: float, y: float
) -> None:
    for t in toks:
        n, sx, sy = sums.get(t, (0, 0.0, 0.0))
        sums[t] = (n + 1, sx + x, sy + y)


def _closest_cluster_2d(clusters: Sequence[Cluster], x: float, y: float) -> int:
    best = min(clusters, key=lambda c: (c.x - x) ** 2 + (c.y - y) ** 2)
    return best.id


def compute_layout(rows: StoreRows, progress: BuildProgress = NO_PROGRESS) -> Layout:
    """Lay out *rows*: vector rows by cluster map, then tokens, then the band."""
    progress.phase(PHASE_GROUP)
    nodes, clusters = _vector_layout(rows)
    idf = usable_tokens(rows.tokens)
    sums: dict[str, tuple[int, float, float]] = {}
    for p in nodes.values():
        _add_to_sums(sums, (t for t in p.tokens if t in idf), p.x, p.y)

    left = list(rows.unembedded)
    for _ in range(1 + TOKEN_ROUNDS):
        if not left:
            break
        placed_now: list[tuple[str, str, float, float]] = []
        still: list[tuple[str, str]] = []
        for rid, kind in left:
            pos = token_position(rows.tokens.get(rid, []), sums, idf)
            if pos is None:
                still.append((rid, kind))
                continue
            jx, jy = jitter(rid, 2.0)
            placed_now.append((rid, kind, pos[0] + jx, pos[1] + jy))
        if not placed_now:
            break
        for rid, kind, x, y in placed_now:
            toks = rows.tokens.get(rid, [])
            cid = _closest_cluster_2d(clusters, x, y) if clusters else 0
            nodes[rid] = Placed(kind, x, y, cid, PLACED_TOKENS, toks, rows.fps.get(rid, ""))
            _add_to_sums(sums, (t for t in toks if t in idf), x, y)
        left = still

    if not clusters and nodes:
        # Every placed row came from tokens: one cluster holds them all.
        xs = np.array([[p.x, p.y] for p in nodes.values()])
        c = xs.mean(0)
        clusters.append(Cluster(0, float(c[0]), float(c[1]), float(np.abs(xs - c).max() + 1), 0))
    by_id = {c.id: c for c in clusters}
    for p in nodes.values():
        if p.placed_by == PLACED_TOKENS:
            by_id[p.cluster].count += 1

    extent = max((math.hypot(p.x, p.y) for p in nodes.values()), default=0.0)
    band_nodes, band_clusters = _band(left, extent, rows.fps)
    nodes.update(band_nodes)
    _settle_discs(nodes, clusters + band_clusters)
    # The token places a later row is placed by come from where the rows ended up.
    sums = {}
    for p in nodes.values():
        _add_to_sums(sums, (t for t in p.tokens if t in idf), p.x, p.y)
    # Two passes as long as the nodes: the rows' terms, then the topics.
    progress.phase(PHASE_NAME, total=2 * len(nodes), rows=len(nodes))
    _label_clusters(clusters, nodes, idf, rows.texts, rows.names, progress)
    progress.end()
    # Counted in vector rows: only they get links.
    progress.phase(PHASE_LINK, total=len(rows.ids))
    links = memory_links(rows, nodes, clusters, progress)
    progress.end()
    return Layout(
        nodes=nodes,
        clusters=clusters + band_clusters,
        proj=rows.proj,
        token_sums=sums,
        links=links,
        dim=rows.dim,
    )


#: Nearest neighbours each memory links to.
LINK_K = 3
#: Cosine a link needs: recall's own admission floor
#: (``episodic_search._EPISODIC_RELEVANCE_THRESHOLD``), so a drawn link joins two
#: memories recall would call related.
LINK_FLOOR = 0.55
#: Clusters searched for a row's neighbours: its own and the nearest others.
LINK_CLUSTERS = 3


def memory_links(
    rows: StoreRows,
    nodes: dict[str, Placed],
    clusters: Sequence[Cluster],
    progress: BuildProgress = NO_PROGRESS,
) -> list[tuple[str, str, float]]:
    """Each vector row's :data:`LINK_K` nearest rows by embedding cosine, kept
    at :data:`LINK_FLOOR` or above, as undirected pairs ``(a, b, cosine)`` with
    ``a < b`` and no pair twice. A row's candidates are the rows of its own
    cluster and of the :data:`LINK_CLUSTERS` - 1 clusters whose centres sit
    nearest, so the cost stays near linear in the row count. A row with no
    vector gets none. *progress*, in its counted link phase, hears the vector
    rows done after each cluster."""
    n = len(rows.ids)
    if n < 2 or rows.unit.shape[0] != n:
        return []
    lab = np.array([nodes[rid].cluster for rid in rows.ids])
    vec = [(c.id, c.centre) for c in clusters if c.centre is not None]
    if not vec:
        return []
    ids = np.array([cid for cid, _ in vec])
    cen = np.stack([centre for _, centre in vec]).astype(np.float32)
    d2 = ((cen[:, None, :] - cen[None, :, :]) ** 2).sum(-1)
    near = np.argsort(d2, axis=1)[:, :LINK_CLUSTERS]
    members = {int(cid): np.flatnonzero(lab == cid) for cid in ids}
    best: dict[tuple[int, int], float] = {}
    linked = 0
    for ci, cid in enumerate(ids):
        m = members[int(cid)]
        # Before this cluster's work: the rows of the clusters already done.
        progress.advance(linked)
        linked += len(m)
        if not len(m):
            continue
        cand = np.concatenate([members[int(ids[j])] for j in near[ci]])
        if len(cand) < 2:
            continue
        sim = rows.unit[m].astype(np.float32) @ rows.unit[cand].astype(np.float32).T
        sim[m[:, None] == cand[None, :]] = -1.0
        k = min(LINK_K, len(cand) - 1)
        top = np.argpartition(-sim, k - 1, axis=1)[:, :k]
        for r, i in enumerate(m):
            for t in top[r]:
                s = float(sim[r, t])
                if s < LINK_FLOOR:
                    continue
                j = int(cand[t])
                # Keyed by the unordered pair, so i->j and j->i are one link
                # (cosine is symmetric, so both carry the same score).
                best[(min(int(i), j), max(int(i), j))] = s
    out = []
    for (p, q), s in best.items():
        a, b = sorted((rows.ids[p], rows.ids[q]))
        out.append((a, b, round(s, 4)))
    out.sort()
    return out


#: Tokens in a cluster's topic label.


#: Rows nearest a weak cluster's centre tried for a title, in order.
TITLE_TRIES = 20


def _label_clusters(
    clusters: list[Cluster],
    nodes: dict[str, Placed],
    idf: dict[str, float],
    texts: dict[str, str] | None = None,
    names: set[str] | None = None,
    progress: BuildProgress = NO_PROGRESS,
) -> None:
    """Name each cluster from the terms its rows share (:mod:`memory_graph_names`:
    c-TF-IDF over tags, key namespaces and the words and phrases of their text,
    handles and ids pushed down). When even the best term is weak, the cluster
    takes the short title of its most typical row: the one nearest its centre,
    where the spread puts the most typical. No model call. *progress*, in its
    counted name phase, hears the rows' terms read, then the topics named, each
    topic counting as its share of the nodes."""
    members: dict[int, list[str]] = defaultdict(list)
    for rid, p in nodes.items():
        members[p.cluster].append(rid)
    texts = texts or {}
    scored, row_terms = cluster_terms(
        members,
        {rid: p.tokens for rid, p in nodes.items()},
        texts,
        names or set(),
        lambda t: t in idf and not _id_like(t),
        progress.advance,
    )
    used: set[str] = set()
    ordered = sorted(clusters, key=lambda c: (-c.count, c.id))
    # Biggest first, so a name two topics would share goes to the bigger one.
    for i, c in enumerate(ordered):
        progress.advance(len(nodes) + len(nodes) * i // len(ordered))
        terms = scored.get(c.id) or []
        rows = members.get(c.id) or []
        # Each candidate with the rows it comes from: per term, the rows that carry it.
        carrying = lambda t: [r for r in rows if t in row_terms.get(r, {})]  # noqa: E731
        candidates: list[tuple[str, list[list[str]]]] = []
        if not is_weak(terms):
            picked = name_terms(terms, rows, row_terms)
            name, made_of = _topic_name_from(picked)
            candidates.append((name, [carrying(t) for t in made_of]))
            # The next terms alone, for when the first name is already taken.
            candidates += [
                (topic_name([t]), [carrying(t)])
                for t, score in terms[1:4]
                if not is_weak([(t, score)])
            ]
        # Nearest the centre first: the rows whose text gives a title.
        near = sorted(rows, key=lambda r: (nodes[r].x - c.x) ** 2 + (nodes[r].y - c.y) ** 2)
        for r in near[:TITLE_TRIES]:
            title = memory_title(texts.get(r, ""), names or set())
            if title:
                candidates.append((topic_name([title]), [[r]]))
        name, parts = next(
            (cand for cand in candidates if cand[0] and cand[0] not in used),
            candidates[0] if candidates else ("", []),
        )
        if name:
            used.add(name)
            c.label = name
            c.label_rows = parts


#: Words in a topic's name, not counting the "&" between two tags.
TOPIC_WORDS = 3
#: Most characters in a two-tag name; a longer one keeps its first tag. The
#: graph wraps a name to two lines of about 18 characters.
TOPIC_CHARS = 30
#: Words a reader knows as letters: written in capitals in a topic's name.
_ACRONYMS = frozenset(
    "acp api aws cd ci cli cpu cr css db e2e ec2 gh gpt gpu html iam id js json jsonl kas llm mcp os"
    " oss pr qa rfc s3 sdk sso ssh ts ui url ux".split()
)
#: Words with a spelling of their own.
_SPELLED = {"i18n": "i18n", "github": "GitHub", "webkit": "WebKit", "kirocrew": "Kiro Crew"}
_WORD_SPLIT = re.compile(r"[-_./:\s]+")


#: Small words kept lower case inside a name ("Drive to Green").
_SMALL = frozenset("a an and as at by for in of on or the to via vs with".split())


def _title(word: str, inner: bool = False) -> str:
    low = word.lower()
    if inner and low in _SMALL:
        return low
    if low in _SPELLED:
        return _SPELLED[low]
    return low.upper() if low in _ACRONYMS else low[:1].upper() + low[1:]


def topic_name(tokens: Sequence[str]) -> str:
    """A short name for a topic from its most distinctive *tokens* (tags or key
    namespaces, best first): one to :data:`TOPIC_WORDS` title-case words, never
    cut. The best token that reads as a phrase (``pr-review``: "PR Review")
    names the topic alone; a one-word best token takes the next token after an
    "&" ("Git & Rebase") when the words and :data:`TOPIC_CHARS` fit. A word another token already gave
    (``review`` after ``pr-review``) is not repeated."""
    return _topic_name_from(tokens)[0]


def _topic_name_from(tokens: Sequence[str]) -> tuple[str, list[str]]:
    """:func:`topic_name` and the tokens the name is made of, in order: only
    those are its sources (a token the name leaves out gives it nothing)."""
    seen: set[str] = set()
    parts: list[tuple[str, list[str]]] = []
    for t in tokens:
        words = [w for w in _WORD_SPLIT.split(t) if w and w.lower().rstrip("s") not in seen]
        if not words:
            continue
        seen.update(w.lower().rstrip("s") for w in words)
        parts.append((t, [_title(w, inner=j > 0) for j, w in enumerate(words[:TOPIC_WORDS])]))
    if not parts:
        return "", []
    t0, first = parts[0]
    if len(first) == 1 and len(parts) > 1 and 1 + len(parts[1][1]) <= TOPIC_WORDS:
        both = f"{first[0]} & {' '.join(parts[1][1])}"
        if len(both) <= TOPIC_CHARS:
            return both, [t0, parts[1][0]]
    return " ".join(first), [t0]


def _token_key(token: str) -> str:
    return token.lower().replace("-", "").replace("_", "").replace(".", "")


#: An issue, PR or ticket reference: ``issue-15267``, ``pr16076``, ``#123``.
_ID_PREFIX = re.compile(r"^(?:issue|pr|#)[-_]?\d", re.IGNORECASE)
_LONG_NUMBER = re.compile(r"\d{4,}")


def _id_like(token: str) -> bool:
    """True for a token that is an id, not a word: an issue/PR/``#`` reference,
    a run of 4+ digits anywhere, or a bare number."""
    return bool(_ID_PREFIX.match(token) or _LONG_NUMBER.search(token)) or token.isdigit()


#: The label of the disc that holds the rows nothing else can place: no vector
#: and no token another row shares.
NO_TOPIC_LABEL = "No topic yet"


def _band(
    rows: Sequence[tuple[str, str]], extent: float, fps: dict[str, str]
) -> tuple[dict[str, Placed], list[Cluster]]:
    """The rows nothing else places, on one sunflower disc labelled
    :data:`NO_TOPIC_LABEL`; :func:`_settle_discs` then packs it into the same
    round shape as the topics, in the middle."""
    if not rows:
        return {}, []
    ordered = sorted(rows)
    r = math.sqrt(len(ordered)) * DISC_UNIT
    cx = extent + r + 20.0
    cid = -1
    nodes: dict[str, Placed] = {}
    for (rid, kind), (ox, oy) in zip(ordered, sunflower_disc(len(ordered), r)):
        nodes[rid] = Placed(kind, cx + float(ox), float(oy), cid, PLACED_BAND, [], fps.get(rid, ""))
    return nodes, [Cluster(cid, cx, 0.0, r, len(ordered), label=NO_TOPIC_LABEL)]


def _settle_discs(nodes: dict[str, Placed], clusters: list[Cluster]) -> None:
    """Give every topic the disc its rows need and push the discs apart.

    A row placed by its tokens lands at the mean of its tokens' places, which
    is often between topics, so it would sit over its neighbours' discs. Each
    cluster that took such rows grows to fit its count, its rows move onto its
    own disc (sunflower slots, nearest their place, so the vector rows keep
    their order), and then no two discs overlap. Deterministic: rows are taken
    in id order and every step is a fixed computation.
    """
    if not clusters:
        return
    members: dict[int, list[str]] = defaultdict(list)
    for rid in sorted(nodes):
        members[nodes[rid].cluster].append(rid)
    by_id = {c.id: c for c in clusters}
    grown = False
    for cid, rids in members.items():
        c = by_id.get(cid)
        if c is None or not any(nodes[r].placed_by == PLACED_TOKENS for r in rids):
            continue
        grown = True
        r_new = max(c.r, math.sqrt(len(rids)) * DISC_UNIT)
        offs = np.array([[nodes[r].x - c.x, nodes[r].y - c.y] for r in rids])
        dist = np.hypot(offs[:, 0], offs[:, 1])
        # Rows that landed off the disc come in to its edge, then all scale to the new disc.
        offs = (
            offs * np.minimum(1.0, c.r / np.maximum(dist, 1e-9))[:, None] * (r_new / max(c.r, 1e-9))
        )
        for r_id, (ox, oy) in zip(rids, sunflower_fit(offs, r_new)):
            nodes[r_id].x, nodes[r_id].y = c.x + float(ox), c.y + float(oy)
        c.r = r_new
    if len(clusters) < 2 or not (grown or any(c.id < 0 for c in clusters)):
        return
    cp = np.array([[c.x, c.y] for c in clusters], dtype=np.float64)
    rad = np.array([c.r for c in clusters], dtype=np.float64)
    # Pushing grown discs apart from where they sat leaves a big disc (the
    # no-topic one while a store is still embedding) hanging off the edge:
    # pack them all on the spiral again instead. Each topic keeps its side of
    # the map; the no-topic disc, whose rows have no side, takes the middle.
    gap = float(np.median(rad)) * 0.35
    step = (2.0 * float(rad.mean()) + gap) / math.sqrt(math.pi)
    topic = np.array([c.id >= 0 for c in clusters])
    want = (cp - (cp[topic].mean(0) if topic.any() else 0.0)) / step
    want[~topic] = 0.0
    moved = _pack(want, rad, rounds=200)
    shift = {
        c.id: (float(moved[i, 0] - c.x), float(moved[i, 1] - c.y)) for i, c in enumerate(clusters)
    }
    for p in nodes.values():
        dx, dy = shift.get(p.cluster, (0.0, 0.0))
        p.x += dx
        p.y += dy
    for i, c in enumerate(clusters):
        c.x, c.y = float(moved[i, 0]), float(moved[i, 1])


def write_layout(layout: Layout, path: Path, progress: BuildProgress = NO_PROGRESS) -> None:
    """Write *layout* to a fresh file at *path*. *progress*, in its counted save
    phase, hears the nodes written every :data:`REDACT_CHUNK` rows."""

    def node_rows() -> Iterable[tuple]:
        for i, (rid, p) in enumerate(layout.nodes.items()):
            if i % REDACT_CHUNK == 0:
                progress.advance(i)
            yield (rid, p.kind, p.x, p.y, p.cluster, p.placed_by, json.dumps(p.tokens), p.fp)

    path = Path(path)
    if path.exists():
        path.unlink()
    # Owner-only, like the store beside it: SQLite keeps an existing file's mode
    # and gives its journal the database's mode.
    os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600))
    db = sqlite3.connect(path)
    try:
        db.executescript(SCHEMA)
        if layout.proj is not None:
            db.execute(
                "INSERT INTO projection VALUES (?, ?, ?)",
                (layout.proj.dim, layout.proj.mean.tobytes(), layout.proj.basis.tobytes()),
            )
        db.executemany(
            "INSERT INTO clusters VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                (
                    c.id,
                    c.x,
                    c.y,
                    c.r,
                    c.count,
                    c.label,
                    None if c.centre is None else c.centre.tobytes(),
                    None if c.axes is None else c.axes.tobytes(),
                    c.scale,
                )
                for c in layout.clusters
            ),
        )
        db.executemany(
            "INSERT INTO name_parts VALUES (?, ?)",
            ((c.id, i) for c in layout.clusters if c.label for i in range(len(c.label_rows))),
        )
        db.executemany(
            "INSERT INTO name_rows VALUES (?, ?, ?)",
            (
                (c.id, i, rid)
                for c in layout.clusters
                if c.label
                for i, part in enumerate(c.label_rows)
                for rid in part
            ),
        )
        db.executemany(
            "INSERT INTO tokens VALUES (?, ?, ?, ?)",
            ((t, n, sx, sy) for t, (n, sx, sy) in layout.token_sums.items()),
        )
        db.executemany("INSERT INTO links VALUES (?, ?, ?)", layout.links)
        db.executemany(
            "INSERT INTO nodes (id, kind, x, y, cluster, placed_by, tokens, fp) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            node_rows(),
        )
        meta = {
            "version": LAYOUT_VERSION,
            "built_at": time.time(),
            "positions": 0,
            "n": len(layout.nodes),
            # The width read, usable or not, which needs_rebuild compares the store's width with.
            "embed_dim": layout.dim,
            "incr_count": 0,
            # Each disc's sunflower has a slot per row the build gave it.
            "slots": {str(c.id): c.count for c in layout.clusters},
            FORGET_CLEARS_NAMES: 1,
            NAME_ROWS: 1,
        }
        db.executemany(
            "INSERT INTO meta VALUES (?, ?)", ((k, json.dumps(v)) for k, v in meta.items())
        )
        db.commit()
    finally:
        db.close()


def build_sidecar(db_path: Path, out_path: Path, progress: BuildProgress = NO_PROGRESS) -> dict:
    """Read the store at *db_path*, lay it out and write *out_path*, telling
    *progress* each phase (:mod:`kiro_crew.memory_graph_progress`)."""
    t0 = time.perf_counter()
    rows = read_store(db_path, progress)
    layout = compute_layout(rows, progress)
    # Counted in memories: every laid-out row is one node written.
    progress.phase(PHASE_SAVE, total=len(layout.nodes))
    write_layout(layout, out_path, progress)
    # Whole only once the file is committed and closed.
    progress.end()
    prefill_redactions(db_path, out_path, layout, progress)
    by: dict[str, int] = defaultdict(int)
    for p in layout.nodes.values():
        by[p.placed_by] += 1
    return {
        "n": len(layout.nodes),
        "placed_by": dict(by),
        "clusters": len(layout.clusters),
        "seconds": round(time.perf_counter() - t0, 3),
        "bytes": Path(out_path).stat().st_size,
    }


def file_build_seconds(out_path: Path, seconds: float) -> None:
    """Keep a build's own time in the new file's meta, where the gateway reads it
    on adoption for its log line: the child's output goes nowhere. The build child
    (:mod:`kiro_crew.memory_graph_build_child`) files it."""
    db = sqlite3.connect(out_path)
    try:
        db.execute(
            "INSERT OR REPLACE INTO meta VALUES (?, ?)", (BUILD_SECONDS, json.dumps(seconds))
        )
        db.commit()
    finally:
        db.close()


#: Nodes redacted per batch by :func:`prefill_redactions`; progress is told after each.
REDACT_CHUNK = 2000


def prefill_redactions(
    db_path: Path, out_path: Path, layout: Layout, progress: BuildProgress = NO_PROGRESS
) -> None:
    """Redact every node's id and label into the new file's ``redacted`` table,
    in this build's own process, so the gateway's first read of the graph finds
    them instead of running the chain for each (:mod:`kiro_crew.memory_graph_redact`).
    A context whose exemptions differ from the gateway's files them under other
    keys, which the gateway then never asks for: it redacts those itself, once.
    """
    from kiro_crew import memory_graph_redact as graph_redact
    from kiro_crew.memory_graph_files import LABEL_CHARS
    from kiro_crew.memory_graph_service import node_labels

    nodes = [{"id": rid, "kind": p.kind} for rid, p in layout.nodes.items()]
    # Two passes over the nodes, counted as one: their texts read, then redacted.
    n = len(nodes)
    progress.phase(PHASE_TITLES, total=2 * n, rows=n)
    try:
        labels = node_labels(db_path, nodes, progress.advance)
    except sqlite3.DatabaseError:
        # A store with no text to label by (an old or partial schema): ids only.
        labels = {}
    db = sqlite3.connect(out_path)
    try:
        filed: list[tuple[str, str, bytes, str]] = []

        def none_filed(_keys: Sequence[bytes]) -> dict[bytes, str]:
            return {}

        store: graph_redact.Store = (none_filed, filed.extend)
        for s in range(0, len(nodes), REDACT_CHUNK):
            part = [n["id"] for n in nodes[s : s + REDACT_CHUNK]]
            graph_redact.redact_many([(i, None) for i in part], store, [(i, "id") for i in part])
            graph_redact.redact_many(
                [(labels.get(i, ""), LABEL_CHARS) for i in part],
                store,
                [(i, "label") for i in part],
            )
            progress.advance(n + s + len(part))
        db.executemany("INSERT OR REPLACE INTO redacted VALUES (?, ?, ?, ?)", filed)
        db.commit()
    finally:
        db.close()
    # Whole only once the titles are committed.
    progress.end()


#: Environment that pins every BLAS backend numpy may use to one thread. On a
#: loaded 32-core host the default thread pool made a 23k build 300x slower.
ONE_THREAD_ENV = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "VECLIB_MAXIMUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
}


def spawn_rebuild(db_path: Path, out_path: Path) -> subprocess.Popen:
    """Start a full build of *db_path* into *out_path* in a child process.

    Returns at once; the caller polls the process and, once it exits 0, hands
    *out_path* to :meth:`kiro_crew.memory_graph_sidecar.LayoutSidecar.adopt`.

    The child's stdin is a pipe whose write end the caller holds (``proc.stdin``),
    and the child is given the caller's pid and creation token
    (:func:`kiro_crew.embeddings_child.parent_identity_argv`): it exits with
    ``OWNER_GONE_EXIT`` once the last holder of that end closes it or that pid is
    gone, on Windows once that pid is gone (:mod:`kiro_crew.memory_graph_build_child`, which states the worst
    case). The caller keeps ``proc.stdin`` open for as long as it wants the build.

    The pipe is opened on Windows too, where no thread in the child reads it and
    the pid alone ties the child: so the spawn, and the caller's close of
    ``proc.stdin``, are one path on every platform. Nothing on Windows waits on
    the pipe, so it costs one idle handle there.

    The child keeps its progress in the status file beside *out_path*
    (:func:`kiro_crew.memory_graph_progress.progress_path`), which the caller
    removes with *out_path*.
    """
    from kiro_crew.embeddings_child import _child_creationflags, parent_identity_argv
    from kiro_crew.platform_compat import isolated_python_argv

    env = {**os.environ, **ONE_THREAD_ENV}
    return subprocess.Popen(
        isolated_python_argv(
            "-P",
            "-m",
            "kiro_crew.memory_graph_build_child",
            "build",
            str(db_path),
            str(out_path),
            *parent_identity_argv(),
        ),
        env=env,
        # Python creates the caller's end close-on-exec and not inheritable, so
        # an exec closes it and no spawned child inherits it; only a fork that has
        # not yet exec'd or closed its descriptors also holds it.
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # No console window on Windows (a gateway with no console would open one),
        # and below-normal priority, as the other background children do.
        creationflags=_child_creationflags(),
    )


__all__ = [
    "Cluster",
    "Layout",
    "Placed",
    "Projection",
    "StoreRows",
    "band_group",
    "vector_fingerprint",
    "jitter",
    "build_sidecar",
    "compute_layout",
    "local_position",
    "nearest_cluster",
    "read_store",
    "row_tokens",
    "sidecar_path",
    "spawn_rebuild",
    "token_cap",
    "token_position",
    "usable_tokens",
    "write_layout",
]
