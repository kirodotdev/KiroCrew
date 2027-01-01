"""A day's token rows reduced to what the spend breakdown adds up, and the pass that adds them.

``usage_cost.cost_breakdown`` sums a window of token rows. Parsing a row and deciding what it
is (its model, channel, category, purpose, whether it counts in each unit) is most of that
work and depends on the row alone, so a closed day's shard is reduced once to a
:class:`DayTable`: one entry per row that counts, in file order, as parallel columns of
numbers and small ids into per-table name lists. The table is kept in a derived cache
(:mod:`telemetry_spend_day_cache`) and the next open adds its columns up instead of parsing
the shard.

The sums are added row by row in shard order and file order, exactly as the pass over the raw
rows added them, so a table yields the same floating-point totals to the last bit (a merge of
per-day subtotals would not). :func:`replay` is that addition, for every unit at once, over
the tables of a window.

This module reads no row and knows no classification: the caller hands it the classified
values. It imports nothing from the usage handlers.
"""

from __future__ import annotations

from typing import Any, Iterable, Sequence

#: The ways a row can count, by name. ``credits`` is the credits view; ``cost_split`` the
#: dollar view beside it in a window that has both units (only turns billed in dollars);
#: ``cost`` the dollar view of a window with no credits.
MODES = ("credits", "cost_split", "cost")

KINDS = ("slot", "model", "channel", "category", "purpose", "app", "transcript")
#: Kinds whose id 0 is the empty string: a row with no app or transcript.
_BLANK_FIRST = frozenset({"app", "transcript"})
_INT_COLUMNS = (*KINDS, "used", "window", "flags")
_FLAG_CREDITS, _FLAG_COST = 1, 2

#: Most rows a table holds. A day's shard is reduced to several tables, so no step (reading
#: or writing a file, replaying, streaming the open day) holds more than this many rows.
CHUNK_ROWS = 20_000

#: Most a table's strings may add up to (stamps and names, by length) before it is closed,
#: whatever its row count: a frame is refused past ``telemetry_spend_day_cache.MAX_FRAME_BYTES``
#: decoded, and a name is as long as its row allows. A name costs up to six bytes a character
#: once JSON has escaped it, so this stays well inside that limit.
CHUNK_BYTES = 8 * 1024 * 1024

#: A window's context bands are absolute token counts; see ``cost_breakdown``.
_BAND_TOKENS = 200_000
_TOP_BAND = 5


class DayTable:
    """The rows of one shard that count in some unit, as columns."""

    __slots__ = (
        "names", "_ids", "ts_raw", "ts", "values", "n", "size", "_columns", "_id_maps", "_name_lists",
        *_INT_COLUMNS,
    )  # fmt: skip

    def __init__(self) -> None:
        self.names: dict[str, list[str]] = {k: [""] if k in _BLANK_FIRST else [] for k in KINDS}
        self._ids: dict[str, dict[str, int]] = {
            k: {"": 0} if k in _BLANK_FIRST else {} for k in KINDS
        }
        self.ts_raw: list[str] = []
        self.ts: list[float] = []
        self.values: list[list[float | None]] = [[] for _ in MODES]
        self.n = 0
        #: The length of the strings held, by characters: what :data:`CHUNK_BYTES` bounds.
        self.size = 0
        # The ids of each kind of name, and the three plain numbers of a row.
        self.slot: list[int] = []
        self.model: list[int] = []
        self.channel: list[int] = []
        self.category: list[int] = []
        self.purpose: list[int] = []
        self.app: list[int] = []
        self.transcript: list[int] = []
        self.used: list[int] = []
        self.window: list[int] = []
        self.flags: list[int] = []
        self._columns = [getattr(self, k) for k in KINDS]
        self._id_maps = [self._ids[k] for k in KINDS]
        self._name_lists = [self.names[k] for k in KINDS]

    def add(
        self,
        ts_raw: str,
        ts: float,
        labels: tuple[str, ...],
        used: int,
        window: int,
        billed_credits: bool,
        billed_cost: bool,
        values: Sequence[float | None],
    ) -> None:
        """Append one row. *labels* has a name for each of :data:`KINDS`, in order; *values* is
        its amount per mode (``None`` where the row does not count in that mode)."""
        self.ts_raw.append(ts_raw)
        self.size += len(ts_raw) + 100
        self.ts.append(ts)
        for column, ids, names, name in zip(self._columns, self._id_maps, self._name_lists, labels):
            idx = ids.get(name)
            if idx is None:
                idx = ids[name] = len(names)
                names.append(name)
                self.size += len(name)
            column.append(idx)
        self.used.append(used)
        self.window.append(window)
        self.flags.append(
            (_FLAG_CREDITS if billed_credits else 0) | (_FLAG_COST if billed_cost else 0)
        )
        for column, value in zip(self.values, values):
            column.append(value)
        self.n += 1

    def to_json(self) -> dict[str, Any]:
        doc: dict[str, Any] = {"n": self.n, "names": self.names, "ts_raw": self.ts_raw}
        doc["ts"] = self.ts
        for col in _INT_COLUMNS:
            doc[col] = getattr(self, col)
        # A mode no row counts in is one ``null`` instead of a column of them.
        doc["values"] = [col if any(v is not None for v in col) else None for col in self.values]
        return doc

    @classmethod
    def from_json(cls, doc: dict[str, Any]) -> DayTable:
        """The table *doc* holds, or a ``ValueError``/``KeyError``/``TypeError`` for one that is
        not a table this build wrote (the caller rebuilds it)."""
        t = cls()
        t.n = n = doc["n"]
        if type(n) is not int or n != len(doc["ts_raw"]):  # before a column is sized by it
            raise ValueError("row count")
        t.names = {k: list(doc["names"][k]) for k in KINDS}
        t.ts_raw, t.ts = doc["ts_raw"], doc["ts"]
        for col in _INT_COLUMNS:
            setattr(t, col, doc[col])
        t.values = [col if col is not None else [None] * n for col in doc["values"]]
        if len(t.values) != len(MODES):
            raise ValueError("modes")
        columns = [t.ts_raw, t.ts, *(getattr(t, c) for c in _INT_COLUMNS), *t.values]
        if any(not isinstance(c, list) or len(c) != n for c in columns):
            raise ValueError("column length")
        if not all(isinstance(s, str) for s in t.ts_raw):
            raise TypeError("ts_raw")
        numbers = (float, int)
        if not set(map(type, t.ts)) <= {*numbers}:
            raise TypeError("ts")
        for ints in (t.used, t.window, t.flags):
            if set(map(type, ints)) - {int}:
                raise TypeError("int column")
        if n and not 0 <= min(t.flags) <= max(t.flags) <= _FLAG_CREDITS | _FLAG_COST:
            raise ValueError("flags")
        for values in t.values:
            if not set(map(type, values)) <= {*numbers, type(None)}:
                raise TypeError("value column")
        for kind in KINDS:
            ids, names = getattr(t, kind), t.names[kind]
            if kind in _BLANK_FIRST and (not names or names[0] != ""):
                raise ValueError(kind)
            if not all(isinstance(s, str) for s in names) or (
                n and (min(ids) < 0 or max(ids) >= len(names))
            ):
                raise ValueError(kind)
            if set(map(type, ids)) - {int}:
                raise TypeError(kind)
        return t


class SpendState:
    """One mode's sums over a window: the accumulators ``cost_breakdown`` reads.

    :attr:`cur_tot` and the rest are those the pass over the raw rows kept, with the same
    shapes; :meth:`finish` makes them from the counters :meth:`add` keeps, which are plain
    lists because the pass adds to them once per row.
    """

    def __init__(self) -> None:
        self.cur_tot: dict[str, Any] = {"credits": 0.0, "turns": 0}
        self.prev_tot: dict[str, Any] = {"credits": 0.0, "turns": 0}
        self.by_model: dict[str, dict[str, Any]] = {}
        self.by_channel: dict[str, dict[str, Any]] = {}
        self.by_category: dict[str, dict[str, Any]] = {}
        self.by_purpose: dict[str, dict[str, Any]] = {}
        self.prev_model: dict[str, float] = {}
        self.prev_channel: dict[str, float] = {}
        self.prev_category: dict[str, float] = {}
        self.prev_purpose: dict[str, float] = {}
        self.bands: dict[int, list[float]] = {}
        self.convos: dict[str, dict[str, Any]] = {}
        self.prev_slot: dict[str, float] = {}
        self.prev_transcript: dict[str, str] = {}
        self.no_slot: dict[str, Any] = {"credits": 0.0, "turns": 0}
        self.priciest: dict[str, Any] = {"credits": 0.0, "slot": "", "ts": ""}
        self.high_context = 0.0
        # Counters, keyed by name and in the order the rows first reached them: [credits, turns].
        # A session's is [credits, turns, peak %, first ts, last ts, occupancy points,
        # transcript, app].
        self._cur = [0.0, 0]
        self._prev = [0.0, 0]
        self._none = [0.0, 0]
        self._groups: list[dict[str, list[Any]]] = [{}, {}, {}, {}]
        self._sessions: dict[str, list[Any]] = {}
        self._prev_groups: list[dict[str, float]] = [{}, {}, {}, {}]
        # Per table: the counter behind each local id, found when its first row is added.
        self._cells: list[list[Any]] = []
        self._session_cells: list[Any] = []
        self._t: DayTable
        self._group_columns: list[list[int]] = []
        self._group_names: list[list[str]] = []

    def begin(self, t: DayTable) -> None:
        self._t = t
        self._group_columns = [getattr(t, k) for k in _GROUP_KINDS]
        self._group_names = [t.names[k] for k in _GROUP_KINDS]
        self._cells = [[None] * len(t.names[k]) for k in _GROUP_KINDS]
        self._session_cells = [None] * len(t.names["slot"])

    def add(self, i: int, cur: bool, credits: float, used: int, window: int, high: int) -> None:
        """Add row *i* of the current table, on the window's side or the preceding one's."""
        t = self._t
        nm = t.names
        slot_i = t.slot[i]
        slot = nm["slot"][slot_i]
        if not cur:
            tot = self._prev
            tot[0] += credits
            tot[1] += 1
            for group, column, names in zip(
                self._prev_groups, self._group_columns, self._group_names
            ):
                name = names[column[i]]
                group[name] = group.get(name, 0.0) + credits
            self.prev_slot[slot] = self.prev_slot.get(slot, 0.0) + credits
            transcript = nm["transcript"][t.transcript[i]]
            if slot and transcript:
                self.prev_transcript[slot] = transcript
            return

        tot = self._cur
        tot[0] += credits
        tot[1] += 1
        if credits > self.priciest["credits"]:
            self.priciest = {"credits": credits, "slot": slot, "ts": t.ts_raw[i]}
        for cells, counters, column, names in zip(
            self._cells, self._groups, self._group_columns, self._group_names
        ):
            idx = column[i]
            cell = cells[idx]
            if cell is None:
                cell = cells[idx] = counters.setdefault(names[idx], [0.0, 0])
            cell[0] += credits
            cell[1] += 1

        if used > 0 and credits > 0:
            band = min(used // _BAND_TOKENS, _TOP_BAND)
            self.bands.setdefault(band, []).append(credits)
            if used >= high:
                self.high_context += credits

        if not slot:
            self._none[0] += credits
            self._none[1] += 1
            return
        ts_epoch = t.ts[i]
        c = self._session_cells[slot_i]
        if c is None:
            c = self._session_cells[slot_i] = self._sessions.setdefault(
                slot, [0.0, 0, 0.0, ts_epoch, ts_epoch, [], "", ""]
            )
        c[0] += credits
        c[1] += 1
        if ts_epoch < c[3]:
            c[3] = ts_epoch
        if ts_epoch > c[4]:
            c[4] = ts_epoch
        if t.app[i]:
            c[7] = nm["app"][t.app[i]]
        if t.transcript[i]:
            c[6] = nm["transcript"][t.transcript[i]]
        if used > 0 and window > 0:
            pct = used / window * 100.0
            if pct > c[2]:
                c[2] = pct
            c[5].append((ts_epoch, pct))

    def finish(self) -> SpendState:
        """Make the accumulators from the counters."""
        self.cur_tot = {"credits": self._cur[0], "turns": self._cur[1]}
        self.prev_tot = {"credits": self._prev[0], "turns": self._prev[1]}
        self.no_slot = {"credits": self._none[0], "turns": self._none[1]}
        for table, counters in zip(
            (self.by_model, self.by_channel, self.by_category, self.by_purpose), self._groups
        ):
            for name, (credits, turns) in counters.items():
                table[name] = {"name": name, "credits": credits, "turns": turns}
        self.prev_model, self.prev_channel, self.prev_category, self.prev_purpose = (
            self._prev_groups
        )
        for slot, c in self._sessions.items():
            self.convos[slot] = {
                "slot": slot,
                "credits": c[0],
                "turns": c[1],
                "peak_pct": c[2],
                "first_ts": c[3],
                "last_ts": c[4],
                "_occ": c[5],
                "transcript": c[6],
                "app": c[7],
            }
        return self


_GROUP_KINDS = ("model", "channel", "category", "purpose")


#: The mode of a dollar window with no credits: it counts turns no unit billed too.
_UNBILLED_INCLUSIVE = MODES[2]


def replay(
    tables: Iterable[DayTable],
    prior_cutoff: float,
    cutoff: float,
    upper: float,
    high_tokens: int,
    modes: Sequence[str] = MODES,
) -> tuple[dict[str, SpendState], bool, bool]:
    """Add the rows of *tables* (shard order) that fall in the window or the period before it.

    A row stamped before *prior_cutoff* or at or after *upper* is left out; one before
    *cutoff* is the preceding period's, the rest the window's. Returns the sums for each of
    *modes*, whether a row of the window billed credits, and whether one billed dollars
    (what decides the window's unit).

    The dollar mode that also counts turns no unit billed is read only by a window with no
    credits at all, so it is dropped from the result, and not added to, from the first row of
    the window that bills credits.
    """
    states = {m: SpendState() for m in modes}
    which = {m: MODES.index(m) for m in modes}
    saw_credits = saw_cost = False
    for t in tables:
        live = list(states.items())
        for _mode, st in live:
            st.begin(t)
        columns = [t.values[which[m]] for m, _st in live]
        rows = zip(range(t.n), t.ts, t.flags, t.used, t.window, *columns)
        for i, ts, flags, used, window, *amounts in rows:
            if ts < prior_cutoff or ts >= upper:
                continue
            cur = ts >= cutoff
            if cur and flags:
                saw_cost = saw_cost or bool(flags & _FLAG_COST)
                if flags & _FLAG_CREDITS and not saw_credits:
                    saw_credits = True
                    states.pop(_UNBILLED_INCLUSIVE, None)
            for (mode, st), amount in zip(live, amounts):
                if amount is not None and (mode != _UNBILLED_INCLUSIVE or not saw_credits):
                    st.add(i, cur, amount, used, window, high_tokens)
    for st in states.values():
        st.finish()
    return states, saw_credits, saw_cost
