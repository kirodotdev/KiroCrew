"""``memory.lesson_fold``: near-duplicate rules folded out of the rule block at render.

Pinned: ``off`` renders today's block byte for byte and records no stage field;
``enforce`` leaves folded rows out, records their ``(leader, folded)`` id pairs,
prints the fold line and does not count them as budget omissions, on the default
and the private store alike; a stored ``shadow`` reads as ``enforce``. A user-taught row is
never folded; a missing, zero, mismatched or unattributed vector never folds; a
row with a NOT-clause folds only into a leader with that clause, and stays when
none has it; and leaders never chain.
"""

from __future__ import annotations

import json
import math
import struct
from datetime import datetime, timedelta, timezone

import pytest
from member_memory_helpers import declare_v2_store

from kiro_crew import injection_receipts, memory_lesson_fold, memory_stores, vector_memory
from kiro_crew.config.memory_sections import MemoryConfig, lesson_fold_mode_from
from kiro_crew.config.section_builders import _build_memory_config
from kiro_crew.recall_pool import lessons_args
from kiro_crew.vector_memory import VectorMemoryStore, open_member_database

STAGE = injection_receipts.LESSON_FOLD
_DIM = 4
_SIG = "test-space"
_T0 = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)


def _vec(angle: float) -> list[float]:
    """A unit vector at *angle* radians from the x axis (cosine to x is cos(angle))."""
    return [math.cos(angle), math.sin(angle), 0.0, 0.0]


@pytest.fixture(params=["default", "private"])
def store(request, tmp_path, monkeypatch):
    # Every write gets its own, strictly later stamp, so "newest first" never rests
    # on the clock's resolution.
    ticks = iter(range(1, 1_000_000))
    monkeypatch.setattr(
        vector_memory,
        "_now_iso",
        lambda: (_T0 + timedelta(microseconds=next(ticks))).isoformat(),
    )
    if request.param == "default":
        opened = VectorMemoryStore(db_path=tmp_path / "memory.db", embedding_dim=_DIM)
        opened.init()
    else:
        monkeypatch.setattr(memory_stores, "memory_stores_root", lambda: tmp_path / "memory_stores")
        directory = declare_v2_store(tmp_path, "member-alice")
        opened = open_member_database(
            directory / "memory.db",
            member_id="alice",
            store_id="member-alice",
            embedding_dim=_DIM,
        )
    opened.reconcile_embedding_space(_SIG)
    try:
        yield opened
    finally:
        opened.close()


_seq = iter(range(1, 1_000_000))


def _put(
    store,
    rule: str,
    vec: list[float] | bytes | None = None,
    *,
    source: str = "consolidation",
    scope: str | None = None,
    negative: str | None = None,
    legacy: bool = False,
) -> str:
    """Store *rule* as a new, newest row and give it vector *vec*; returns its key.

    The row is written under a unique placeholder, so the write path's own dedup
    never merges it, then its value and vector are set to what the test needs.
    """
    placeholder = f"placeholder{next(_seq)} " + " ".join(f"w{next(_seq)}" for _ in range(8))
    result = store.write_lesson(
        placeholder, category="knowledge", source=source, applies="always", repo_scope=scope
    )
    assert result.outcome.value == "inserted"
    row = next(r for r in store.get_lessons() if json.loads(r["value_json"])["rule"] == placeholder)
    value = json.loads(row["value_json"])
    value["rule"] = rule
    if negative:
        value["negative"] = negative
    if legacy:
        # The old in-band string form: the rule and its clause in one string.
        value = f"{rule} — NOT: {negative}" if negative else rule
    if isinstance(vec, bytes) or vec is None:
        blob = vec
    else:
        blob = struct.pack(f"{len(vec)}f", *vec)
    with store._db_lock:
        store.db.execute(
            f"UPDATE {store._sem_rel} SET value_json = ?, embedding = ? "
            f"WHERE key = ?{store._sem_guard}",
            (json.dumps(value), blob, row["key"]),
        )
        store.db.commit()
    return row["key"]


def _block(store, mode: str | None, *, budget: int = 20_000, project=None) -> tuple[str, dict]:
    kwargs = {} if mode is None else {"lesson_fold": mode}
    with injection_receipts.collect() as receipts:
        out = store.get_lessons_context(
            "",
            background=True,
            hard_cap=99_000,
            directive_budget=budget,
            experience_budget=500,
            project_dir=project,
            **kwargs,
        )
    return out, receipts


def _pairs(store) -> list[list[str]]:
    return _block(store, "enforce")[1][STAGE]["pairs"]


NOTICE_1 = memory_lesson_fold.FOLD_NOTICE.format(count=1)


class TestTheModes:
    def test_off_is_todays_block_and_records_no_stage(self, store):
        _put(store, "Run the linter before every commit", _vec(0.0))
        _put(store, "Lint before you commit", _vec(0.1))
        default, default_receipts = _block(store, None)
        off, off_receipts = _block(store, "off")
        assert off == default
        assert off_receipts == default_receipts
        assert STAGE not in off_receipts

    def test_enforce_leaves_the_copy_out_and_says_so(self, store):
        older = _put(store, "Run the linter before every commit", _vec(0.0))
        newer = _put(store, "Lint before you commit", _vec(0.1))
        other = _put(store, "Write tests first", _vec(1.5))
        out, receipts = _block(store, "enforce")
        assert "Run the linter before every commit" not in out
        assert "Lint before you commit" in out and "Write tests first" in out
        assert NOTICE_1 in out.split("[End of learned corrections]")[0]
        # A fold is not a budget omission.
        assert "-character rule budget" not in out
        assert receipts[injection_receipts.LESSONS] == {"ids": [other, newer], "omitted": 0}
        assert receipts[STAGE]["pairs"] == [[newer, older]]

    def test_enforce_leaves_out_exactly_what_its_receipt_names(self, store):
        older = _put(store, "Run the linter before every commit", _vec(0.0))
        newer = _put(store, "Lint before you commit", _vec(0.1))
        tests = _put(store, "Write tests first", _vec(1.5))
        always = _put(store, "Always write the tests first", _vec(1.55))
        _, off_receipts = _block(store, "off")
        _, receipts = _block(store, "enforce")
        logged = receipts[STAGE]
        assert logged["mode"] == "enforce"
        assert logged["would_drop"] == sorted([older, tests])
        assert sorted(logged["pairs"]) == sorted([[newer, older], [always, tests]])
        shown = off_receipts[injection_receipts.LESSONS]["ids"]
        expected = [key for key in shown if key not in logged["would_drop"]]
        assert receipts[injection_receipts.LESSONS]["ids"] == expected

    def test_enforce_without_a_copy_is_todays_block(self, store):
        _put(store, "Run the linter before every commit", _vec(0.0))
        _put(store, "Write tests first", _vec(1.5))
        assert _block(store, "enforce")[0] == _block(store, "off")[0]

    def test_folded_rows_do_not_count_toward_the_omission_total(self, store):
        _put(store, "Run the linter before every commit", _vec(0.0))
        _put(store, "Lint before you commit", _vec(0.1))
        for i in range(6):
            _put(store, f"Distinct rule number {i} " + "pad " * 40, _vec(0.6 + 0.5 * i))
        out, receipts = _block(store, "enforce", budget=700)
        assert "omitted" in out and "of 7 retained rules" in out
        kept = len(receipts[injection_receipts.LESSONS]["ids"])
        assert receipts[injection_receipts.LESSONS]["omitted"] == 7 - kept

    def test_a_textual_copy_folds_without_vectors(self, store):
        older = _put(store, "Run the linter before every commit")
        newer = _put(store, "run the  LINTER before every commit")
        assert _pairs(store) == [[newer, older]]


class TestNeverFolded:
    def test_a_user_taught_row_leads_and_is_never_folded(self, store):
        taught = _put(
            store, "Run the linter before every commit", _vec(0.0), source="user_explicit"
        )
        inferred = _put(store, "Lint before you commit", _vec(0.1))
        # The inferred row is newer, but the user-taught level is visited first.
        assert _pairs(store) == [[taught, inferred]]

    def test_two_user_taught_copies_both_stay(self, store):
        _put(store, "Run the linter before every commit", _vec(0.0), source="user_explicit")
        _put(store, "Lint before you commit", _vec(0.1), source="user_explicit")
        assert _pairs(store) == []
        out, _ = _block(store, "enforce")
        assert "Run the linter before every commit" in out and "Lint before you commit" in out

    @pytest.mark.parametrize(
        "blob",
        [
            None,
            struct.pack(f"{_DIM}f", 0.0, 0.0, 0.0, 0.0),
            struct.pack("3f", 1.0, 0.0, 0.0),
            struct.pack(f"{_DIM}f", float("nan"), 0.0, 0.0, 0.0),
        ],
        ids=["missing", "zero", "other-width", "non-finite"],
    )
    def test_an_unusable_vector_never_folds(self, store, blob):
        _put(store, "Run the linter before every commit", _vec(0.0))
        _put(store, "Lint before you commit", blob)
        assert _pairs(store) == []

    def test_two_zero_vectors_never_fold(self, store):
        zero = struct.pack(f"{_DIM}f", 0.0, 0.0, 0.0, 0.0)
        _put(store, "Run the linter before every commit", zero)
        _put(store, "Lint before you commit", zero)
        assert _pairs(store) == []

    def test_an_unrecorded_space_never_folds_by_vector(self, store):
        _put(store, "Run the linter before every commit", _vec(0.0))
        _put(store, "Lint before you commit", _vec(0.0))
        with store._db_lock:
            store.db.execute("DELETE FROM memory_meta WHERE key = 'embedding_space_sig'")
            store.db.commit()
        assert store.recorded_embedding_space() is None
        assert _pairs(store) == []

    def test_another_scope_never_folds(self, store, tmp_path):
        project = tmp_path / "repo"
        (project / "src" / "pkg").mkdir(parents=True)
        _put(store, "Run the linter before every commit", _vec(0.0))
        _put(store, "Run the linter before every commit", _vec(0.0), scope="src/pkg")
        out, receipts = _block(store, "enforce", project=project)
        assert receipts[STAGE]["pairs"] == []
        assert len(receipts[injection_receipts.LESSONS]["ids"]) == 2

    def test_below_the_cosine_never_folds(self, store):
        # cos(0.33) is about 0.946, just under 0.95.
        _put(store, "Run the linter before every commit", _vec(0.0))
        _put(store, "Lint before you commit", _vec(0.33))
        assert _pairs(store) == []

    def test_a_copy_that_adds_a_not_clause_stays(self, store):
        _put(store, "Run the linter before every commit", _vec(0.0))
        _put(store, "Lint before you commit", _vec(0.1), negative="skipping it on hotfixes")
        newest = _put(store, "Always lint first", _vec(0.05))
        pairs = _pairs(store)
        # The newest row (no clause) leads; the clause-carrying row cannot fold into
        # it and leads itself; the oldest row folds into the newest.
        assert len(pairs) == 1 and pairs[0][0] == newest

    def test_a_legacy_row_with_an_in_band_clause_stays(self, store):
        _put(store, "Lint before you commit", _vec(0.0), negative="on hotfixes", legacy=True)
        _put(store, "Lint before you commit", _vec(0.0))
        assert _pairs(store) == []
        out, _ = _block(store, "enforce")
        assert "on hotfixes" in out


class TestSameItem:
    """The shared identity rule, as the fold reads it."""

    def _item(self, key="k", text="t", scope=None, vec=None, space="s", taught=False):
        from kiro_crew import memory_item_identity as mii

        blob = struct.pack(f"{_DIM}f", *vec) if vec is not None else None
        return mii.Item(
            key=key,
            text=text,
            scope=scope,
            tier=mii.TIER_RULE,
            vector=mii.unit_vector(blob, _DIM),
            space=space,
            user_taught=taught,
        )

    def test_unit_vector_refuses_what_cannot_be_compared(self):
        from kiro_crew import memory_item_identity as mii

        assert mii.unit_vector(None, _DIM) is None
        assert mii.unit_vector(b"x", 0) is None
        assert mii.unit_vector(struct.pack("3f", 1.0, 0.0, 0.0), _DIM) is None
        assert mii.unit_vector(struct.pack(f"{_DIM}f", float("inf"), 0, 0, 0), _DIM) is None
        assert mii.unit_vector(struct.pack(f"{_DIM}f", 0, 0, 0, 0), _DIM) is None
        unit = mii.unit_vector(struct.pack(f"{_DIM}f", 3.0, 4.0, 0, 0), _DIM)
        assert [round(float(v), 6) for v in unit] == [0.6, 0.8, 0.0, 0.0]

    def test_unit_vector_answers_as_the_pure_python_formula_does(self):
        from kiro_crew import memory_item_identity as mii

        def formula(blob, dim):
            if not isinstance(blob, (bytes, bytearray, memoryview)) or dim <= 0:
                return None
            if len(bytes(blob)) != dim * 4:
                return None
            values = struct.unpack(f"{dim}f", bytes(blob))
            if not all(math.isfinite(v) for v in values):
                return None
            norm = math.sqrt(math.fsum(v * v for v in values))
            return None if norm == 0.0 else tuple(v / norm for v in values)

        for blob in (
            None,
            b"",
            struct.pack("3f", 1.0, 0.0, 0.0),
            struct.pack(f"{_DIM}f", float("nan"), 0, 0, 0),
            struct.pack(f"{_DIM}f", float("-inf"), 0, 0, 0),
            struct.pack(f"{_DIM}f", 0, 0, 0, 0),
            struct.pack(f"{_DIM}f", 3.0, 4.0, 0, 0),
            struct.pack(f"{_DIM}f", -1.5, 2.25, 1e-3, 7.0),
        ):
            want, got = formula(blob, _DIM), mii.unit_vector(blob, _DIM)
            assert (want is None) == (got is None)
            if want is not None:
                assert max(abs(float(a) - float(b)) for a, b in zip(want, got)) < 1e-12
        three_four = mii.unit_vector(struct.pack(f"{_DIM}f", 3.0, 4.0, 0, 0), _DIM)
        assert all(abs(float(a) - b) < 1e-12 for a, b in zip(three_four, (0.6, 0.8, 0.0, 0.0)))
        assert mii.unit_vector(struct.pack(f"{_DIM}f", 1, 0, 0, 0), 0) is None

    def test_same_item_rules(self):
        from kiro_crew import memory_item_identity as mii

        a = self._item(text="Lint first", vec=_vec(0.0))
        assert mii.same_item(a, self._item(text="lint  FIRST"))
        assert not mii.same_item(a, self._item(text="Lint first", scope="src/pkg"))
        assert mii.same_item(a, self._item(text="other", vec=_vec(0.1)))
        assert not mii.same_item(a, self._item(text="other", vec=_vec(0.4)))
        assert not mii.same_item(a, self._item(text="other", vec=_vec(0.0), space="t"))
        assert not mii.same_item(a, self._item(text="other", vec=_vec(0.0), space=None))
        assert mii.cosine(a, self._item(text="other")) is None
        assert mii.normalize_text(None) == ""

    def test_cosine_without_numpy_vectors(self):
        from kiro_crew import memory_item_identity as mii

        a = mii.Item(key="a", text="a", scope=None, tier="rule", vector=(1.0, 0.0), space="s")
        b = mii.Item(key="b", text="b", scope=None, tier="rule", vector=(0.6, 0.8), space="s")
        assert mii.cosine(a, b) == pytest.approx(0.6)

    def test_leader_fold_never_chains_or_folds_a_taught_row(self):
        from kiro_crew import memory_item_identity as mii

        a = self._item(key="a", text="A", vec=_vec(0.0))
        b = self._item(key="b", text="B", vec=_vec(0.3))
        c = self._item(key="c", text="C", vec=_vec(0.6))
        taught = self._item(key="t", text="T", vec=_vec(0.0), taught=True)
        groups = mii.leader_fold([a, b, c, taught])
        assert [(g[0].key, [i.key for i in g[1]]) for g in groups] == [
            ("a", ["b"]),
            ("c", []),
            ("t", []),
        ]


def _fold_sample(dim: int) -> list[tuple[dict, str]]:
    """Rule rows that exercise every branch of the fold at once.

    Forty prototypes with noisy copies near and just under the bar, some exactly at
    the bar up to float32 rounding, repeated texts in two spellings, two scopes,
    NOT-clauses, legacy string rows, user-taught rows, rows without a vector, and
    rows the fold skips.
    """
    import random

    rng = random.Random(29)

    def unit(vec: list[float]) -> list[float]:
        norm = math.sqrt(sum(x * x for x in vec))
        return [x / norm for x in vec]

    protos = [unit([rng.gauss(0, 1) for _ in range(dim)]) for _ in range(40)]
    rows: list[tuple[dict, str]] = [
        ({"key": "", "value_json": json.dumps({"rule": "Lint first"})}, "Lint first"),
        ({"key": "lesson.bad", "value_json": "{"}, "Lint first"),
    ]
    for i in range(300):
        proto = protos[rng.randrange(len(protos))]
        if i % 11 == 0:
            side = [rng.gauss(0, 1) for _ in range(dim)]
            dot = sum(a * b for a, b in zip(side, proto, strict=True))
            side = unit([a - dot * b for a, b in zip(side, proto, strict=True)])
            cos = 0.95 + rng.choice([-1e-9, 0.0, 1e-9])
            sin = math.sqrt(1 - cos * cos)
            vec = [cos * a + sin * b for a, b in zip(proto, side, strict=True)]
        else:
            vec = [x + rng.gauss(0, 0.06) for x in proto]
        rule = rng.choice(["Lint first", "lint  FIRST", "Test first", f"rule {i}", f"rule {i}"])
        fields = {"rule": rule}
        if i % 3 == 0:
            fields["repo_scope"] = "/work/a"
        if i % 5 == 0:
            fields["negative"] = rng.choice(["on a release branch", "in CI"])
        row = {
            "key": f"lesson.{i:04d}",
            # Every 29th row is in the legacy string form, its clause in-band.
            "value_json": json.dumps(f"{rule} — NOT: in CI" if i % 29 == 0 else fields),
            "embedding": None if i % 23 == 0 else struct.pack(f"{dim}f", *vec),
            "source": "user_explicit" if i % 17 == 0 else "consolidation",
        }
        rows.append((row, rule))
    return rows


def _one_leader_of_call_per_row(entries, newest_first, *, space, dim) -> list[tuple[str, str]]:
    """The fold as one :func:`leader_of` call per row over every leader kept so far."""
    from kiro_crew import memory_item_identity as mii
    from kiro_crew.memory_rule_authority import authority

    position = {id(row): index for index, (row, _) in enumerate(newest_first)}
    visit = sorted(entries, key=lambda e: (authority(e[0]), position.get(id(e[0]), len(position))))
    leaders: list = []
    values: dict = {}
    pairs = []
    for row, _ in visit:
        try:
            value = json.loads(row["value_json"])
        except (KeyError, TypeError, ValueError):
            continue
        item = memory_lesson_fold._item(row, value, space, dim)
        if item is None or not item.key:
            continue
        clause = memory_lesson_fold._clause(value, item.key)
        leader = mii.leader_of(
            item,
            (
                lead
                for lead in leaders
                if clause in ("", memory_lesson_fold._clause(values[lead.key], lead.key))
            ),
        )
        if leader is None:
            leaders.append(item)
            values[item.key] = value
            continue
        pairs.append((leader.key, item.key))
    return pairs


class TestLeaders:
    def test_the_stacked_leaders_answer_what_leader_of_answers(self):
        """The matrix shortcut picks the same leader as one same_item call per pair."""
        import random

        from kiro_crew import memory_item_identity as mii

        rng = random.Random(7)
        dim = 8
        rows = []
        for i in range(300):
            base = [rng.choice([1.0, 0.0, -1.0]) for _ in range(dim)]
            noisy = [x + rng.uniform(-0.15, 0.15) for x in base]
            rule = rng.choice(["Lint first", "lint  FIRST", "Test first", f"rule {i}"])
            rows.append(
                (
                    {
                        "key": f"lesson.{i:04d}",
                        "value_json": json.dumps({"rule": rule}),
                        "embedding": struct.pack(f"{dim}f", *noisy),
                        "source": "user_explicit" if i % 17 == 0 else "consolidation",
                    },
                    rule,
                )
            )
        got = memory_lesson_fold.fold_pairs(rows, rows, space="s", dim=dim)
        # Reference: the same visit order, one leader_of call per row.
        visit = sorted(rows, key=lambda e: e[0]["source"] != "user_explicit")
        leaders, want = [], []
        for row, rule in visit:
            item = mii.Item(
                key=row["key"],
                text=rule,
                scope=None,
                tier=mii.TIER_RULE,
                vector=mii.unit_vector(row["embedding"], dim),
                space="s",
                user_taught=row["source"] == "user_explicit",
            )
            leader = mii.leader_of(item, leaders)
            if leader is None:
                leaders.append(item)
            else:
                want.append((leader.key, item.key))
        assert want, "the sample should hold near copies"
        assert got == want

    @pytest.mark.parametrize("space", ["s", None])
    @pytest.mark.parametrize("block", [1, 2, 3, 7, memory_lesson_fold._BLOCK, 10_000])
    def test_the_block_fold_folds_what_one_leader_of_call_per_row_folds(
        self, monkeypatch, block, space
    ):
        """The same pairs, in the same order, at every block size.

        Small blocks put a rule's leaders on both sides of a block edge, and its
        leaders kept inside its own block include NOT-clause and user-taught rows.
        """
        from kiro_crew.memory_item_identity import normalize_text

        monkeypatch.setattr(memory_lesson_fold, "_BLOCK", block)
        dim = 8
        rows = _fold_sample(dim)
        newest_first = rows[::-1]
        want = _one_leader_of_call_per_row(rows, newest_first, space=space, dim=dim)
        got = memory_lesson_fold.fold_pairs(rows, newest_first, space=space, dim=dim)
        assert got == want
        text = {row["key"]: rule for row, rule in rows}
        by_text = [normalize_text(text[a]) == normalize_text(text[b]) for a, b in want]
        assert any(by_text), "the sample should fold textual copies"
        if space is None:
            assert all(by_text)
        else:
            assert not all(by_text), "the sample should fold copies by vector alone"

    @pytest.mark.parametrize("rules", [3, 60, 300])
    def test_the_number_of_products_depends_on_the_blocks_not_on_the_rules(
        self, monkeypatch, rules
    ):
        """Every rule of a block is decided from the block's one product."""
        import random

        rng = random.Random(11)
        dim = 16
        rows = [
            (
                {
                    "key": f"lesson.{i:04d}",
                    "value_json": json.dumps({"rule": f"rule {i}"}),
                    "embedding": struct.pack(f"{dim}f", *(rng.gauss(0, 1) for _ in range(dim))),
                    "source": "consolidation",
                },
                f"rule {i}",
            )
            for i in range(rules)
        ]
        calls: list[tuple[int, int]] = []
        real = memory_lesson_fold._pair_products

        def counted(block, leaders):
            calls.append((len(block), len(leaders)))
            return real(block, leaders)

        monkeypatch.setattr(memory_lesson_fold, "_pair_products", counted)
        assert memory_lesson_fold.fold_pairs(rows, rows, space="s", dim=dim) == []
        blocks = -(-rules // memory_lesson_fold._BLOCK)
        assert len(calls) == blocks
        # Nothing folded, so every earlier rule is a leader the block is compared with.
        assert sum(block for block, _ in calls) == rules

    @pytest.mark.parametrize("dim", [1, 3, 8, 1024])
    def test_a_pair_product_is_the_dot_same_item_takes(self, dim):
        """Up to rounding, far less than the margin under the bar: no pair is missed."""
        np = pytest.importorskip("numpy")
        rng = np.random.default_rng(5)
        left, right = rng.standard_normal((7, dim)), rng.standard_normal((5, dim))
        rounding = 2 * dim * 2.0**-53
        # Eighths: every order of adding their products gives the same sum.
        exact = (np.round(left * 8) / 8, np.round(right * 8) / 8, 0.0)
        for rows, others, bound in (exact, (left, right, rounding)):
            got = memory_lesson_fold._pair_products(rows, others)
            assert got.shape == (7, 5)
            for i in range(7):
                for j in range(5):
                    lengths = np.linalg.norm(rows[i]) * np.linalg.norm(others[j])
                    assert abs(got[i, j] - np.dot(rows[i], others[j])) <= bound * lengths

    def test_no_chaining(self, store):
        # Written oldest first: C, B, A. Visited newest first: A leads, B is near A
        # and folds, C is near B but not A, and B is no leader, so C stays.
        c = _put(store, "Rule C", _vec(0.6))
        b = _put(store, "Rule B", _vec(0.3))
        a = _put(store, "Rule A", _vec(0.0))
        assert _pairs(store) == [[a, b]]
        out, _ = _block(store, "enforce")
        assert "Rule A" in out and "Rule C" in out and "Rule B" not in out
        assert c

    def test_a_copy_folds_past_a_leader_without_its_clause(self, store):
        # Oldest first: two copies with one clause, then a newer copy without it,
        # which leads. The older clause copy folds into the other, so the clause
        # renders once and is not lost.
        older = _put(store, "Install packages with pnpm", _vec(0.0), negative="npm install")
        middle = _put(store, "Use pnpm to install packages", _vec(0.05), negative="npm install")
        _put(store, "Always install dependencies with pnpm", _vec(0.1))
        out, receipts = _block(store, "enforce")
        assert receipts[STAGE]["pairs"] == [[middle, older]]
        assert NOTICE_1 in out
        assert out.count("— NOT: npm install") == 1

    def test_a_copy_folds_into_the_later_leader_with_its_clause(self, store):
        # The newest copy leads with another clause; the oldest folds into the copy
        # that states its own clause.
        copy = _put(store, "Run every test before a push", _vec(0.0), negative="skip slow tests")
        same = _put(store, "Run all tests before pushing", _vec(0.05), negative="skip slow tests")
        _put(store, "Before pushing, run the tests", _vec(0.1), negative="push with failures")
        assert _pairs(store) == [[same, copy]]


class TestTheFlag:
    @pytest.mark.parametrize("raw", [None, "", "ENFORCE", "on", 1, True, ["enforce"]])
    def test_an_unknown_value_reads_as_the_default_enforce(self, raw):
        assert lesson_fold_mode_from(raw) == "enforce"
        assert _build_memory_config({"lesson_fold": raw}).lesson_fold == "enforce"

    @pytest.mark.parametrize("mode", ["off", "enforce"])
    def test_a_known_value_is_kept(self, mode):
        assert _build_memory_config({"lesson_fold": mode}).lesson_fold == mode

    def test_a_stored_shadow_reads_as_the_default_enforce(self, store):
        assert lesson_fold_mode_from("shadow") == "enforce"
        assert _build_memory_config({"lesson_fold": "shadow"}).lesson_fold == "enforce"
        _put(store, "Run the linter before every commit", _vec(0.0))
        _put(store, "Lint before you commit", _vec(0.1))
        assert _block(store, "shadow") == _block(store, "enforce")

    def test_the_default_is_enforce(self):
        assert MemoryConfig().lesson_fold == "enforce"
        assert _build_memory_config({}).lesson_fold == "enforce"

    def test_an_unknown_value_renders_the_default_enforce_block(self, store):
        _put(store, "Run the linter before every commit", _vec(0.0))
        _put(store, "Lint before you commit", _vec(0.1))
        assert _block(store, "sideways") == _block(store, "enforce")

    def test_explicit_recall_never_folds(self, store):
        _put(store, "Run the linter before every commit", _vec(0.0))
        _put(store, "Lint before you commit", _vec(0.1))
        with injection_receipts.collect() as receipts:
            out = store.get_lessons_context("", lesson_fold="enforce")
        assert "Run the linter before every commit" in out and STAGE not in receipts

    def test_a_recall_child_gets_the_mode(self):
        args = lessons_args(None, "q", 0, None, None, True, 0, 0, 0, "off", "enforce")
        assert args["lesson_fold"] == "enforce"


class TestTheRecord:
    def test_a_recall_child_record_replays_valid_pairs_only(self):
        with injection_receipts.collect() as sink:
            injection_receipts.replay(
                {
                    STAGE: {
                        "mode": "enforce",
                        "policy": 1,
                        "would_add": [],
                        "would_drop": ["lesson.b"],
                        "pairs": [["lesson.a", "lesson.b"], ["lesson.a"], [1, 2], "x"],
                    }
                }
            )
        assert sink[STAGE]["pairs"] == [["lesson.a", "lesson.b"]]

    def test_the_line_carries_the_pairs(self):
        receipts = {
            injection_receipts.LESSONS: {"ids": ["lesson.a"], "omitted": 0},
            STAGE: {
                "mode": "enforce",
                "policy": 1,
                "would_add": [],
                "would_drop": ["lesson.b"],
                "pairs": [["lesson.a", "lesson.b"]],
            },
        }
        line = injection_receipts.build_line(
            receipts,
            session_key="dashboard_chat-1-2",
            turn_index=1,
            user_msg_id="m-1",
            model="m",
            agent="kirocrew",
            phase="session_start",
            store="",
        )
        assert line[STAGE]["pairs"] == [["lesson.a", "lesson.b"]]


class TestBothRenderersPassTheMode:
    def _render(self, monkeypatch, mode: str, *, member: bool) -> dict:
        from unittest.mock import MagicMock

        from kiro_crew.context_assembly import store_admission

        monkeypatch.setattr(memory_lesson_fold, "configured_mode", lambda: mode)
        store = MagicMock()
        store.get_lessons_context.return_value = ""
        memory = None
        if not member:
            memory = MagicMock()
            memory.vector_store = store
            store.has_any_lesson.return_value = True
        renderer = store_admission._lessons_renderer(
            MagicMock(),
            memory=memory,
            member_vectors=store if member else None,
            activity_ranked=False,
            workspace=None,
            memory_store=None,
            project=None,
            caps=MagicMock(),
            query_text="q",
        )
        renderer(1_000)
        return store.get_lessons_context.call_args.kwargs

    @pytest.mark.parametrize("member", [True, False])
    @pytest.mark.parametrize("mode", ["enforce"])
    def test_a_stage_mode_reaches_the_store(self, monkeypatch, mode, member):
        assert self._render(monkeypatch, mode, member=member)["lesson_fold"] == mode

    @pytest.mark.parametrize("member", [True, False])
    def test_off_passes_nothing_so_the_call_is_todays(self, monkeypatch, member):
        assert "lesson_fold" not in self._render(monkeypatch, "off", member=member)
