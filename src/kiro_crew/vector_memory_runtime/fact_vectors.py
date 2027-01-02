"""The stored vectors of a large resident fact set, held as one float32 matrix.

``semantic._SemanticScoringSet`` keeps every active fact in memory while the store is
unchanged. A set of fewer than :data:`MIN_ROWS` rows keeps each vector on its own row
and is scored row by row. From that size on the vectors sit in one matrix, and a question
is compared with hundreds of them at a time. The matrix replaces the rows' blobs: the rows
carry no ``embedding`` of their own, and :meth:`FactVectors.blob` gives one back byte for
byte.

**Slots.** A vector lives in one slot of the matrix, and a slot is written once. A write
to a fact puts the new vector into the next unused slot, and the patched set points its
row there. A set still being ranked by another thread keeps its own slot table, so it reads
exactly its own vectors without a lock. A slot no row points to is dead; when the unused
slots run out, the live ones are copied into a new matrix.

**Exact cosines.** :meth:`FactVectors.cosines` is the formula of
``embedding.stored_similarity_scorer``: a float64 dot and ``numpy.linalg.norm`` (the
square root of a vector's dot with itself), 0.0 for a row with no vector of the
question's width or with a zero denominator. Rows are stacked as 1 x n by n x 1 products,
which numpy computes with one BLAS dot per row, the same call ``vec @ q`` makes. A
matrix-vector product would add in another order. A BLAS may still round the last bit of
a dot by the place of the vector in memory. That bit decides only a tie, of two scores or
of a cosine with the gate's floor, as it does when each row is scored by itself.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

#: A set with fewer rows keeps its vectors on the rows and is scored row by row.
MIN_ROWS = 512

#: Unused slots a new matrix has at least, for the writes that follow.
_MIN_SPARE_SLOTS = 256

#: Rows widened to float64 at a time.
_WIDE_ROWS = 512

#: Vector bytes gathered before they become one block while a table is read. More than
#: SQLite takes to join the vectors of one step: glibc returns a freed block to the system
#: only when it is larger than the buffers freed before it.
_BLOCK_BYTES = 8 * 1024 * 1024


def _vector_bytes(blob: object) -> int | None:
    """The length of a stored vector, 0 for a row without one, ``None`` for anything else."""
    if blob is None:
        return 0
    if isinstance(blob, bytes) and blob and len(blob) % 4 == 0:
        return len(blob)
    return None


class _Matrix:
    """Vectors and their norms by slot. Slots below ``used`` never change."""

    __slots__ = ("np", "vectors", "norms", "used")

    def __init__(self, np: Any, capacity: int, width: int):
        self.np = np
        # Memory the system hands out only when a slot is written.
        self.vectors = np.empty((capacity, width), dtype=np.float32)
        self.norms = np.empty(capacity, dtype=np.float64)
        self.used = 0

    def append(self, rows: Any) -> int:
        """Write *rows* into the next slots; the first slot used."""
        np = self.np
        first, end = self.used, self.used + len(rows)
        self.vectors[first:end] = rows
        for start in range(first, end, _WIDE_ROWS):
            stop = min(start + _WIDE_ROWS, end)
            wide = self.vectors[start:stop].astype(np.float64)
            self.norms[start:stop] = np.sqrt((wide[:, None, :] @ wide[:, :, None])[:, 0, 0])
        self.used = end
        return first


def _new_matrix(np: Any, live: int, width: int) -> _Matrix:
    return _Matrix(np, live + max(_MIN_SPARE_SLOTS, live // 16), width)


class FactVectors:
    """Where each row of one resident set finds its vector.

    ``slots[i]`` is row ``i``'s slot, -1 for a row without a vector.
    """

    __slots__ = ("_np", "_matrix", "_slots")

    def __init__(self, np: Any, matrix: _Matrix | None, slots: Any):
        self._np = np
        self._matrix = matrix
        self._slots = slots

    @property
    def width(self) -> int:
        """Components of each vector; 0 while no row has one."""
        return 0 if self._matrix is None else int(self._matrix.vectors.shape[1])

    def stored_bytes(self) -> int:
        """Bytes of the vectors the rows hold, dead and unused slots left out."""
        return int(self._np.count_nonzero(self._slots >= 0)) * self.width * 4

    def blob(self, row: int) -> bytes | None:
        """Row *row*'s ``embedding`` column as stored."""
        slot = int(self._slots[row])
        if slot < 0 or self._matrix is None:
            return None
        return bytes(self._matrix.vectors[slot].tobytes())

    def patched(self, out: int | None, added: dict[str, object] | None) -> FactVectors | None:
        """The vectors of the set without row *out* and with the row *added* at its end.

        ``None`` when the new vector does not fit this matrix (another width). The caller
        holds the store lock, so two writes never take the same slot.
        """
        np = self._np
        slots = self._slots if out is None else np.delete(self._slots, out)
        matrix = self._matrix
        if added is not None:
            blob = added.get("embedding")
            size = _vector_bytes(blob)
            if size is None or (size and matrix is not None and size != 4 * self.width):
                return None
            slot = -1
            if size:
                if matrix is None:
                    matrix = _new_matrix(np, 1, size // 4)
                elif matrix.used == len(matrix.vectors):
                    matrix, slots = self._compacted(slots)
                slot = matrix.append(np.frombuffer(blob, dtype=np.float32)[None, :])
            slots = np.append(slots, np.int64(slot))
        return FactVectors(np, matrix, slots)

    def _compacted(self, slots: Any) -> tuple[_Matrix, Any]:
        """A new matrix holding only the slots *slots* points to, and *slots* renumbered."""
        np, old = self._np, self._matrix
        assert old is not None
        held = slots >= 0
        live = slots[held]
        matrix = _new_matrix(np, len(live) + 1, self.width)
        count = len(live)
        for start in range(0, count, _WIDE_ROWS):
            part = live[start : start + _WIDE_ROWS]
            matrix.vectors[start : start + len(part)] = old.vectors[part]
        matrix.norms[:count] = old.norms[live]
        matrix.used = count
        renumbered = np.full(len(slots), -1, dtype=np.int64)
        renumbered[held] = np.arange(count)
        return matrix, renumbered

    def cosines(self, rows: Any, question: list[float]) -> Any:
        """The exact cosine of each row number in *rows* with *question*, as float64."""
        np, matrix = self._np, self._matrix
        rows = np.asarray(rows, dtype=np.int64)
        found = np.zeros(len(rows), dtype=np.float64)
        vector = np.asarray(question, dtype=np.float64)
        with np.errstate(all="ignore"):
            norm = float(np.linalg.norm(vector))
            if not norm or matrix is None or len(vector) != self.width:
                return found
            slots = self._slots[rows]
            held = np.flatnonzero(slots >= 0)
            for start in range(0, len(held), _WIDE_ROWS):
                part = held[start : start + _WIDE_ROWS]
                taken = slots[part]
                wide = matrix.vectors[taken].astype(np.float64)
                dots = (wide[:, None, :] @ vector[:, None])[:, 0, 0]
                denominators = matrix.norms[taken] * norm
                found[part] = np.divide(
                    dots, denominators, out=np.zeros(len(part)), where=denominators != 0
                )
        return found


class RowReader:
    """Collects the scoring rows of one SELECT, moving their vectors into one matrix.

    :meth:`collect` is the collector of a ``one_step_reads.PackedRows``, which calls it
    once more when the read falls back to another path. Each vector is copied out of its
    row as the row arrives, so the vectors of the whole table never sit in memory as
    thousands of separate byte strings whose freed space the process could not give back.

    ``vectors`` is set afterwards. It stays ``None``, and the rows keep their
    ``embedding``, without numpy, below :data:`MIN_ROWS` rows, and when the table holds
    vectors of more than one width.
    """

    def __init__(self, np: Any) -> None:
        self._np = np
        self.vectors: FactVectors | None = None

    def collect(self, given: Iterable[Any]) -> list[dict[str, object]]:
        """The *given* rows as dicts, with their vectors moved into :attr:`vectors`."""
        self.vectors = None
        rows: list[dict[str, object]] = []
        if self._np is None:
            return [dict(raw) for raw in given]
        slots: list[int] = []
        blocks: list[bytearray] = []
        count = 0
        width = 0  # bytes of every vector met so far
        moving = False
        mixed = False
        for raw in given:
            row = dict(raw)
            rows.append(row)
            if mixed:
                continue
            size = _vector_bytes(row["embedding"])
            if size is None or (size and width and size != width):
                mixed = True
                if moving:
                    self._put_back(rows, slots, blocks, width)
                continue
            width = width or size
            if moving:
                count = self._move(row, slots, blocks, count)
            elif len(rows) >= MIN_ROWS:
                moving = True
                for held in rows:
                    count = self._move(held, slots, blocks, count)
        if moving and not mixed:
            self.vectors = self._assembled(slots, blocks, count, width)
        return rows

    @staticmethod
    def _move(row: dict[str, object], slots: list[int], blocks: list[bytearray], count: int) -> int:
        blob = row.pop("embedding")
        if not isinstance(blob, bytes):
            slots.append(-1)
            return count
        if not blocks or len(blocks[-1]) >= _BLOCK_BYTES:
            blocks.append(bytearray())
        blocks[-1] += blob
        slots.append(count)
        return count + 1

    @staticmethod
    def _put_back(
        rows: list[dict[str, object]], slots: list[int], blocks: list[bytearray], width: int
    ) -> None:
        """Give every row whose vector was moved its ``embedding`` again."""
        blobs = (
            bytes(block[start : start + width])
            for block in blocks
            for start in range(0, len(block), width)
        )
        for row, slot in zip(rows, slots):
            row["embedding"] = next(blobs) if slot >= 0 else None

    def _assembled(
        self, slots: list[int], blocks: list[bytearray], count: int, width: int
    ) -> FactVectors:
        np = self._np
        table = np.array(slots, dtype=np.int64)
        if not count:
            return FactVectors(np, None, table)
        matrix = _new_matrix(np, count, width // 4)
        blocks.reverse()
        while blocks:
            # Popped, so a block's memory is free before the next one is copied.
            matrix.append(np.frombuffer(blocks.pop(), dtype=np.float32).reshape(-1, width // 4))
        return FactVectors(np, matrix, table)
