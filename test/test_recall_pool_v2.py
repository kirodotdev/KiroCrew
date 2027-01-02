"""A V2 store's ``memory_recall`` answered by recall-pool children (``recall_pool_v2``).

The end-to-end tests spawn the real child against a real member store and compare its
answer with the gateway's own. The stub-child tests drive the pool's sizing and its
failure paths with a tiny script in place of the child.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import random
import subprocess
import sys
import textwrap
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from member_memory_helpers import forget_declared_stores, write_member_home

import kiro_crew.recall_pool_v2 as rp2
from kiro_crew import memory_usage
from kiro_crew.consolidation_write_child import ChildUnavailable
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor
from kiro_crew.memory_index import changelog
from kiro_crew.memory_recall_filters import parse_filters
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until
from kiro_crew.vector_memory import open_member_database
from kiro_crew.vector_memory_runtime import episodic_search as episodic_mod
from kiro_crew.vector_memory_runtime import lessons as lessons_mod
from kiro_crew.vector_memory_runtime import semantic as semantic_mod

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipes and signals"),
    # Every test here starts real child interpreters: one worker runs them in turn,
    # so their cold starts never stack up on a shard.
    pytest.mark.xdist_group("recall_pool_v2_children"),
]

_DIM = 8
_ROOMY = lambda: 1e9  # noqa: E731


def _vector(text: str) -> list[float]:
    rng = random.Random(int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big"))
    return [rng.uniform(-1.0, 1.0) for _ in range(_DIM)]


FACTS = {
    "project.deploy.target": "kubernetes cluster rollout for the payments service",
    "project.build.tool": "gradle build with a remote cache",
}
EPISODES = [
    "we discussed rolling back the kubernetes rollout after the payments outage",
    "the payments rollout on kubernetes was paused for the holiday freeze",
]
LESSON = "always run the integration suite before a kubernetes rollout"
QUERY = "kubernetes rollout payments"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    write_member_home(tmp_path, "alice", "bob")
    forget_declared_stores(monkeypatch)
    return tmp_path


def _tier(home: Path, member: str):
    name = f"member-{member}"
    tier = open_member_database(
        home / "memory_stores" / name / "memory.db",
        member_id=member,
        store_id=name,
        embedding_dim=_DIM,
    )
    tier.embed_fn = _vector
    return tier


@pytest.fixture
def alice(home: Path):
    tier = _tier(home, "alice")
    for key, value in FACTS.items():
        tier.set_semantic(key, value, 0.9, "user_explicit")
    for text in EPISODES:
        tier.write_episodic(text, _vector(text), "conv-1")
    tier.write_lesson(LESSON, "knowledge", source="user_explicit")
    try:
        yield tier
    finally:
        tier.close()


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(rp2, "ENABLED", True)
    # A real child starts whatever the host has free, as the stub pools do.
    monkeypatch.setattr(rp2.recall_pool, "_free_memory_mb", _ROOMY)
    yield
    rp2.shutdown()


@pytest.fixture(autouse=True)
def _small_pools(_floor_monkeypatch: pytest.MonkeyPatch):
    """One child per wanted store and room for eight, for every test."""
    _floor_monkeypatch.setattr(rp2, "START_CHILDREN", 1)
    _floor_monkeypatch.setattr(rp2, "MAX_CHILDREN", 8)


def _warm_pool(tier, name: str) -> rp2.StorePool:
    pool = rp2.pool_for(tier, name)
    assert pool is not None
    pool.grow(1)
    # Half the suite's per-test timeout, so a child that cannot start fails here
    # with its counts rather than at the watchdog.
    assert _until(
        lambda: pool.counts()["idle"] or (not pool.counts()["starting"] and pool._failures),
        timeout=60.0,  # flake-ok: bounds a real child start, half the per-test timeout
    ), f"no child became warm: {pool.counts()}"
    assert pool.counts()["idle"], f"the child did not start: {pool.counts()}"
    return pool


def _child(tier, *args, **kwargs) -> dict:
    """A child's answer, taken by the gateway as ``answer`` takes it."""
    got = rp2.in_child(tier, *args, **kwargs)
    assert got is not None, "no child answered"
    return rp2.accept(tier, got)


def _in_gateway(tier, **kwargs) -> dict:
    return tier.recall(QUERY, cap=3000, conversation_id="conv-1", **kwargs)


def _forbid_gateway(tier, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a, **_k):
        raise AssertionError("recall ran in the gateway")

    monkeypatch.setattr(tier, "recall", boom)


class TestEndToEnd:
    def test_a_child_answers_exactly_what_the_gateway_would(
        self, alice, on, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        filters, _ = parse_filters({"kind": "episode"})
        expected = [_in_gateway(alice), _in_gateway(alice, filters=filters)]
        _warm_pool(alice, "member-alice")
        _forbid_gateway(alice, monkeypatch)
        got = [
            _child(
                alice,
                "member-alice",
                QUERY,
                cap=3000,
                project_dir=None,
                keep=None,
                conversation_id="conv-1",
                filters=f,
            )
            for f in (None, filters)
        ]
        assert got == expected
        assert got[0]["retrieval"]["episodes"], "the fixture must recall episodes"

    def test_the_keep_hook_runs_in_the_gateway_and_narrows_the_child_answer(
        self, alice, on, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        offered: list[list[str]] = []

        def keep(rows):
            offered.append([row["id"] for row in rows])
            return rows[1:]

        expected = _in_gateway(alice, keep=keep)
        _warm_pool(alice, "member-alice")
        _forbid_gateway(alice, monkeypatch)
        got = _child(
            alice,
            "member-alice",
            QUERY,
            cap=3000,
            project_dir=None,
            keep=keep,
            conversation_id="conv-1",
        )
        assert got == expected
        assert len(offered) == 2 and offered[0] == offered[1] and len(offered[0]) == 2

    def test_the_uses_a_child_noted_reach_the_gateway_collection(
        self, alice, on, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with memory_usage.collect() as expected:
            answer = _in_gateway(alice)
        _warm_pool(alice, "member-alice")
        _forbid_gateway(alice, monkeypatch)
        with memory_usage.collect() as got:
            _child(
                alice,
                "member-alice",
                QUERY,
                cap=3000,
                project_dir=None,
                keep=None,
                conversation_id="conv-1",
            )
        assert answer["retrieval"]["facts"]
        assert list(got) == [id(alice)]
        assert got[id(alice)][1] == expected[id(alice)][1]

    def test_the_lessons_a_child_recalled_reach_the_gateway_receipts(
        self, alice, on, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew import injection_receipts

        with injection_receipts.collect() as expected:
            _in_gateway(alice)
        _warm_pool(alice, "member-alice")
        _forbid_gateway(alice, monkeypatch)
        with injection_receipts.collect() as got:
            _child(
                alice,
                "member-alice",
                QUERY,
                cap=3000,
                project_dir=None,
                keep=None,
                conversation_id="conv-1",
            )
        lessons = injection_receipts.RECALLED_LESSONS
        assert expected.get(lessons), "the fixture must recall a lesson"
        assert got.get(lessons) == expected.get(lessons)

    def test_a_write_before_the_call_is_in_the_child_answer(
        self, alice, on, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _warm_pool(alice, "member-alice")
        alice.set_semantic("project.deploy.region", "kubernetes rollout in eu-west", 0.9, "user")
        expected = _in_gateway(alice)
        _forbid_gateway(alice, monkeypatch)
        got = _child(
            alice,
            "member-alice",
            QUERY,
            cap=3000,
            project_dir=None,
            keep=None,
            conversation_id="conv-1",
        )
        assert got == expected
        assert "key:project.deploy.region" in {f["id"] for f in got["retrieval"]["facts"]}


@pytest.fixture(scope="module")
def _context_wire_child(tmp_path_factory):
    """One real recall child, and the home of the one store it serves, for the module.

    The first test that asks starts it inside its own pinned home; the module's end
    stops it. The wire checks then pay one cold start instead of one each.
    """
    shared: dict = {"home": tmp_path_factory.mktemp("context-wire-home")}
    yield shared
    child = shared.get("child")
    if child is not None:
        child.close()


@pytest.fixture
def wired_alice(_context_wire_child, on, monkeypatch: pytest.MonkeyPatch):
    """alice's store and a pool holding the module's warm child; no pool is started.

    The pool is not registered, so the per-test shutdown leaves the child running.
    """
    shared = _context_wire_child
    home = shared["home"]
    first = "child" not in shared
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    if first:
        write_member_home(home, "alice", "bob")
    forget_declared_stores(monkeypatch)
    tier = _tier(home, "alice")
    pool = rp2.StorePool(tier, "member-alice", free_memory_mb=_ROOMY)
    try:
        if first:
            for key, value in FACTS.items():
                tier.set_semantic(key, value, 0.9, "user_explicit")
            for text in EPISODES:
                tier.write_episodic(text, _vector(text), "conv-1")
            tier.write_lesson(LESSON, "knowledge", source="user_explicit")
            conn = rp2.recall_pool.spawn_child(rp2.CHILD_MAX_RSS_MB, free_memory_mb=_ROOMY)
            shared["child"] = rp2._Child(conn)
            # The helpers' bound, under the shard's per-test timeout: a child that
            # never answers its warm-up fails here with its frame, not at the watchdog.
            frame = rp2.recall_pool.exchange(
                conn, pool._warm_job(), 0, timeout=FALLBACK_TIMEOUT_SECS, serve={}
            )
            assert frame.get("ok"), f"the shared child did not warm up: {frame}"
        assert shared["child"].alive, "the shared child has exited"
        pool._idle.append(shared["child"])
        monkeypatch.setattr(rp2, "pool_for", lambda *_a, **_k: pool)
        yield tier, pool
    finally:
        with pool._cond:
            pool._idle.clear()
            pool._busy.clear()
        tier.close()


class TestContextReads:
    @staticmethod
    def _lessons_kwargs(**over):
        kw = dict(
            query_text=QUERY,
            cap=7000,
            background=True,
            hard_cap=40000,
            directive_budget=30000,
            experience_budget=1500,
        )
        kw.update(over)
        return kw

    @staticmethod
    def _forbid_in_process(monkeypatch: pytest.MonkeyPatch) -> None:
        """Make the gateway's context readers fail: only a child may answer."""

        def boom(*_a, **_k):
            raise AssertionError("context read ran in this process")

        monkeypatch.setattr(semantic_mod, "get_semantic_context", boom)
        monkeypatch.setattr(episodic_mod, "get_episodic_context", boom)
        monkeypatch.setattr(lessons_mod, "get_lessons_context", boom)

    @staticmethod
    def _pool_calls(monkeypatch: pytest.MonkeyPatch) -> list:
        """Record every ``pool_for`` call; none returns a pool, so reads stay here."""
        calls: list = []
        monkeypatch.setattr(rp2, "pool_for", lambda *a, **_k: calls.append(a))
        return calls

    def test_all_three_reads_match_the_gateway(
        self, wired_alice, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        alice, pool = wired_alice
        expected_semantic = alice.get_semantic_context(QUERY, 1500)
        expected_episodic = alice.get_episodic_context(_vector(EPISODES[0]), EPISODES[0], 3000)
        recall_query = alice.startup_lesson_query(QUERY)
        expected_lessons = alice.get_lessons_context(
            **self._lessons_kwargs(recall_query=recall_query)
        )
        assert expected_semantic and expected_episodic and expected_lessons

        monkeypatch.setattr(rp2.recall_pool, "settings", lambda: (2, 3072))
        self._forbid_in_process(monkeypatch)

        assert alice.get_semantic_context(QUERY, 1500) == expected_semantic
        assert (
            alice.get_episodic_context(_vector(EPISODES[0]), EPISODES[0], 3000) == expected_episodic
        )
        assert (
            alice.get_lessons_context(**self._lessons_kwargs(recall_query=recall_query))
            == expected_lessons
        )
        assert pool.counts() == {"idle": 1, "busy": 0, "starting": 0, "waiting": 0}

    def test_an_untracked_read_notes_no_uses_in_the_gateway(
        self, wired_alice, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        alice, pool = wired_alice
        monkeypatch.setattr(rp2.recall_pool, "settings", lambda: (2, 3072))
        self._forbid_in_process(monkeypatch)
        with memory_usage.untracked():
            with memory_usage.collect() as uses:
                assert alice.get_semantic_context(QUERY, 1500)
        assert uses == {}
        assert pool.counts()["idle"] == 1

    def test_a_child_error_falls_back_to_the_gateway(
        self, alice, on, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        expected = alice.get_semantic_context(QUERY, 1500)
        monkeypatch.setattr(rp2.recall_pool, "settings", lambda: (2, 3072))
        ran: list[str] = []

        def lost(_child, job, _serve):
            ran.append(job["read"])
            raise ChildUnavailable("test child lost")

        pool = SimpleNamespace(
            db_path=str(alice._db_path),
            store_name="member-alice",
            embedding_dim=_DIM,
            acquire_ready=lambda _wait, **_k: object(),
            run=lost,
        )
        monkeypatch.setattr(rp2, "pool_for", lambda *_a, **_k: pool)
        assert alice.get_semantic_context(QUERY, 1500) == expected
        assert ran == ["semantic"]

    @pytest.mark.parametrize("stale", [False, True])
    def test_an_answer_read_across_a_space_change_is_read_again_here(
        self, alice, on, monkeypatch: pytest.MonkeyPatch, stale: bool
    ) -> None:
        expected = alice.get_lessons_context(**self._lessons_kwargs())
        monkeypatch.setattr(rp2.recall_pool, "settings", lambda: (2, 3072))
        pool = SimpleNamespace(
            db_path=str(alice._db_path),
            store_name="member-alice",
            embedding_dim=_DIM,
            acquire_ready=lambda _wait, **_k: object(),
            run=lambda *_a: {"ok": True, "text": "from the child"},
        )
        monkeypatch.setattr(rp2, "pool_for", lambda *_a, **_k: pool)
        monkeypatch.setattr(rp2, "_space_stale", lambda _tier: stale)
        got = alice.get_lessons_context(**self._lessons_kwargs())
        assert got == (expected if stale else "from the child")

    def test_an_answer_read_before_a_finished_model_swap_is_read_again_here(
        self, alice, on, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A swap that completed while the child read leaves the store current, so
        only the job's generation shows the answer was ranked in the old space."""
        expected = alice.get_lessons_context(**self._lessons_kwargs())
        monkeypatch.setattr(rp2.recall_pool, "settings", lambda: (2, 3072))
        replayed: list = []
        monkeypatch.setattr(rp2.recall_pool, "_replay_records", replayed.append)

        def swapped(_child, job, _serve):
            alice._space_generation = job["space_generation"] + 1
            return {"ok": True, "text": "from the child", "uses": {"lesson-1": 1}}

        pool = SimpleNamespace(
            db_path=str(alice._db_path),
            store_name="member-alice",
            embedding_dim=_DIM,
            acquire_ready=lambda _wait, **_k: object(),
            run=swapped,
        )
        monkeypatch.setattr(rp2, "pool_for", lambda *_a, **_k: pool)
        monkeypatch.setattr(rp2, "_space_stale", lambda _tier: False)
        assert alice.get_lessons_context(**self._lessons_kwargs()) == expected
        assert replayed == [], "the old ranking's records were replayed"

    def test_pool_size_zero_reads_in_the_gateway(
        self, alice, on, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        expected = alice.get_semantic_context(QUERY, 1500)
        monkeypatch.setattr(rp2.recall_pool, "settings", lambda: (0, 0))
        calls = self._pool_calls(monkeypatch)
        assert alice.get_semantic_context(QUERY, 1500) == expected
        assert calls == [], "a V2 pool was looked up with the setting off"

    def test_explicit_recall_does_not_offload_its_lesson_block(
        self, alice, on, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(rp2.recall_pool, "settings", lambda: (2, 3072))
        calls = self._pool_calls(monkeypatch)
        result = alice.recall(QUERY, cap=3000, conversation_id="conv-1")
        assert result["lessons_context"]
        assert calls == [], "explicit recall took the context-pool path"

    def test_context_limit_does_not_change_the_shared_pool_ceiling(
        self, alice, on, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pool = rp2.StorePool(alice, "member-alice", free_memory_mb=_ROOMY)
        pool.ceiling = 8
        monkeypatch.setattr(rp2, "pool_for", lambda *_a, **_k: pool)
        monkeypatch.setattr(rp2.recall_pool, "settings", lambda: (1, 3072))
        seen: dict = {}

        def spy(_wait, **kwargs):
            seen.update(kwargs)
            return None

        monkeypatch.setattr(pool, "acquire_ready", spy)
        assert alice.get_semantic_context(QUERY, 1500)
        assert seen["ceiling"] == 1
        assert "max_rss_mb" not in seen
        assert pool.ceiling == 8

    def test_context_spawn_uses_the_child_limit_not_the_worker_setting(
        self, alice, on, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A 3072 MB worker setting does not make a 2500 MB host too small.

        Context spawns use CHILD_MAX_RSS_MB (2048), like every other V2 child, so
        the configured per-worker limit never fails a spawn into the shared
        pool's backoff. An in-process double stands in for the child: only the
        limit the spawn seam is asked for, and whether the pool backs off, are checked.
        """
        monkeypatch.setattr(rp2.recall_pool, "settings", lambda: (1, 3072))
        doubles = _ChildDoubles(monkeypatch, {"ok": True, "text": "from the child"})
        doubles.gate.set()
        assert alice.get_semantic_context(QUERY, 1500) == "from the child"
        assert doubles.limits == [rp2.CHILD_MAX_RSS_MB]
        assert rp2.CHILD_MAX_RSS_MB < 2500
        pool = rp2.pool_for(alice, "member-alice")
        assert pool is not None
        assert pool._failures == 0


class TestStoreBinding:
    def _state(self, opened: list):
        def store_for(db_path, dim, *, follower=False):
            opened.append((db_path, follower))
            return SimpleNamespace()

        return SimpleNamespace(store_for=store_for)

    def test_a_child_refuses_a_job_for_another_store(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(rp2, "_bound", {})
        opened: list = []
        state = self._state(opened)
        alice_db = str(home / "memory_stores" / "member-alice" / "memory.db")
        bob_db = str(home / "memory_stores" / "member-bob" / "memory.db")
        rp2._bound_store(state, {"db_path": alice_db, "store": "member-alice"})
        with pytest.raises(PermissionError):
            rp2._bound_store(state, {"db_path": bob_db, "store": "member-bob"})
        assert opened == [(alice_db, True)]

    def test_a_job_whose_file_is_not_the_named_store_is_refused(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(rp2, "_bound", {})
        opened: list = []
        alice_db = str(home / "memory_stores" / "member-alice" / "memory.db")
        with pytest.raises(PermissionError):
            rp2._bound_store(self._state(opened), {"db_path": alice_db, "store": "member-bob"})
        assert opened == []

    def test_a_tier_whose_name_disagrees_with_its_file_gets_no_pool(self, alice, on) -> None:
        assert rp2.pool_for(alice, "member-bob") is None
        assert rp2.pool_for(alice, "") is None

    def test_two_stores_never_share_a_pool(self, alice, home: Path, on) -> None:
        bob = _tier(home, "bob")
        try:
            a, b = rp2.pool_for(alice, "member-alice"), rp2.pool_for(bob, "member-bob")
            assert a is not None and b is not None and a is not b
            assert (a.db_path, a.store_name) != (b.db_path, b.store_name)
        finally:
            bob.close()


class TestKeepAnswer:
    def test_positions_name_the_rows_kept(self) -> None:
        serve = rp2._serve_keep(lambda rows: [rows[2], rows[0]])
        assert serve({"rows": [{"id": "a"}, {"id": "b"}, {"id": "c"}]}) == {"kept": [2, 0]}

    @pytest.mark.parametrize(
        "answer",
        [lambda rows: None, lambda rows: "no", lambda rows: [{"id": "a"}]],
        ids=["none", "not-a-list", "a-row-not-offered"],
    )
    def test_an_unusable_answer_keeps_every_row(self, answer) -> None:
        assert rp2._serve_keep(answer)({"rows": [{"id": "a"}]}) == {"kept": None}

    def test_the_child_side_maps_positions_back_to_its_own_rows(self) -> None:
        replies = iter([{"kept": [1]}, {"kept": None}, {"kept": [5]}])
        rpc = SimpleNamespace(send=lambda msg: None, next=lambda: next(replies))
        keep = rp2._remote_keep(rpc)
        rows = [{"id": "a"}, {"id": "b"}]
        assert keep(rows)[0] is rows[1]
        assert keep(rows) is None
        with pytest.raises(ValueError):
            keep(rows)


class TestFilters:
    @pytest.mark.parametrize(
        "raw",
        [
            {"kind": "fact"},
            {"since": "2026-11-20", "until": "2026-12-01"},
            {"as_of": "2026-11-25T10:00:00+02:00"},
        ],
    )
    def test_filters_cross_the_pipe_unchanged(self, raw) -> None:
        filters, _ = parse_filters(raw)
        wire = json.loads(json.dumps(rp2.encode_filters(filters)))
        assert rp2.decode_filters(wire) == filters


_STUB = """
import json, sys, time
out = sys.stdout
def send(msg):
    out.write(json.dumps(msg) + "\\n"); out.flush()
send({"op": "ready"})
for line in sys.stdin:
    job = json.loads(line)
    if job.get("op") != "job":
        continue
    {body}
"""


def _stub(tmp_path: Path, body: str, name: str = "stub_child.py") -> list[str]:
    script = tmp_path / name
    inner = textwrap.indent(textwrap.dedent(body).strip(), "    ")
    script.write_text(textwrap.dedent(_STUB).replace("    {body}", inner))
    return [sys.executable, str(script)]


_ANSWER = 'send({"op": "result", "id": job["id"], "ok": True, "result": {"from": "child"}})'


def _gateway_tier():
    calls: list[str] = []
    tier = SimpleNamespace(
        recall=lambda query, **kw: calls.append(query) or {"from": "gateway"},
        embed_fn=None,
        space_generation=0,
        _db_lock=threading.RLock(),
        _try_embed=lambda *a, **k: None,
    )
    return tier, calls


class _Tier:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._embedding_dim = _DIM


def _stub_pool(tmp_path, monkeypatch, body: str, *, ceiling=4, name="member-stub") -> rp2.StorePool:
    tmp_path.mkdir(exist_ok=True)
    tier = _Tier(tmp_path / "memory.db")
    pool = rp2.StorePool(
        tier,
        name,
        ceiling=ceiling,
        argv=_stub(tmp_path, body),
        free_memory_mb=_ROOMY,
    )
    pool._tier_keep = tier  # hold the tier: a released one stops the pool
    monkeypatch.setattr(rp2, "pool_for", lambda tier, name: pool)
    return pool


def _until(predicate, timeout: float = 30.0) -> bool:
    done = threading.Event()
    deadline = threading.Event()
    timer = threading.Timer(timeout, deadline.set)
    timer.start()
    try:
        while not deadline.is_set():
            if predicate():
                return True
            done.wait(0.02)  # flake-ok: poll interval of a bounded wait on another process
        return predicate()
    finally:
        timer.cancel()


def _call(tier) -> dict:
    """What ``answer`` returns: the child's answer, else the gateway's own recall."""
    got = rp2.in_child(
        tier, "member-stub", "q", cap=3000, project_dir=None, keep=None, conversation_id=""
    )
    return rp2.accept(tier, got) if got is not None else tier.recall("q")


class TestColdAndLost:
    def test_with_no_warm_child_the_gateway_answers_without_waiting(
        self, tmp_path, monkeypatch
    ) -> None:
        # The child never finishes warming up.
        pool = _stub_pool(tmp_path, monkeypatch, "time.sleep(60)")
        tier, calls = _gateway_tier()
        try:
            assert _call(tier) == {"from": "gateway"}
            assert _call(tier) == {"from": "gateway"}
            assert calls == ["q", "q"]
            assert pool.counts()["starting"] == 1
            assert _until(lambda: pool._warming)
            warming = list(pool._warming)
        finally:
            pool.close()
        # Closing stops a child that is still warming up, and its slot comes back.
        for conn in warming:
            assert conn.proc.wait(timeout=30) is not None
        assert _until(lambda: pool.counts()["starting"] == 0 and rp2._budget.used == 0)

    def test_a_store_recalled_once_starts_no_process(self, tmp_path, monkeypatch) -> None:
        clock = [1000.0]
        monkeypatch.setattr(rp2, "_now", lambda: clock[0])
        pool = _stub_pool(tmp_path, monkeypatch, _ANSWER)
        tier, calls = _gateway_tier()
        try:
            assert _call(tier) == {"from": "gateway"}
            clock[0] += rp2.REPEAT_WINDOW_SECS + 1
            assert _call(tier) == {"from": "gateway"}
            assert calls == ["q", "q"]
            assert pool.counts() == {"idle": 0, "busy": 0, "starting": 0, "waiting": 0}
            assert pool._reaper is None and rp2._budget.used == 0
        finally:
            pool.close()

    def test_a_warm_child_answers(self, tmp_path, monkeypatch) -> None:
        pool = _stub_pool(tmp_path, monkeypatch, _ANSWER)
        tier, calls = _gateway_tier()
        try:
            pool.grow(1)
            assert _until(lambda: pool.counts()["idle"] == 1)
            assert _call(tier) == {"from": "child"}
            assert calls == []
        finally:
            pool.close()

    def test_a_call_on_a_child_that_died_is_answered_once_in_the_gateway(
        self, tmp_path, monkeypatch
    ) -> None:
        body = """
        if job.get("kind") == "warm_v2":
            send({"op": "result", "id": job["id"], "ok": True})
        else:
            sys.exit(9)
        """
        pool = _stub_pool(tmp_path, monkeypatch, body)
        tier, calls = _gateway_tier()
        try:
            pool.grow(1)
            assert _until(lambda: pool.counts()["idle"] == 1)
            assert _call(tier) == {"from": "gateway"}
            assert calls == ["q"]
            assert pool.counts()["busy"] == 0
            assert pool._failures == 1
        finally:
            pool.close()

    def test_an_error_frame_is_answered_in_the_gateway_and_keeps_the_child(
        self, tmp_path, monkeypatch
    ) -> None:
        body = 'send({"op": "result", "id": job["id"], "ok": job.get("kind") == "warm_v2"})'
        pool = _stub_pool(tmp_path, monkeypatch, body)
        tier, calls = _gateway_tier()
        try:
            pool.grow(1)
            assert _until(lambda: pool.counts()["idle"] == 1)
            assert _call(tier) == {"from": "gateway"}
            assert calls == ["q"]
            assert pool.counts()["idle"] == 1
        finally:
            pool.close()

    def test_a_released_store_stops_its_pool(self, tmp_path, monkeypatch) -> None:
        pool = _stub_pool(tmp_path, monkeypatch, _ANSWER)
        try:
            pool.grow(1)
            assert _until(lambda: pool.counts()["idle"] == 1)
            del pool._tier_keep
            assert pool.reap() is False
            assert pool.pids() == []
        finally:
            pool.close()


class TestElastic:
    def test_waiting_callers_grow_the_pool_and_idle_children_shrink_it(
        self, tmp_path, monkeypatch
    ) -> None:
        gate = tmp_path / "gate"
        body = f"""
        if job.get("kind") != "warm_v2":
            import os
            while not os.path.exists({str(gate)!r}):
                time.sleep(0.01)
        {_ANSWER}
        """
        pool = _stub_pool(tmp_path, monkeypatch, body, ceiling=3)
        tier, calls = _gateway_tier()
        clock = [1000.0]
        monkeypatch.setattr(rp2, "_now", lambda: clock[0])
        results: list[dict] = []
        try:
            pool.grow(1)
            assert _until(lambda: pool.counts()["idle"] == 1)
            callers = [
                threading.Thread(target=lambda: results.append(_call(tier))) for _ in range(3)
            ]
            for t in callers:
                t.start()
            # One caller runs, two wait and each asks for a child: 3 live at the ceiling.
            assert _until(lambda: len(pool.pids()) == 3), pool.counts()
            gate.write_text("go")
            for t in callers:
                t.join(30)  # flake-ok: bounds the callers, each released by the gate file
            assert results == [{"from": "child"}] * 3 and calls == []
            assert pool.counts()["idle"] == 3
            clock[0] += rp2.SHRINK_IDLE_SECS - 1
            pool.reap()
            assert pool.counts()["idle"] == 3
            clock[0] += 2
            pool.reap()
            assert pool.counts()["idle"] == 1
            # A quiet store goes back to no process at all.
            clock[0] += rp2.IDLE_STOP_SECS
            assert pool.reap() is False
            assert pool.pids() == [] and rp2._budget.used == 0
        finally:
            pool.close()

    def test_the_machine_cap_serves_the_busier_store_first(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(rp2, "MAX_CHILDREN", 1)
        monkeypatch.setattr(
            rp2, "SHED_IDLE_SECS", 0.0
        )  # flake-ok: zero makes any idle child sheddable, no wait involved
        quiet = _stub_pool(tmp_path / "a", monkeypatch, _ANSWER, name="member-a")
        busy = _stub_pool(tmp_path / "b", monkeypatch, _ANSWER, name="member-b")
        # Registered as pool_for would; close() takes each out again.
        rp2._pools[(quiet.db_path, quiet.store_name)] = quiet
        rp2._pools[(busy.db_path, busy.store_name)] = busy
        try:
            quiet.grow(1)
            assert _until(lambda: quiet.counts()["idle"] == 1)
            # The machine is full: a store no busier than the holder gets nothing.
            busy.grow(1)
            assert busy.counts()["starting"] == 0 and len(quiet.pids()) == 1
            for _ in range(3):
                busy._recalls.append(rp2._now())
            busy.grow(1)
            assert quiet.pids() == [], "the quieter store gave its idle child up"
            assert _until(lambda: busy.counts()["idle"] == 1)
            assert rp2._budget.used == 1
        finally:
            quiet.close()
            busy.close()

    @pytest.mark.parametrize("why", ["about-as-busy", "just-used"])
    def test_a_warm_child_is_kept_from_a_store_that_is_not_much_busier(
        self, tmp_path, monkeypatch, why
    ) -> None:
        monkeypatch.setattr(rp2, "MAX_CHILDREN", 1)
        if why == "about-as-busy":
            monkeypatch.setattr(
                rp2, "SHED_IDLE_SECS", 0.0
            )  # flake-ok: zero makes any idle child sheddable, no wait involved
        holder = _stub_pool(tmp_path / "a", monkeypatch, _ANSWER, name="member-a")
        other = _stub_pool(tmp_path / "b", monkeypatch, _ANSWER, name="member-b")
        rp2._pools[(holder.db_path, holder.store_name)] = holder
        rp2._pools[(other.db_path, other.store_name)] = other
        try:
            holder.grow(1)
            assert _until(lambda: holder.counts()["idle"] == 1)
            for _ in range(2 if why == "about-as-busy" else 0):
                holder._recalls.append(rp2._now())
            for _ in range(3):
                other._recalls.append(rp2._now())
            other.grow(1)
            assert len(holder.pids()) == 1 and other.counts()["starting"] == 0
        finally:
            holder.close()
            other.close()

    def test_no_child_starts_while_spawning_backs_off(self, tmp_path, monkeypatch) -> None:
        clock = [1000.0]
        monkeypatch.setattr(rp2, "_now", lambda: clock[0])
        pool = _stub_pool(tmp_path, monkeypatch, "sys.exit(3)")
        tier, calls = _gateway_tier()
        try:
            pool.grow(1)
            assert _until(lambda: pool._failures == 1 and pool.counts()["starting"] == 0)
            assert _call(tier) == {"from": "gateway"}
            assert pool.counts()["starting"] == 0
        finally:
            pool.close()

    def test_a_pool_rebuilt_after_closing_keeps_backing_off(self, tmp_path, monkeypatch) -> None:
        clock = [1000.0]
        monkeypatch.setattr(rp2, "_now", lambda: clock[0])
        first = _stub_pool(tmp_path, monkeypatch, "sys.exit(3)")
        try:
            first.grow(1)
            assert _until(lambda: first._failures == 1 and first.counts()["starting"] == 0)
            clock[0] += 2  # past the 1 s backoff: the empty pool closes
            assert first.reap() is False
        finally:
            first.close()
        second = _stub_pool(tmp_path, monkeypatch, "sys.exit(3)")
        try:
            assert second._failures == 1, "the store's backoff outlives its pool"
            second.grow(1)
            assert _until(lambda: second._failures == 2 and second.counts()["starting"] == 0)
            assert second._down_until == clock[0] + 2.0
        finally:
            second.close()


class TestFollowerIndex:
    def test_a_follower_never_writes_the_change_log(self, alice) -> None:
        from kiro_crew.memory_index import store_index

        alice._index_follower = True
        index = store_index.StoreIndex(alice, store_index.IndexSettings(mode="on"))
        assert index._index_dir() is None
        assert index._ensure_log() is False
        assert not changelog.is_present(alice.db)
        index._trim(10)
        assert index.warm_state() == "scan"


def test_a_pool_child_never_offloads_again(alice, on, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RECALL_POOL_CHILD", "1")
    assert rp2.pool_for(alice, "member-alice") is None


def test_off_means_no_pool(alice, monkeypatch) -> None:
    monkeypatch.setattr(rp2, "ENABLED", False)
    assert rp2.pool_for(alice, "member-alice") is None


class TestGatewayFacts:
    def test_the_operating_point_describes_the_gateway_embedder(self, monkeypatch) -> None:
        from kiro_crew import memory_recall, memory_v2

        seen: list[tuple] = []

        def point(signature, *, embed_fn=None, instructed=False):
            seen.append((signature, embed_fn, instructed))
            return {"from": "gateway"}

        monkeypatch.setattr(memory_recall, "v2_operating_point", point)
        embed = object()
        tier = SimpleNamespace(recorded_embedding_space=lambda: "sig", embed_fn=embed)
        child_point = {"short_cosine_floor": memory_v2.INSTRUCTED_SHORT_COSINE_FLOOR}
        result = {"retrieval": {"operating_point": child_point}}
        rp2._restate_operating_point(tier, result)
        assert result["retrieval"]["operating_point"] == {"from": "gateway"}
        assert seen == [("sig", embed, True)]

    def test_a_model_that_moved_during_the_read_is_answered_in_the_gateway(
        self, tmp_path, monkeypatch
    ) -> None:
        pool = _stub_pool(tmp_path, monkeypatch, _ANSWER)
        tier, calls = _gateway_tier()
        stale = iter([False, True])
        monkeypatch.setattr(rp2, "_space_stale", lambda _tier: next(stale))
        try:
            pool.grow(1)
            assert _until(lambda: pool.counts()["idle"] == 1)
            assert _call(tier) == {"from": "gateway"}
            assert calls == ["q"]
        finally:
            pool.close()


def test_answer_uses_the_child_and_never_the_gateway_threads(tmp_path, monkeypatch) -> None:
    import asyncio

    monkeypatch.setattr(rp2, "ENABLED", True)
    pool = _stub_pool(tmp_path, monkeypatch, _ANSWER)
    tier, calls = _gateway_tier()

    async def run_here() -> dict:
        return {"from": "gateway"}

    async def both() -> list[dict]:
        kwargs = dict(cap=3000, project_dir=None, keep=None, conversation_id="")
        cold = await rp2.answer(tier, "member-stub", "q", run_here=run_here, **kwargs)
        pool.grow(1)
        assert await asyncio.to_thread(_until, lambda: pool.counts()["idle"] == 1)
        warm = await rp2.answer(tier, "member-stub", "q", run_here=run_here, **kwargs)
        return [cold, warm]

    try:
        assert asyncio.run(both()) == [{"from": "gateway"}, {"from": "child"}]
        # Submitting never starts a thread on the event loop.
        assert isinstance(rp2._executor, EnqueueOnlyThreadPoolExecutor)
    finally:
        pool.close()


class TestRouteDeadline:
    """One recall's time: the route owns it, :func:`answer` splits it once, and the
    child attempt reads only the attempt's share. Budgets are asserted, not time."""

    def _with_work(self, seconds_left: float):
        import time

        from kiro_crew.embeddings_settings import EmbeddingWork

        due = time.monotonic() + seconds_left
        return EmbeddingWork(deadline=due)  # flake-ok: the route's deadline, as it sets it

    def _in_child_under(self, tier, work):
        from kiro_crew.embeddings_settings import embedding_work

        previous = embedding_work.get()
        embedding_work.set(work)
        try:
            return rp2.in_child(
                tier,
                "member-stub",
                "q",
                cap=3000,
                project_dir=None,
                keep=None,
                conversation_id="",
            )
        finally:
            embedding_work.set(previous)

    def _answer_under(self, tier, work, run_here, on_accept=None):
        import asyncio

        from kiro_crew.embeddings_settings import embedding_work

        rp2.ENABLED = True  # the per-test floor turns it off again

        async def go():
            embedding_work.set(work)
            return await rp2.answer(
                tier,
                "member-stub",
                "q",
                run_here=run_here,
                on_accept=on_accept,
                cap=3000,
                project_dir=None,
                keep=None,
                conversation_id="",
            )

        return asyncio.run(go())

    def test_the_wait_for_a_busy_child_leaves_time_for_a_job(self, tmp_path, monkeypatch) -> None:
        pool = _stub_pool(tmp_path, monkeypatch, _ANSWER)
        tier, _calls = _gateway_tier()
        asked: list[float] = []
        monkeypatch.setattr(pool, "acquire", lambda wait: asked.append(wait) or None)
        try:
            assert self._in_child_under(tier, self._with_work(3.5)) is None
            assert len(asked) == 1 and 0 <= asked[0] <= 3.5 - rp2.MIN_JOB_SECS
        finally:
            pool.close()

    def test_too_little_time_starts_no_job(self, tmp_path, monkeypatch) -> None:
        pool = _stub_pool(tmp_path, monkeypatch, _ANSWER)
        tier, calls = _gateway_tier()
        try:
            pool.grow(1)
            assert _until(lambda: pool.counts()["idle"] == 1)
            assert self._in_child_under(tier, self._with_work(rp2.MIN_JOB_SECS / 2)) is None
            assert pool.counts()["idle"] == 1 and pool._failures == 0 and calls == []
        finally:
            pool.close()

    def test_the_attempt_reads_the_route_deadline_less_the_reserve(
        self, tmp_path, monkeypatch
    ) -> None:
        from kiro_crew.embeddings_settings import embedding_work

        pool = _stub_pool(tmp_path, monkeypatch, _ANSWER)
        tier, _calls = _gateway_tier()
        seen: list = []
        monkeypatch.setattr(rp2, "in_child", lambda *a, **k: seen.append(embedding_work.get()))
        work = self._with_work(8.0)

        async def here() -> dict:
            assert embedding_work.get() is work, "the gateway answers on the route's own work"
            return {"from": "gateway"}

        try:
            assert self._answer_under(tier, work, here) == {"from": "gateway"}
        finally:
            pool.close()
        (during,) = seen
        assert during.deadline == pytest.approx(work.deadline - rp2.LOCAL_RESERVE_SECS)
        assert during.cancelled is work.cancelled

    def test_under_the_minimum_the_gateway_answers_without_an_attempt(
        self, tmp_path, monkeypatch
    ) -> None:
        pool = _stub_pool(tmp_path, monkeypatch, _ANSWER)
        tier, _calls = _gateway_tier()
        tried: list = []
        monkeypatch.setattr(rp2, "in_child", lambda *a, **k: tried.append(1))

        async def here() -> dict:
            return {"from": "gateway"}

        try:
            work = self._with_work(rp2.LOCAL_RESERVE_SECS + rp2.MIN_JOB_SECS / 2)
            assert self._answer_under(tier, work, here) == {"from": "gateway"}
            assert tried == []
        finally:
            pool.close()

    def test_setting_up_the_waiters_counts_against_the_attempt(self, tmp_path, monkeypatch) -> None:
        pool = _stub_pool(tmp_path, monkeypatch, _ANSWER)
        tier, _calls = _gateway_tier()
        order: list[str] = []
        release = threading.Event()

        def slow_waiters():
            released = release.wait(60)
            order.append("waiters" if released else "waiters-never-released")
            raise RuntimeError("never used")

        monkeypatch.setattr(rp2, "_executor", None)
        monkeypatch.setattr(rp2, "_waiters", slow_waiters)

        async def here() -> dict:
            order.append("gateway")
            release.set()
            return {"from": "gateway"}

        try:
            work = self._with_work(rp2.LOCAL_RESERVE_SECS + 1.5)
            assert self._answer_under(tier, work, here) == {"from": "gateway"}
            assert order[0] == "gateway", "the gateway answers while the setup still waits"
        finally:
            release.set()
            pool.close()

    def test_a_late_child_is_drained_not_killed(self, tmp_path, monkeypatch) -> None:
        import asyncio

        gate = tmp_path / "gate"
        started = tmp_path / "started"
        body = f"""
        if job.get("kind") != "warm_v2":
            import os
            open({str(started)!r}, "w").close()
            while not os.path.exists({str(gate)!r}):
                time.sleep(0.01)
        {_ANSWER}
        """
        pool = _stub_pool(tmp_path, monkeypatch, body)
        tier, _calls = _gateway_tier()

        async def here() -> dict:
            return {"from": "gateway"}

        async def attempt_times_out_once_the_child_has_the_job(aws, timeout=None):
            # Drive the attempt's timeout from the job reaching the child, not the clock.
            reached = await asyncio.to_thread(_until, started.exists)
            assert reached, "the attempt never sent the job to the child"
            return set(), set(aws)

        monkeypatch.setattr(
            rp2,
            "asyncio",
            SimpleNamespace(
                **{**vars(asyncio), "wait": attempt_times_out_once_the_child_has_the_job}
            ),
        )
        try:
            pool.grow(1)
            assert _until(lambda: pool.counts()["idle"] == 1)
            (pid,) = pool.pids()
            # A long deadline, so the attempt always dispatches; it times out on the hook.
            work = self._with_work(rp2.LOCAL_RESERVE_SECS + 60.0)
            accepted: list[int] = []
            got = self._answer_under(tier, work, here, on_accept=lambda: accepted.append(1))
            assert got == {"from": "gateway"}
            assert pool.counts()["busy"] == 1, "the child is still running its job"
            gate.write_text("go")
            assert _until(lambda: pool.counts()["idle"] == 1)
            assert pool.pids() == [pid] and pool._failures == 0
            assert accepted == [], "a late answer's decision is never taken"
        finally:
            pool.close()


_ECHO_EMBED = """
if job.get("kind") == "warm_v2":
    send({"op": "result", "id": job["id"], "ok": True})
else:
    send({"op": "embed", "text": job["args"]["query"], "priority": 0, "query": True})
    reply = json.loads(sys.stdin.readline())
    send({"op": "result", "id": job["id"], "ok": True, "result": {"vector": reply.get("vector")}})
"""


class TestEmbedBeforeSeat:
    """A recall embeds its query before it waits for a child, on the call's deadline.
    The managed embedder's cache then answers the child's request for that query."""

    def _tier(self, monkeypatch, *, managed: bool = True):
        tier, calls = _gateway_tier()
        tier.embed_fn = object()  # an embedder the gateway has; never called here
        if managed:
            monkeypatch.setattr(rp2, "_managed", lambda _tier: True, raising=False)
        return tier, calls

    def _embeds(self, tier, during=None) -> list[tuple[str, bool]]:
        asked: list[tuple[str, bool]] = []

        def try_embed(text, priority=0, *, query=False):
            asked.append((text, query))
            if during is not None:
                during()
            return [0.5] * _DIM

        tier._try_embed = try_embed
        return asked

    def _clock(self, monkeypatch) -> list[float]:
        import time

        from kiro_crew.embeddings_settings import EmbeddingWork

        clock = [time.monotonic()]
        monkeypatch.setattr(
            rp2, "time", SimpleNamespace(**{**vars(time), "monotonic": lambda: clock[0]})
        )
        # in_child's left() reads the clock above and EmbeddingWork.expired() reads its
        # own: one clock for both, so a descheduled worker cannot expire the work.
        monkeypatch.setattr(
            EmbeddingWork,
            "expired",
            lambda work: work.cancelled.is_set() or clock[0] >= work.deadline,
        )
        return clock

    def _under(self, tier, work):
        from kiro_crew.embeddings_settings import embedding_work

        previous = embedding_work.get()
        embedding_work.set(work)
        try:
            return rp2.in_child(
                tier, "member-stub", "q", cap=3000, project_dir=None, keep=None, conversation_id=""
            )
        finally:
            embedding_work.set(previous)

    def _warm(self, pool) -> None:
        pool.grow(1)
        assert _until(lambda: pool.counts()["idle"] == 1)

    def test_the_query_is_embedded_before_the_seat(self, tmp_path, monkeypatch) -> None:
        pool = _stub_pool(tmp_path, monkeypatch, _ECHO_EMBED)
        tier, calls = self._tier(monkeypatch)
        asked = self._embeds(tier)
        order: list[str] = []
        acquire = pool.acquire
        monkeypatch.setattr(
            pool, "acquire", lambda wait: order.append(f"seat {len(asked)}") or acquire(wait)
        )
        try:
            self._warm(pool)
            assert _call(tier) == {"vector": [0.5] * _DIM}
            assert order == ["seat 1"], "the embed came before the seat"
            # The second is the child's request: the managed embedder's cache answers it.
            assert asked == [("q", True), ("q", True)]
            assert calls == []
        finally:
            pool.close()

    def test_a_store_with_its_own_embed_function_embeds_only_in_the_child(
        self, tmp_path, monkeypatch
    ) -> None:
        pool = _stub_pool(tmp_path, monkeypatch, _ECHO_EMBED)
        tier, _calls = self._tier(monkeypatch, managed=False)
        asked = self._embeds(tier)
        order: list[str] = []
        acquire = pool.acquire
        monkeypatch.setattr(
            pool, "acquire", lambda wait: order.append(f"seat {len(asked)}") or acquire(wait)
        )
        try:
            self._warm(pool)
            assert _call(tier) == {"vector": [0.5] * _DIM}
            assert order == ["seat 0"] and asked == [("q", True)], "no cache would keep it"
        finally:
            pool.close()

    def test_a_pool_with_no_child_embeds_nothing_here(self, tmp_path, monkeypatch) -> None:
        pool = _stub_pool(tmp_path, monkeypatch, _ECHO_EMBED)
        tier, calls = self._tier(monkeypatch)
        asked = self._embeds(tier)
        try:
            assert _call(tier) == {"from": "gateway"}
            assert asked == [] and calls == ["q"]
        finally:
            pool.close()

    def test_the_wait_for_a_seat_is_what_the_embed_left(self, tmp_path, monkeypatch) -> None:
        from kiro_crew.embeddings_settings import EmbeddingWork

        pool = _stub_pool(tmp_path, monkeypatch, _ECHO_EMBED)
        tier, _calls = self._tier(monkeypatch)
        try:
            self._warm(pool)
            clock = self._clock(monkeypatch)
            self._embeds(tier, during=lambda: clock.__setitem__(0, clock[0] + 2.0))
            waits: list[float] = []
            monkeypatch.setattr(pool, "acquire", lambda wait: waits.append(wait) or None)
            work = EmbeddingWork(clock[0] + 3.5)
            assert self._under(tier, work) is None
            assert waits == [pytest.approx(3.5 - 2.0 - rp2.MIN_JOB_SECS)]
        finally:
            pool.close()

    @pytest.mark.parametrize("how", ["late", "cancelled"])
    def test_an_embed_that_used_the_time_takes_no_seat(self, tmp_path, monkeypatch, how) -> None:
        from kiro_crew.embeddings_settings import EmbeddingWork

        pool = _stub_pool(tmp_path, monkeypatch, _ECHO_EMBED)
        tier, _calls = self._tier(monkeypatch)
        try:
            self._warm(pool)
            clock = self._clock(monkeypatch)
            work = EmbeddingWork(clock[0] + 3.5)

            def spend() -> None:
                if how == "late":
                    clock[0] += 3.5 - rp2.MIN_JOB_SECS / 2
                else:
                    work.cancelled.set()

            asked = self._embeds(tier, during=spend)
            seats: list[float] = []
            monkeypatch.setattr(pool, "acquire", lambda wait: seats.append(wait) or None)
            recalls = list(pool._recalls)
            assert self._under(tier, work) is None
            assert len(asked) == 1 and seats == [] and list(pool._recalls) == recalls
            assert pool.counts() == {"idle": 1, "busy": 0, "starting": 0, "waiting": 0}
        finally:
            pool.close()


class TestFollowerCatchUp:
    def test_changes_the_owner_trimmed_before_a_follower_saw_them_rebuild(self, alice) -> None:
        from kiro_crew.memory_index import store_index

        with alice._db_lock:
            changelog.install(alice.db, alice._lineage)
            alice.db.commit()
        seen = changelog.current_seq(alice.db)
        alice.set_semantic("project.deploy.region", "kubernetes rollout in eu-west", 0.9, "user")
        with alice._db_lock:
            assert changelog.current_seq(alice.db) > seen
            changelog.trim(alice.db, changelog.current_seq(alice.db))
            alice.db.commit()
        alice._index_follower = True
        index = store_index.StoreIndex(alice, store_index.IndexSettings(mode="on"))
        backend = SimpleNamespace(
            status=lambda: SimpleNamespace(applied_seq=seen),
            remove=lambda *a, **k: None,
            upsert=lambda *a, **k: None,
        )
        assert index._catch_up(backend) is False, "a trimmed gap must rebuild, not read as current"


class _DoubleProc:
    """The process half of an in-process child double: alive until its connection closes."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float) -> int:
        if self.returncode is None:
            raise subprocess.TimeoutExpired("child double", timeout)
        return self.returncode


class _DoubleConn:
    def __init__(self, pid: int) -> None:
        self.proc = _DoubleProc(pid)

    def close(self) -> None:
        self.proc.returncode = rp2._KILLED


class _ChildDoubles:
    """In-process children behind the pool's spawn seam; the pool's accounting stays real.

    Each start is counted with the memory limit it asked for. A warm-up waits for
    :attr:`gate`, so a test registers its demand before any child is warm; a job
    answers :attr:`frame`.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, frame: dict | None = None) -> None:
        self.gate = threading.Event()
        self.limits: list[int] = []
        self.frame = frame or {"ok": True}
        self._pids = itertools.count(2**23)  # made-up pids, above any the system gives out
        monkeypatch.setattr(rp2.recall_pool, "spawn_child", self.spawn)
        monkeypatch.setattr(rp2.recall_pool, "exchange", self.exchange)

    def spawn(self, max_rss_mb: int, **_options) -> _DoubleConn:
        self.limits.append(max_rss_mb)
        return _DoubleConn(next(self._pids))

    def exchange(self, conn: _DoubleConn, job: dict, job_id: int, **_options) -> dict:
        if job["kind"] == "warm_v2":
            assert self.gate.wait(FALLBACK_TIMEOUT_SECS), "the warm-up gate never opened"
            return {"ok": True}
        return dict(self.frame)


class TestColdContextDemand:
    """How many children cold context reads ask for, with warm-up held by a gate."""

    @pytest.fixture
    def doubles(self, monkeypatch) -> _ChildDoubles:
        monkeypatch.setattr(rp2.StorePool, "_reap_loop", lambda self: None)
        return _ChildDoubles(monkeypatch)

    @staticmethod
    def _pool(tmp_path) -> rp2.StorePool:
        tier = _Tier(tmp_path / "memory.db")
        pool = rp2.StorePool(tier, "member-stub", ceiling=4, free_memory_mb=_ROOMY)
        pool._tier_keep = tier  # hold the tier: a released one stops the pool
        return pool

    @staticmethod
    def _caller(pool: rp2.StorePool, got: list) -> threading.Thread:
        def call() -> None:
            child = pool.acquire_ready(60.0, start_children=2, ceiling=4)
            got.append(child)
            if child is not None:
                pool.release(child, "ok")

        return threading.Thread(target=call)

    def test_two_cold_reads_start_two_children(self, doubles, tmp_path, monkeypatch) -> None:
        pool = self._pool(tmp_path)
        asked: list[int] = []
        grow = pool.grow

        def spy(wanted: int) -> None:
            grow(wanted)
            asked.append(wanted)

        monkeypatch.setattr(pool, "grow", spy)
        got: list = []
        first, second = self._caller(pool, got), self._caller(pool, got)
        try:
            first.start()
            wait_until(lambda: asked == [2], describe=pool.counts)
            # The second read arrives while the first read's two children warm up.
            second.start()
            wait_until(lambda: len(asked) == 2, describe=pool.counts)
            assert asked == [2, 2]
            assert pool.counts()["starting"] == 2
            doubles.gate.set()
            wait_until(lambda: not first.is_alive() and not second.is_alive())
            assert len(got) == 2 and all(got)
            # One warm child may serve both reads before the other is warm.
            wait_until(lambda: pool.counts()["starting"] == 0, describe=pool.counts)
            assert len(pool.pids()) == 2 and pool.spawns == 2
            assert len(doubles.limits) == 2
        finally:
            doubles.gate.set()
            pool.close()

    def test_a_cold_burst_grows_to_the_ceiling(self, doubles, tmp_path) -> None:
        pool = self._pool(tmp_path)
        got: list = []
        callers = [self._caller(pool, got) for _ in range(8)]
        try:
            for caller in callers:
                caller.start()
            # No child is warm until every caller waits, so none is served early.
            wait_until(
                lambda: pool.counts()["waiting"] == 8 and pool.counts()["starting"] == 4,
                describe=pool.counts,
            )
            doubles.gate.set()
            wait_until(lambda: not any(c.is_alive() for c in callers), describe=pool.counts)
            assert len(got) == 8 and all(got)
            wait_until(lambda: pool.counts()["starting"] == 0, describe=pool.counts)
            assert len(pool.pids()) == 4 and pool.spawns == 4
            assert len(doubles.limits) == 4
        finally:
            doubles.gate.set()
            pool.close()
