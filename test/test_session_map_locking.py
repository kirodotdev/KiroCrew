"""SessionMap's threading contract: the lock, the batch, and the ratchets.

Every mutation rewrites the whole map from ``_data``, so a read-modify-write is atomic
only under ``_MAP_LOCK``. Four properties are pinned here:

1. more than one thread may call the map, and no entry is lost;
2. a ``batched_save`` block is ONE critical section, not merely one write;
3. a lock-FREE reader never observes a half-built structure, which is the price
   of leaving the hot single-key probes unlocked;
4. the two rules that no runtime assertion can express are ratcheted
   structurally — every mutating/iterating method holds the lock, and no
   ``batched_save`` block anywhere in the tree awaits.
"""

from __future__ import annotations

import ast
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from source_corpus import parsed_candidates

import kiro_crew.session_map as session_map_mod
from kiro_crew import session_map_store
from kiro_crew.messaging.link import ChannelLink, legacy_dashboard_mirror_key
from kiro_crew.session_map import SESSION_MAP_FILENAME, SessionMap

SRC = Path(session_map_mod.__file__).resolve().parent


@pytest.fixture
def session_map(tmp_path):
    with patch("kiro_crew.session_map.config_dir", return_value=tmp_path):
        yield SessionMap()


class TestConcurrentMutation:
    """Property 1: any thread may call the map."""

    def test_parallel_writers_lose_no_entry(self, session_map, tmp_path):
        """Every key written from N threads survives in the persisted file.

        Without the lock this is the lost update the issue describes: each
        ``set`` rewrites the WHOLE map from ``_data``, so two threads that
        interleave read-modify-write drop one another's entries — and the file
        keeps whichever ``os.replace`` happened to land last.
        """
        errors: list[BaseException] = []
        start = threading.Barrier(8)

        def writer(n: int) -> None:
            try:
                start.wait(timeout=10)
                for i in range(25):
                    session_map.set(f"dashboard:t{n}-{i}", f"sid-{n}-{i}")
            except BaseException as exc:  # pragma: no cover - reported below
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        assert errors == []
        with patch("kiro_crew.session_map.config_dir", return_value=tmp_path):
            reloaded = SessionMap()
        persisted = reloaded.mapped_sids_by_key()
        expected = {f"dashboard:t{n}-{i}": f"sid-{n}-{i}" for n in range(8) for i in range(25)}
        assert persisted == expected

    def test_iterating_reader_survives_concurrent_writer(self, session_map):
        """A scan does not blow up on a dict mutated underneath it.

        An unlocked scan of ``_data`` racing a writer raises ``RuntimeError: dictionary
        changed size during iteration``. The switch interval is shortened because at the
        default 5 ms a scan usually finishes inside one slice and the race is rarely seen.
        """
        for i in range(600):
            session_map.set(f"dashboard:seed-{i}", f"sid-{i}")
        errors: list[BaseException] = []
        stop = threading.Event()
        running = threading.Event()

        def writer() -> None:
            i = 0
            try:
                while not stop.is_set():
                    session_map.set(f"dashboard:churn-{i}", f"sid-churn-{i}")
                    running.set()
                    session_map.delete(f"dashboard:churn-{i}")
                    i += 1
            except BaseException as exc:  # pragma: no cover - reported below
                errors.append(exc)

        previous_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        t = threading.Thread(target=writer)
        t.start()
        try:
            assert running.wait(timeout=10)
            for _ in range(200):
                session_map.mapped_sids_by_key()
                session_map.find_key_by_sid("sid-599")
        finally:
            stop.set()
            t.join(timeout=30)
            sys.setswitchinterval(previous_interval)
        assert errors == []


class TestDeleteIfSid:
    def test_reports_match_mismatch_and_absence(self, session_map):
        key = "subagent:kept-run"
        session_map.set(key, "rejected-sid")

        assert session_map.delete_if_sid(key, "other-sid") == (
            False,
            "rejected-sid",
        )
        assert session_map.mapped_sid(key) == "rejected-sid"
        assert session_map.delete_if_sid("subagent:absent", "rejected-sid") == (
            False,
            None,
        )
        assert session_map.delete_if_sid(key, "rejected-sid") == (
            True,
            "rejected-sid",
        )
        assert session_map.mapped_sid(key) == ""

    def test_compare_and_delete_excludes_a_successor_writer(self, session_map):
        key = "subagent:kept-run"
        session_map.set(key, "rejected-sid")
        compare_completed = threading.Event()
        release_delete = threading.Event()
        successor_written = threading.Event()
        result: list[tuple[bool, str | None]] = []
        real_remove = session_map._remove_entry

        def held_remove(*args, **kwargs):
            compare_completed.set()
            assert release_delete.wait(timeout=10), "delete hold was not released"
            return real_remove(*args, **kwargs)

        def delete_rejected() -> None:
            result.append(session_map.delete_if_sid(key, "rejected-sid"))

        def write_successor() -> None:
            session_map.set(key, "successor-sid")
            successor_written.set()

        with patch.object(session_map, "_remove_entry", side_effect=held_remove):
            deleter = threading.Thread(target=delete_rejected)
            deleter.start()
            assert compare_completed.wait(timeout=10), "delete never completed its comparison"
            successor = threading.Thread(target=write_successor)
            successor.start()
            try:
                assert not successor_written.wait(
                    timeout=0.5
                ), "successor interleaved between the expected-SID comparison and delete"
            finally:
                release_delete.set()
                deleter.join(timeout=10)
                successor.join(timeout=10)

        assert not deleter.is_alive() and not successor.is_alive()
        assert result == [(True, "rejected-sid")]
        assert successor_written.is_set()
        assert session_map.mapped_sid(key) == "successor-sid"


class TestBatchIsOneCriticalSection:
    """Property 2: a batch excludes other threads, not just extra writes."""

    def test_writer_cannot_interleave_with_a_batch(self, session_map):
        entered = threading.Event()
        other_finished = threading.Event()

        def other_writer() -> None:
            entered.wait(timeout=10)
            session_map.set("dashboard:outsider", "sid-outsider")
            other_finished.set()

        t = threading.Thread(target=other_writer)
        t.start()
        try:
            with session_map.batched_save():
                session_map.set("dashboard:a", "sid-a")
                entered.set()
                # The other thread is now runnable and wants the same map. It
                # must not be able to complete its whole-map write inside this
                # block: doing so would put its entry in a snapshot this batch
                # then overwrites on exit.
                assert not other_finished.wait(timeout=0.5)
                session_map.set("dashboard:b", "sid-b")
        finally:
            entered.set()
            t.join(timeout=30)

        assert other_finished.is_set()
        keys = session_map.mapped_sids_by_key()
        assert {"dashboard:a", "dashboard:b", "dashboard:outsider"} <= set(keys)

    def test_batch_still_collapses_to_one_write(self, session_map):
        with patch.object(SessionMap, "_write", autospec=True) as write:
            with session_map.batched_save():
                session_map.set("dashboard:a", "sid-a")
                session_map.set("dashboard:b", "sid-b")
                session_map.set_flag("dashboard:a", "temporary", True)
        assert write.call_count == 1
        assert session_map.mapped_sids_by_key() == {"dashboard:a": "sid-a", "dashboard:b": "sid-b"}
        assert session_map.get_flag("dashboard:a", "temporary") is True

    def test_lock_is_released_when_a_batch_raises(self, session_map):
        with pytest.raises(ValueError):
            with session_map.batched_save():
                session_map.set("dashboard:a", "sid-a")
                raise ValueError("boom")
        # A leaked lock would hang this call rather than fail it.
        done = threading.Event()

        def probe() -> None:
            session_map.set("dashboard:after", "sid-after")
            done.set()

        t = threading.Thread(target=probe)
        t.start()
        t.join(timeout=10)
        assert done.is_set()
        # The partial sequence still reached disk (unchanged pre-existing rule).
        assert "dashboard:a" in session_map.mapped_sids_by_key()

    def test_lock_if_free_never_waits_on_a_batch_in_another_thread(self, session_map):
        with session_map.lock_if_free() as free:
            assert free is True
        holding, done, released = threading.Event(), threading.Event(), []

        def batch() -> None:
            with session_map.batched_save():
                holding.set()
                released.append(done.wait(timeout=30))

        t = threading.Thread(target=batch)
        t.start()
        try:
            assert holding.wait(timeout=30)
            with session_map.lock_if_free() as free:
                assert free is False
        finally:
            done.set()
            t.join(timeout=30)
        assert not t.is_alive() and released == [True]


class TestLockFreeReadsSeeWholeStructures:
    """Property 3: what leaving the hot probes unlocked obliges writers to do."""

    def test_thread_index_probe_never_sees_a_missing_owner(self, session_map):
        """``get_session_for_thread`` resolves during a concurrent rebuild.

        The probe is lock-free (hot path of every Slack reply), and an unowned thread forks
        the reply into a new session, so the rebuild must publish a finished dict by rebinding.
        """
        for i in range(400):
            session_map.set_slack_link(f"dashboard:chat-{i}", f"ts-{i}", "C1")
        misses: list[str] = []
        stop = threading.Event()
        running = threading.Event()

        def rebuilder() -> None:
            while not stop.is_set():
                session_map._rebuild_thread_index()
                running.set()

        previous_interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        t = threading.Thread(target=rebuilder)
        t.start()
        try:
            assert running.wait(timeout=10)
            for _ in range(4000):
                if session_map.get_session_for_thread("ts-399") != "dashboard:chat-399":
                    misses.append("unowned")
                    break
        finally:
            stop.set()
            t.join(timeout=30)
            sys.setswitchinterval(previous_interval)
        assert misses == []

    def test_a_binding_read_between_two_writer_steps_answers_before_or_after(self, session_map):
        """``get_mirror_link`` and ``get_slack_link`` read without the lock.

        So a read that lands between two steps of a writer must answer the binding as
        it was before the write or after it: never the legacy row a clear exposes
        while it pops the canonical one, never a thread paired with the old channel.
        """
        reads: list[object] = []
        probe: list = []

        class Observed(dict):
            """A map row that reads the binding after each change, as another thread can."""

            def __setitem__(self, key, value):
                super().__setitem__(key, value)
                reads.append(probe[0]())

            def pop(self, *args):
                value = super().pop(*args)
                reads.append(probe[0]())
                return value

            def update(self, *args, **kwargs):
                super().update(*args, **kwargs)
                reads.append(probe[0]())

        chan, legacy = "discord:chan-1", legacy_dashboard_mirror_key("discord:chan-1")
        superseded = ChannelLink("discord", channel_id="superseded")
        session_map.set_mirror_link(chan, ChannelLink("discord", channel_id="live"))
        live = session_map.get_mirror_link(chan)
        session_map._data[chan] = Observed(session_map._data[chan])
        session_map._data[legacy] = Observed({"sid": "", "mirror": superseded.to_dict()})
        probe[:] = [lambda: session_map.get_mirror_link(chan)]
        assert session_map.clear_mirror_link(chan) is True
        assert reads and all(read in (live, None) for read in reads), reads

        reads.clear()
        session_map.set_slack_link("dashboard:chat-1", "ts-1", "C1")
        session_map._data["dashboard:chat-1"] = Observed(session_map._data["dashboard:chat-1"])
        probe[:] = [lambda: session_map.get_slack_link("dashboard:chat-1")]
        session_map.set_slack_link("dashboard:chat-1", "ts-2", "C2")
        assert reads and all(read in (("ts-1", "C1"), ("ts-2", "C2")) for read in reads), reads


class TestLockHoldIsBounded:
    """A caller can WAIT now, so what runs under the lock must stay bounded."""

    def test_worker_thread_construction_does_not_block_the_loop(self, session_map, tmp_path):
        """Building a `SessionMap()` off-loop must not stall a loop-side mutation.

        `handlers/session_storage._build_index` builds one under `asyncio.to_thread`; `_load`
        holding the lock across its read would stall every loop task. The read is made slow.
        """
        for i in range(300):
            session_map.set(f"dashboard:seed-{i}", f"sid-{i}")

        # ``_load`` reads through ``read_bytes_with_retry`` (the Windows
        # sharing-violation retry), so that is the seam made slow. Patching the
        # name ``session_map_store`` imported pins that ``_load`` uses it: a
        # read that bypassed the helper would never park here.
        real_read = session_map_store.read_bytes_with_retry
        reading = threading.Event()
        release = threading.Event()

        def slow_read(path, *a, **kw):
            if Path(path).name == SESSION_MAP_FILENAME:
                reading.set()
                release.wait(timeout=10)
            return real_read(path, *a, **kw)

        loop_side_done = threading.Event()

        def worker() -> None:
            with patch("kiro_crew.session_map.config_dir", return_value=tmp_path):
                with patch.object(session_map_store, "read_bytes_with_retry", slow_read):
                    SessionMap()

        t = threading.Thread(target=worker)
        t.start()
        try:
            assert reading.wait(timeout=10), "worker never reached the file read"
            # The worker is now parked INSIDE _load. A loop-side mutation must
            # complete anyway.
            mutator = threading.Thread(
                target=lambda: (
                    session_map.set_slack_link("dashboard:seed-0", "ts-0", "C1"),
                    loop_side_done.set(),
                )
            )
            mutator.start()
            assert loop_side_done.wait(
                timeout=5
            ), "a loop-side mutation blocked behind a worker thread's map file read"
            mutator.join(timeout=10)
        finally:
            release.set()
            t.join(timeout=30)

    def test_no_guarded_method_reads_the_map_file(self):
        """Ratchet: the file read/parse stays outside the lock.

        This is the invariant behind the bound in the class contract. A future
        `reload()` decorated `@_guarded` would reintroduce exactly the stall the
        test above pins.
        """
        offenders = []
        for fn in _session_map_class().body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            decorators = {d.id for d in fn.decorator_list if isinstance(d, ast.Name)}
            if "_guarded" not in decorators:
                continue
            for node in ast.walk(fn):
                name = _called_name(node)
                if name in _MAP_FILE_READERS:
                    offenders.append(f"{fn.name} -> {name}")
        assert offenders == [], (
            f"guarded methods read/parse the map file: {offenders}. Reading the "
            "file is the one unbounded step in this class; holding the lock "
            "across it lets an off-loop construction stall every gateway task."
        )

    def test_load_reads_the_map_file_through_the_retry_helper(self):
        """`_load` reads via `read_bytes_with_retry`, never a bare `Path` read.

        The helper rides out a transient Windows sharing violation; a bare read
        would turn one into the refuse-writes state until a restart. It is also
        the seam the construction test above makes slow.
        """
        load = next(
            fn
            for fn in _session_map_class().body
            if isinstance(fn, ast.FunctionDef) and fn.name == "_load"
        )
        called = {_called_name(node) for node in ast.walk(load)} - {None}
        assert "read_bytes_with_retry" in called
        bare = called & {"read_text", "read_bytes", "open"}
        assert bare == set(), f"_load reads the map file without the retry helper: {bare}"

    def test_load_runs_only_from_init(self):
        """`_load`'s safety rests on the instance being unpublished.

        It is unguarded because `__init__` is the only caller, so no other thread
        can see `self` yet. A second call site from a live instance would make it
        an unsynchronized writer.
        """
        callers = []
        for fn in _session_map_class().body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            for node in ast.walk(fn):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "_load"
                ):
                    callers.append(fn.name)
        assert callers == ["__init__"], (
            f"_load is called from {callers}; it is unguarded ONLY because the "
            "instance is not yet shared with any other thread."
        )


#: Calls that read or parse the map file, by the name they are called through.
_MAP_FILE_READERS = frozenset(
    {"read_text", "read_bytes", "read_bytes_with_retry", "loads", "load", "loads_user_json"}
)


def _called_name(node: ast.AST) -> str | None:
    """The bare name a call is made through: ``f(...)`` and ``x.f(...)`` both give ``f``."""
    if not isinstance(node, ast.Call):
        return None
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    if isinstance(node.func, ast.Name):
        return node.func.id
    return None


def _owner_trees() -> list[ast.Module]:
    """Every module ``SessionMap`` binds members from (``session_map._OWNERS``), parsed."""
    trees = [
        ast.parse((SRC / f"{owner.rpartition('.')[2]}.py").read_text(encoding="utf-8"))
        for owner in session_map_mod._OWNERS
    ]
    assert trees, "SessionMap binds its members from owner modules beside the facade"
    return trees


def _family_tree() -> ast.Module:
    """``session_map.py`` and every owner module, scanned as one module."""
    facade = ast.parse((SRC / "session_map.py").read_text(encoding="utf-8"))
    owners = [node for tree in _owner_trees() for node in tree.body]
    return ast.Module(body=[*facade.body, *owners], type_ignores=[])


def _session_map_class() -> ast.ClassDef:
    tree = ast.parse((SRC / "session_map.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "SessionMap":
            # The class binds an owner's function by name (``m = _owner.m``, or
            # ``staticmethod(_owner.m)``), so those functions are its members: scan them.
            names = {
                target.id
                for stmt in node.body
                if isinstance(stmt, ast.Assign)
                for target in stmt.targets
                if isinstance(target, ast.Name)
            }
            bound = [
                fn
                for owner_tree in _owner_trees()
                for fn in owner_tree.body
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name in names
            ]
            assert bound, "no owner function was found to scan with the class"
            node.body.extend(bound)
            return node
    raise AssertionError("SessionMap class not found")


def _touches_map_structure(fn: ast.FunctionDef) -> bool:
    """True when *fn* mutates or iterates ``_data`` / ``_thread_to_session``.

    Structural, not name-based: a new method is caught by what it does, not by
    what it is called. Recognized shapes are assignment/``del`` to a subscript
    of the dict, a ``.pop``/``.clear``/``.setdefault`` call on it, iteration
    over it, and handing the whole dict to another callable (``json.dump``).
    """
    guarded = {"_data", "_thread_to_session"}

    def names_map(node: ast.AST) -> bool:
        return isinstance(node, ast.Attribute) and node.attr in guarded

    for node in ast.walk(fn):
        if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for tgt in targets:
                if isinstance(tgt, ast.Subscript) and names_map(tgt.value):
                    return True
        if isinstance(node, ast.Delete):
            for tgt in node.targets:
                if isinstance(tgt, ast.Subscript) and names_map(tgt.value):
                    return True
        if isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr in {"pop", "clear", "setdefault"}
                and names_map(func.value)
            ):
                return True
            if any(names_map(arg) for arg in node.args):
                return True
        if isinstance(node, (ast.For, ast.comprehension)):
            iterable = node.iter
            if names_map(iterable):
                return True
            if (
                isinstance(iterable, ast.Call)
                and isinstance(iterable.func, ast.Attribute)
                and iterable.func.attr in {"items", "keys", "values"}
                and names_map(iterable.func.value)
            ):
                return True
    return False


class TestLockRatchet:
    """Property 4a: a mutator cannot be added without the lock."""

    def test_every_structural_method_holds_the_lock(self):
        offenders = []
        for fn in _session_map_class().body:
            if not isinstance(fn, ast.FunctionDef):
                continue
            if fn.name == "batched_save":
                continue  # takes the lock explicitly around its yield
            decorators = {d.id for d in fn.decorator_list if isinstance(d, ast.Name)}
            if _touches_map_structure(fn) and "_guarded" not in decorators:
                offenders.append(fn.name)
        assert offenders == [], (
            "SessionMap methods mutate or iterate the map without @_guarded: "
            f"{offenders}. The loop is no longer the only mutex — see the class "
            "docstring's threading contract."
        )

    def test_ratchet_detects_an_unguarded_mutator(self):
        """The ratchet above fails when the decorator is dropped.

        Without this, a detector that silently stopped matching would keep
        reporting an empty offender list forever.
        """
        fn = ast.parse(
            "def set_thing(self, k, v):\n    self._data[k] = v\n    self._save()\n"
        ).body[0]
        assert isinstance(fn, ast.FunctionDef)
        assert _touches_map_structure(fn)
        scan = ast.parse("def read_thing(self, k):\n    return self._data.get(k)\n").body[0]
        assert isinstance(scan, ast.FunctionDef)
        assert not _touches_map_structure(scan)


class TestNoLockAcrossFlushAwait:
    """The deferred flush must never hold ``_MAP_LOCK`` across its await.

    Only the serialized payload crosses into ``asyncio.to_thread``. Ratcheted: no ``async
    def`` decorated ``@_guarded`` (it would lock only while building the coroutine), and no
    ``with _MAP_LOCK`` inside an ``async def`` that awaits.
    """

    @staticmethod
    def _async_defs(tree: ast.AST):
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef):
                yield node

    def test_no_async_def_is_guarded(self):
        offenders = []
        tree = _family_tree()
        for fn in self._async_defs(tree):
            decorators = {d.id for d in fn.decorator_list if isinstance(d, ast.Name)}
            if "_guarded" in decorators:
                offenders.append(fn.name)
        assert offenders == [], (
            f"async functions decorated @_guarded: {offenders}. The wrapper "
            "releases the lock as soon as the coroutine OBJECT is built, so the "
            "decoration is not protection — and making it real would hold the "
            "lock across an await."
        )

    def test_no_map_lock_block_awaits(self):
        offenders: list[str] = []
        tree = _family_tree()
        for fn in self._async_defs(tree):
            for node in ast.walk(fn):
                if not isinstance(node, (ast.With, ast.AsyncWith)):
                    continue
                holds_map_lock = any(
                    isinstance(item.context_expr, ast.Name) and item.context_expr.id == "_MAP_LOCK"
                    for item in node.items
                )
                if not holds_map_lock:
                    continue
                for inner in ast.walk(node):
                    if isinstance(inner, (ast.Await, ast.AsyncFor, ast.AsyncWith)):
                        offenders.append(f"{fn.name}:{inner.lineno}")
        assert offenders == [], (
            f"_MAP_LOCK is held across an await at: {offenders}. Serialize "
            "under the lock, write off-lock — a lock held across the flush "
            "await lets a coroutine interleave while worker threads stall."
        )

    def test_ratchet_detects_a_lock_held_across_await(self):
        tree = ast.parse(
            "async def f(s):\n"
            "    with _MAP_LOCK:\n"
            "        payload = s._serialize()\n"
            "        await asyncio.to_thread(s._write_payload, payload)\n"
        )
        fns = list(self._async_defs(tree))
        assert len(fns) == 1
        found = False
        for node in ast.walk(fns[0]):
            if isinstance(node, ast.With) and any(
                isinstance(i.context_expr, ast.Name) and i.context_expr.id == "_MAP_LOCK"
                for i in node.items
            ):
                found = found or any(isinstance(n, ast.Await) for n in ast.walk(node))
        assert found


class TestNoAwaitInsideBatch:
    """Property 4b: no ``batched_save`` block anywhere in the tree awaits."""

    @staticmethod
    def _batch_blocks(tree: ast.AST):
        for node in ast.walk(tree):
            if not isinstance(node, (ast.With, ast.AsyncWith)):
                continue
            for item in node.items:
                expr = item.context_expr
                if (
                    isinstance(expr, ast.Call)
                    and isinstance(expr.func, ast.Attribute)
                    and expr.func.attr == "batched_save"
                ):
                    yield node
                    break

    #: A block can only be one this gate cares about if the module spells
    #: ``batched_save``, so nothing else is worth parsing.
    _REQUIRE_ALL = ("batched_save",)

    def test_no_batch_block_awaits(self):
        offenders: list[str] = []
        for path, _text, tree in parsed_candidates(self._REQUIRE_ALL):
            if "_vendor" in path.parts:
                continue
            for block in self._batch_blocks(tree):
                for inner in ast.walk(block):
                    if isinstance(inner, (ast.Await, ast.AsyncFor, ast.AsyncWith)):
                        offenders.append(f"{path.name}:{inner.lineno}")
        assert offenders == [], (
            "batched_save() is held across an await at: "
            f"{offenders}. The lock is reentrant per THREAD, so an await lets "
            "another coroutine on the same loop into the block while a worker "
            "thread waiting on the lock stalls until the await returns."
        )

    def test_ratchet_detects_an_awaiting_batch(self):
        tree = ast.parse(
            "async def f(s):\n"
            "    with s.batched_save():\n"
            "        s.set('k', 'v')\n"
            "        await s.flush()\n"
        )
        blocks = list(self._batch_blocks(tree))
        assert len(blocks) == 1
        assert any(isinstance(n, ast.Await) for n in ast.walk(blocks[0]))
