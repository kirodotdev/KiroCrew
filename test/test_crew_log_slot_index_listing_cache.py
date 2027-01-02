"""The slot index answers a repeated read from one ``stat`` of the unit root.

A data home holds a few thousand session units, and every fold that asks which units a
slot owns reaches ``session_units_by_slot``, so the listing must not be paid per read.
These tests pin the bound and the correctness it must keep: once a listing is confirmed,
a repeated call on an unchanged root lists nothing; a unit created or removed is seen on
the next call, by this process or another one; a create landing in the same filesystem
timestamp tick as the first listing is seen by the confirming listing; and a root whose
stamps are far ahead of or behind this host's clock behaves the same, because only the
root's own stamps are compared.

No test waits on a clock. The elapsed-time clock the confirming listing waits on
(``store_units._monotonic_ns``) is a value each test moves with ``clock.advance()``.
"""

from __future__ import annotations

import contextlib
import copy
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.crew_log import fabric_store_units, store, store_units
from kiro_crew.crew_log.schema import KIND_SESSION
from kiro_crew.crew_log.store import CrewLog
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SLOT = "chat-cache"
_DAY_NS = 86_400 * 1_000_000_000

# ``pytester`` is not registered by default; a test module may request it by name.
pytest_plugins = ("pytester",)


class _Clock:
    """The elapsed-time clock a test moves by hand."""

    def __init__(self) -> None:
        self.now = 1_000_000_000_000

    def __call__(self) -> int:
        return self.now

    def advance(self) -> None:
        """Move past one racy window."""
        self.now += store_units._RACY_WINDOW_NS + 1


def _root() -> Path:
    root = store.crew_log_root(KIND_SESSION)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _create(unit_id: str, slot: str = SLOT) -> None:
    CrewLog.create(KIND_SESSION, unit_id, owner="owner", agent="kirocrew", slot=slot)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    held = _Clock()
    monkeypatch.setattr(store, "_monotonic_ns", held)
    return held


def _confirm(clock: _Clock) -> "dict[str, tuple[str, ...]]":
    """List the root, then list it again a window later, which confirms the listing.

    The clock moves a window by hand but the filesystem's does not, so the root's
    stamps are first set back past a window, as a real one would leave them. Without
    that, a create right after confirming can land in the tick the listed state holds,
    and on NTFS, where a directory's link count and ctime never move and its size only
    when its index grows, every stat field then stays equal.
    """
    root = _root()
    stat = root.stat()
    aged = stat.st_mtime_ns - store_units._RACY_WINDOW_NS - 1_000_000_000
    os.utime(root, ns=(stat.st_atime_ns, aged))
    store.session_units_by_slot()
    clock.advance()
    return store.session_units_by_slot()


@pytest.fixture
def listings(monkeypatch: pytest.MonkeyPatch, clock: _Clock) -> Iterator[list[str]]:
    """Every listing of the session unit root, by either spelling, while the test runs."""
    root = _root()
    seen: list[str] = []
    real_listdir = os.listdir
    real_iterdir = Path.iterdir

    def counting_listdir(path: "os.PathLike[str] | str" = ".") -> list[str]:
        if Path(path) == root:
            seen.append("listdir")
        return real_listdir(path)

    def counting_iterdir(self: Path):  # type: ignore[no-untyped-def]
        if self == root:
            seen.append("iterdir")
        return real_iterdir(self)

    monkeypatch.setattr(os, "listdir", counting_listdir)
    monkeypatch.setattr(Path, "iterdir", counting_iterdir)
    monkeypatch.setattr(store, "_slot_index", None)
    store_units._SLOT_INDEX_TRUST[0] = None
    yield seen
    store_units._SLOT_INDEX_TRUST[0] = None


def test_repeated_reads_of_an_unchanged_root_list_nothing_after_it_is_confirmed(
    listings: list[str], clock: _Clock
) -> None:
    for index in range(5):
        _create(f"acp-cache-{index}")

    first = _confirm(clock)
    assert len(first[SLOT]) == 5
    assert len(listings) == 2, "one listing, then one confirming listing a window later"

    for _ in range(50):
        assert store.session_units_by_slot() == first
        assert store.session_units_for_slot(SLOT) == first[SLOT]
    assert len(listings) == 2, "a read on an unchanged, confirmed root must not list it"


def test_a_listing_is_not_trusted_before_a_window_has_passed(
    listings: list[str], clock: _Clock
) -> None:
    _create("acp-racy-a")
    store.session_units_by_slot()
    store.session_units_by_slot()
    store.session_units_by_slot()
    assert len(listings) == 3


def test_a_created_unit_is_seen_on_the_next_read(listings: list[str], clock: _Clock) -> None:
    _create("acp-before")
    assert _confirm(clock)[SLOT] == ("acp-before",)
    assert store.session_units_for_slot(SLOT) == ("acp-before",)

    _create("acp-after")
    assert set(store.session_units_for_slot(SLOT)) == {"acp-before", "acp-after"}


def test_a_removed_unit_is_gone_on_the_next_read(listings: list[str], clock: _Clock) -> None:
    _create("acp-keep")
    _create("acp-drop")
    assert set(_confirm(clock)[SLOT]) == {"acp-keep", "acp-drop"}

    status = store.remove_unit(KIND_SESSION, "acp-drop", guard=lambda _path: True)
    assert status == store.REMOVE_REMOVED
    assert store.session_units_for_slot(SLOT) == ("acp-keep",)


def test_a_create_in_the_same_tick_as_the_first_listing_is_seen(
    listings: list[str], clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A coarse-timestamp filesystem: the second create leaves every stat field equal.

    The stat is frozen, which is what such a filesystem reports for two creates in one
    tick. The read right after it still lists, and the confirming listing a window later
    finds the second unit by name instead of trusting the equal stat.
    """
    frozen = (str(_root()), 1, 2, 3, 4, 5, 6)
    monkeypatch.setattr(store, "_root_stat_key", lambda _root: frozen)

    _create("acp-coarse-a")
    assert store.session_units_for_slot(SLOT) == ("acp-coarse-a",)
    _create("acp-coarse-b")
    assert set(store.session_units_for_slot(SLOT)) == {"acp-coarse-a", "acp-coarse-b"}

    _create("acp-coarse-c")
    clock.advance()
    assert len(store.session_units_for_slot(SLOT)) == 3, "the confirming listing missed it"


@pytest.mark.parametrize("skew_ns", [_DAY_NS, -_DAY_NS], ids=["ahead", "behind"])
def test_a_root_whose_stamps_are_off_this_hosts_clock_behaves_the_same(
    listings: list[str], clock: _Clock, skew_ns: int
) -> None:
    """A network data home whose server clock is a day ahead of or behind this host.

    The root's mtime is set a day off the local clock. The listing is still confirmed
    and then served without a listing, and a later create is still seen, because no
    filesystem stamp is compared with the local clock.
    """
    _create("acp-skew-a")
    root = _root()
    stat = root.stat()
    os.utime(root, ns=(stat.st_atime_ns, time.time_ns() + skew_ns))

    assert _confirm(clock)[SLOT] == ("acp-skew-a",)
    confirmed = len(listings)
    assert store.session_units_for_slot(SLOT) == ("acp-skew-a",)
    assert len(listings) == confirmed, "a skewed but unchanged root was listed again"

    _create("acp-skew-b")
    assert set(store.session_units_for_slot(SLOT)) == {"acp-skew-a", "acp-skew-b"}


def test_the_trust_record_is_confirmed_only_by_a_later_listing_under_the_same_stat() -> None:
    triple = object()
    window = store_units._RACY_WINDOW_NS
    key = ("r", 1, 2, 3, 4, 5, 6)
    store_units._SLOT_INDEX_TRUST[0] = None
    try:
        # The first listing started at 0 and completed at 100: it is stamped 100.
        first = store_units._next_trust(key, triple, 0, 100)
        assert first == (key, triple, 100, False)
        store_units._SLOT_INDEX_TRUST[0] = first
        late = 100 + window
        assert store_units._next_trust(key, triple, late - 1, late + 5) == (key, triple, 100, False)
        assert store_units._next_trust(key, triple, late, late + 5) == (key, triple, 100, True)
        other = ("r", 1, 2, 3, 4, 6, 6)
        assert store_units._next_trust(other, triple, late, late + 5) == (
            other,
            triple,
            late + 5,
            False,
        )
        assert store_units._next_trust(key, object(), late, late)[3] is False  # type: ignore[index]
        assert store_units._next_trust(None, triple, late, late) is None
    finally:
        store_units._SLOT_INDEX_TRUST[0] = None


def test_a_stalled_first_listing_is_timed_from_when_it_completed(
    listings: list[str], clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first listing stalls for a window between its start and its listing, and a
    create lands in that stall. A read right after cannot confirm it: the gap is counted
    from when the first listing completed, so a create in the same tick is still caught."""
    root = _root()
    frozen = (str(root), 1, 2, 3, 4, 5, 6)
    monkeypatch.setattr(store, "_root_stat_key", lambda _root: frozen)
    real_listdir = os.listdir

    def stalled_listdir(path: "os.PathLike[str] | str" = ".") -> list[str]:
        if Path(path) == root:
            clock.advance()
        return real_listdir(path)

    monkeypatch.setattr(store_units.os, "listdir", stalled_listdir)
    _create("acp-stall-a")
    assert store.session_units_for_slot(SLOT) == ("acp-stall-a",)
    monkeypatch.setattr(store_units.os, "listdir", real_listdir)

    store.session_units_for_slot(SLOT)
    _create("acp-stall-b")
    assert set(store.session_units_for_slot(SLOT)) == {"acp-stall-a", "acp-stall-b"}


def test_a_planted_index_is_not_served_on_a_stat_it_was_not_built_under(
    listings: list[str], clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _create("acp-real")
    assert _confirm(clock)[SLOT] == ("acp-real",)
    count = len(listings)

    root = _root()
    fingerprint = store._slot_root_fingerprint(root, sorted(os.listdir(root)))
    monkeypatch.setattr(store, "_slot_index", (fingerprint, {SLOT: ("planted",)}, ()))
    assert store.session_units_for_slot(SLOT) == ("planted",)
    assert len(listings) > count + 1, "the planted triple went through the listing path"


def _child(code: str, cwd: Path) -> None:
    """Run *code* in a real child interpreter on this test's data home, from *cwd*."""
    env = dict(os.environ)
    subprocess.run([sys.executable, "-c", code], check=True, env=env, cwd=cwd, timeout=60)


def test_a_unit_another_process_creates_or_removes_is_seen_on_the_next_read(
    listings: list[str], clock: _Clock, tmp_path: Path
) -> None:
    _create("acp-parent")
    assert _confirm(clock)[SLOT] == ("acp-parent",)
    settled = len(listings)

    _child(
        "from kiro_crew.crew_log.store import CrewLog\n"
        "from kiro_crew.crew_log.schema import KIND_SESSION\n"
        f"CrewLog.create(KIND_SESSION, 'acp-child', owner='owner', agent='kirocrew', slot={SLOT!r})\n",
        tmp_path,
    )
    assert set(store.session_units_for_slot(SLOT)) == {"acp-parent", "acp-child"}
    assert len(listings) == settled + 1

    assert set(_confirm(clock)[SLOT]) == {"acp-parent", "acp-child"}
    _child(
        "from kiro_crew.crew_log import store\n"
        "from kiro_crew.crew_log.schema import KIND_SESSION\n"
        "assert store.remove_unit(KIND_SESSION, 'acp-child', guard=lambda _p: True)"
        " == store.REMOVE_REMOVED\n",
        tmp_path,
    )
    assert store.session_units_for_slot(SLOT) == ("acp-parent",)


def test_a_header_published_after_the_listing_is_still_seen_on_a_cache_hit(
    listings: list[str], clock: _Clock
) -> None:
    """``create`` makes the directory first and publishes the header second; a stat-only
    hit must keep re-checking the children the listing could not prove."""
    root = _root()
    pending = root / store._store_name("acp-pending")
    pending.mkdir()
    assert _confirm(clock).get(SLOT, ()) == ()
    assert store.session_units_for_slot(SLOT) == ()
    _create("acp-pending")
    assert store.session_units_for_slot(SLOT) == ("acp-pending",)


# The eager folder's pass after each append lists the unit root at most once.

BOARD = "member-cache-board"
BOARD_UNIT = "acp-cache-board"


def _board_work(**fields: Any) -> None:
    """One ``work/recorded`` on BOARD's board, appended and acknowledged."""
    from kiro_crew.crew_log import emit as crew_log_emit

    payload: dict[str, Any] = {"slot": BOARD, "actor": "conductor", "by": BOARD}
    payload.update(fields)
    assert crew_log_emit.on_work_recorded(BOARD_UNIT, payload, timeout=5.0) is True
    assert crew_log_emit.flush(), "the board append never settled"


def _append_item(index: int) -> None:
    _board_work(
        action="create",
        item_id=f"it_1000000{index}",
        title=f"item {index}",
        acceptance={"kind": "human_approval"},
        round=1,
    )


@pytest.fixture
def eager_board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A board in its own data home, with the eager thread silenced so the test drives
    each pass itself and counts only that pass's work."""
    from kiro_crew.crew_log import eager as crew_log_eager
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.crew_log import projection as crew_log_projection

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    monkeypatch.setattr(crew_log_eager, "note_commit", lambda *a, **k: None)
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log_projection.forget_slot_folds()
    CrewLog.create(KIND_SESSION, BOARD_UNIT, owner="owner", agent="crew", slot=BOARD)
    _board_work(action="goal", goal="keep reads cheap", round=1)
    yield
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log_projection.forget_slot_folds()


@pytest.mark.parametrize("fold", ["work", "workstreams"])
def test_eager_passes_after_appends_do_not_list_the_unit_root_again(
    eager_board: None, listings: list[str], clock: _Clock, fold: str
) -> None:
    """K appends on an unchanged unit set, each followed by the eager pass that folds
    *fold*: once the listing is confirmed, no pass lists the unit root."""
    from kiro_crew.crew_log import eager as crew_log_eager
    from kiro_crew.crew_log import slot_prime

    # A pass can hand a cold prime to a background thread that lists the unit root
    # later, so every count is read only once no prime is queued or running.
    crew_log_eager._advance(BOARD, fold)
    assert slot_prime.drain(), "the first pass's prime never settled"
    clock.advance()
    crew_log_eager._advance(BOARD, fold)
    assert slot_prime.drain(), "the confirming pass's prime never settled"
    warm_listings = len(listings)
    assert warm_listings >= 1, "the first pass never reached the unit listing"

    for index in range(8):
        _append_item(index)
        crew_log_eager._advance(BOARD, fold)
    assert slot_prime.drain(), "a pass after an append left a prime running"

    assert len(listings) == warm_listings, "an eager pass listed the unit root again"


def _rootdir_teardown(config: pytest.Config) -> object:
    """The rootdir conftest's teardown hook, as a plugin for an inner session."""
    here = Path(__file__).resolve().parent.parent / "conftest.py"
    conftest = next(
        p
        for p in config.pluginmanager.get_plugins()
        if getattr(p, "__file__", None) and Path(p.__file__).resolve() == here
    )
    hooks = {"pytest_runtest_teardown": staticmethod(conftest.pytest_runtest_teardown)}
    return type("RootdirTeardown", (), hooks)()


def test_the_suite_teardown_forgets_the_index_between_tests(
    pytester: pytest.Pytester, request: pytest.FixtureRequest
) -> None:
    """A passing test's home is removed and the next test reuses its path, and ext4
    reuses its inodes, so a root this process listed before can read as the same root.
    The suite's teardown must drop the index between tests, or a unit of the same id
    is filed under the slot the earlier test's header named."""
    pytester.makepyfile(f"""
        from kiro_crew.crew_log import store_units
        from kiro_crew.crew_log.schema import KIND_SESSION
        from kiro_crew.crew_log.store import CrewLog

        def _create(slot):
            CrewLog.create(KIND_SESSION, "reused", owner="owner", agent="kirocrew", slot=slot)

        def test_fills_the_index(monkeypatch, tmp_path):
            monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
            _create("earlier-test")
            assert store_units.session_units_by_slot() == {{"earlier-test": ("reused",)}}
            assert store_units._PROVED_ROWS[0] is not None

        def test_starts_with_the_index_forgotten(monkeypatch, tmp_path):
            assert store_units._slot_index is None
            assert store_units._PROVED_ROWS[0] is None
            assert store_units._SLOT_INDEX_TRUST[0] is None
            monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
            _create({SLOT!r})
            assert store_units.session_units_by_slot() == {{{SLOT!r}: ("reused",)}}
        """)
    # Root the inner session in its own directory, not at this checkout's setup.cfg.
    pytester.makeini("[pytest]\n")
    result = pytester.runpytest_inprocess(
        "-p",
        "no:cacheprovider",
        "-n0",
        "-o",
        "addopts=",
        plugins=[_rootdir_teardown(request.config)],
    )
    result.assert_outcomes(passed=2)


class _ArrivalCondition:
    """The listing gate's condition, counting each caller that starts to wait on it."""

    def __init__(self, real: Any) -> None:
        import threading

        self.real = real
        self.waiting = threading.Semaphore(0)

    def __enter__(self) -> Any:
        return self.real.__enter__()

    def __exit__(self, *exc: object) -> Any:
        return self.real.__exit__(*exc)

    def wait(self, timeout: "float | None" = None) -> bool:
        """Bounded, so a regression that leaves a listing marked running fails the
        test instead of hanging the worker."""
        self.waiting.release()
        if not self.real.wait(FALLBACK_TIMEOUT_SECS if timeout is None else timeout):
            raise AssertionError("a caller waited past the bound: is a listing left running?")
        return True

    def notify_all(self) -> None:
        self.real.notify_all()


@pytest.fixture(autouse=True)
def _bounded_scan_waits(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Every wait on the listing gate in this file is bounded (:class:`_ArrivalCondition`),
    so a listing left marked running fails the test that meets it."""
    _floor_monkeypatch.setattr(
        store, "_SLOT_SCAN_DONE", _ArrivalCondition(store_units._SLOT_SCAN_DONE)
    )


def _held_first_listing(monkeypatch: pytest.MonkeyPatch, fail: "BaseException | None" = None):
    """Hold the first listing inside the gate until released; count every listing."""
    import threading

    real_list = fabric_store_units._list_slot_index
    inside, release = threading.Event(), threading.Event()
    listed: list[int] = []

    def held_list(*args: Any, **kwargs: Any) -> Any:
        listed.append(1)
        if len(listed) == 1:
            inside.set()
            assert release.wait(FALLBACK_TIMEOUT_SECS), "the test never released the listing"
            if fail is not None:
                raise fail
        return real_list(*args, **kwargs)

    gate = _ArrivalCondition(store_units._SLOT_SCAN_DONE)
    monkeypatch.setattr(fabric_store_units, "_list_slot_index", held_list)
    monkeypatch.setattr(store, "_SLOT_SCAN_DONE", gate)
    return inside, release, listed, gate


def _forget_the_map() -> None:
    store._slot_index = None  # type: ignore[attr-defined]
    store_units._SLOT_INDEX_TRUST[0] = None
    store_units._PROVED_ROWS[0] = None


# With the runtime fabric off: main's own test, as main has it.
def test_callers_that_miss_the_cache_together_share_one_scan(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Startup asks from many pool threads at once. While one caller reads the headers,
    the others wait for its listing instead of reading every header again beside it."""
    import threading

    for index in range(5):
        _create(f"acp-flight-{index}")
    store._slot_index = None  # type: ignore[attr-defined]
    store_units._SLOT_INDEX_TRUST[0] = None
    store_units._PROVED_ROWS[0] = None

    real_proved = store_units._proved_header
    inside = threading.Event()
    release = threading.Event()
    reads: list[str] = []

    def held_proved(directory: Path) -> "dict[str, Any] | None":
        reads.append(directory.name)
        if len(reads) == 1:
            inside.set()
            assert release.wait(FALLBACK_TIMEOUT_SECS), "the test never released the first scan"
        return real_proved(directory)

    real_lock = store_units._SLOT_INDEX_BUILD
    arrived = threading.Semaphore(0)

    class _ArrivalLock:
        def __enter__(self) -> None:
            arrived.release()
            real_lock.acquire()

        def __exit__(self, *exc: object) -> None:
            real_lock.release()

    monkeypatch.setattr(store, "_proved_header", held_proved)
    monkeypatch.setattr(store, "_SLOT_INDEX_BUILD", _ArrivalLock())

    answers: list[dict[str, tuple[str, ...]]] = []
    first = threading.Thread(target=lambda: answers.append(store.session_units_by_slot()))
    first.start()
    assert inside.wait(FALLBACK_TIMEOUT_SECS)
    assert arrived.acquire(timeout=FALLBACK_TIMEOUT_SECS)
    others = [
        threading.Thread(target=lambda: answers.append(store.session_units_by_slot()))
        for _ in range(4)
    ]
    for thread in others:
        thread.start()
    for _ in others:
        assert arrived.acquire(
            timeout=FALLBACK_TIMEOUT_SECS
        ), "a waiting caller never reached the listing"
    release.set()
    for thread in [first, *others]:
        thread.join(FALLBACK_TIMEOUT_SECS)
        assert not thread.is_alive()

    assert len(reads) == 5, "one header read per unit, however many callers asked"
    assert len(answers) == 5
    assert all(answer == answers[0] for answer in answers)
    assert len(answers[0][SLOT]) == 5


@pytest.mark.usefixtures("runtime_fabric_on")
def test_callers_that_miss_the_cache_together_share_the_next_listing_with_the_fabric_on(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Many callers miss while one lists: they share the NEXT listing, so N misses cost
    two listings, and every caller's own new unit is in the map it gets."""
    import threading

    for index in range(5):
        _create(f"acp-flight-{index}")
    _forget_the_map()
    inside, release, listed, gate = _held_first_listing(monkeypatch)

    answers: list[dict[str, tuple[str, ...]]] = []
    first = threading.Thread(target=lambda: answers.append(store.session_units_by_slot()))
    first.start()
    assert inside.wait(FALLBACK_TIMEOUT_SECS)

    def late(index: int) -> None:
        _create(f"acp-late-{index}")
        answers.append(store.session_units_by_slot())

    others = [threading.Thread(target=late, args=(index,)) for index in range(4)]
    for thread in others:
        thread.start()
    for _ in others:
        assert gate.waiting.acquire(timeout=FALLBACK_TIMEOUT_SECS), "a caller never waited"
    release.set()
    for thread in [first, *others]:
        thread.join(FALLBACK_TIMEOUT_SECS)
        assert not thread.is_alive()

    assert len(listed) == 2, "the waiting callers share one listing after the first"
    assert len(answers) == 5
    # The held first listing reads the root only after release, when all nine exist.
    every_unit = {f"acp-flight-{index}" for index in range(5)} | {
        f"acp-late-{index}" for index in range(4)
    }
    for answer in answers:
        assert set(answer) == {SLOT}
        assert sorted(answer[SLOT]) == sorted(every_unit)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_an_interrupted_listing_is_no_answer_and_its_waiters_list_again(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two callers wait for the next listing and its runner dies of something that is not
    an OSError: the runner re-raises, and the other caller gets the real map from a
    listing of its own, never an empty one taken for the store."""
    import threading

    _create("acp-cut-0")
    _forget_the_map()
    real_list = fabric_store_units._list_slot_index
    inside, release, listed, gate = _held_first_listing(monkeypatch)
    died = threading.Event()

    def dies_once(*args: Any, **kwargs: Any) -> Any:
        listed.append(1)
        if not died.is_set():
            died.set()
            raise KeyboardInterrupt
        return real_list(*args, **kwargs)

    outcomes: list[Any] = []

    def caller() -> None:
        try:
            outcomes.append(store.session_units_by_slot())
        except KeyboardInterrupt:
            outcomes.append("interrupted")

    first = threading.Thread(target=store.session_units_by_slot)
    first.start()
    assert inside.wait(FALLBACK_TIMEOUT_SECS)
    waiters = [threading.Thread(target=caller) for _ in range(2)]
    for thread in waiters:
        thread.start()
    for _ in waiters:
        assert gate.waiting.acquire(timeout=FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(fabric_store_units, "_list_slot_index", dies_once)
    release.set()
    for thread in [first, *waiters]:
        thread.join(FALLBACK_TIMEOUT_SECS)
        assert not thread.is_alive()

    assert "interrupted" in outcomes
    maps = [outcome for outcome in outcomes if outcome != "interrupted"]
    assert len(maps) == 1 and SLOT in maps[0], "the waiter read the real store"
    assert len(listed) == 3, "the held one, the one that died, the waiter's own"
    assert store_units._SLOT_SCAN_STATE["running"] is False


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_shared_listing_still_refuses_each_strict_caller_an_unprovable_unit(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A unit whose header cannot be proved but which holds entries: the strict caller
    sharing the listing is refused, the reading caller sharing it gets the map."""
    import threading

    from kiro_crew.crew_log.errors import CrewLogError

    _create("acp-good-0")
    _forget_the_map()
    inside, release, listed, gate = _held_first_listing(monkeypatch)
    results: dict[str, Any] = {}

    def strict_call() -> None:
        try:
            results["strict"] = store.session_units_by_slot(strict=True)
        except CrewLogError as exc:
            results["strict"] = exc

    first = threading.Thread(target=store.session_units_by_slot)
    first.start()
    assert inside.wait(FALLBACK_TIMEOUT_SECS)
    broken = _root() / "acp-broken-0"
    broken.mkdir()
    (broken / "log.jsonl").write_text("not a header\n", encoding="utf-8")
    waiters = [
        threading.Thread(target=strict_call),
        threading.Thread(
            target=lambda: results.setdefault("reader", store.session_units_by_slot())
        ),
    ]
    for thread in waiters:
        thread.start()
    for _ in waiters:
        assert gate.waiting.acquire(timeout=FALLBACK_TIMEOUT_SECS)
    release.set()
    for thread in [first, *waiters]:
        thread.join(FALLBACK_TIMEOUT_SECS)
        assert not thread.is_alive()

    assert isinstance(results["strict"], CrewLogError)
    assert SLOT in results["reader"]
    assert len(listed) == 2


def _unstattable_unit(name: str) -> None:
    """A unit whose header cannot be read and whose segment's ``stat`` fails with an
    OSError that is not ENOENT: owner mode 0600 on its directory, put back afterwards."""
    _create(name)
    directory = _root() / store_units._store_name(name)
    directory.chmod(0o600)
    request_restore.append(directory)


request_restore: list[Path] = []


@pytest.fixture
def restore_modes() -> Iterator[None]:
    yield
    while request_restore:
        request_restore.pop().chmod(0o700)


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX modes, not root")
def test_an_oserror_inside_the_unprovable_check_reaches_only_a_strict_caller(
    listings: list[str], monkeypatch: pytest.MonkeyPatch, restore_modes: None
) -> None:
    """Main: a reading caller gets the map, a strict caller the OSError from its own
    unprovable-unit check. The same, alone and as waiters on one shared listing."""
    import threading

    _create("acp-ok-0")
    _unstattable_unit("acp-perm-0")
    _forget_the_map()
    assert SLOT in store.session_units_by_slot()
    with pytest.raises(PermissionError):
        store.session_units_by_slot(strict=True)

    _forget_the_map()
    inside, release, listed, gate = _held_first_listing(monkeypatch)
    results: dict[str, Any] = {}

    def strict_call() -> None:
        try:
            results["strict"] = store.session_units_by_slot(strict=True)
        except OSError as exc:
            results["strict"] = exc

    first = threading.Thread(target=store.session_units_by_slot)
    first.start()
    assert inside.wait(FALLBACK_TIMEOUT_SECS)
    waiters = [
        threading.Thread(target=strict_call),
        threading.Thread(
            target=lambda: results.setdefault("reader", store.session_units_by_slot())
        ),
    ]
    for thread in waiters:
        thread.start()
    for _ in waiters:
        assert gate.waiting.acquire(timeout=FALLBACK_TIMEOUT_SECS)
    release.set()
    for thread in [first, *waiters]:
        thread.join(FALLBACK_TIMEOUT_SECS)
        assert not thread.is_alive()
    assert isinstance(results["strict"], PermissionError)
    assert SLOT in results["reader"]


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_root_that_cannot_be_listed_fails_a_strict_waiter_and_empties_a_reading_one(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real ``os.listdir`` of the root fails for the listing two waiters share: the
    strict one raises it, the reading one reads the empty map, as each would on main."""
    import threading

    _create("acp-list-0")
    _forget_the_map()
    root = _root()
    refuse = threading.Event()
    counted_listdir = os.listdir  # the ``listings`` fixture's counter

    def failing_listdir(path: "os.PathLike[str] | str" = ".") -> list[str]:
        if refuse.is_set() and Path(path) == root:
            raise PermissionError(13, "listing refused", str(path))
        return counted_listdir(path)

    monkeypatch.setattr(os, "listdir", failing_listdir)
    inside, release, listed, gate = _held_first_listing(monkeypatch)
    results: dict[str, Any] = {}

    def strict_call() -> None:
        try:
            results["strict"] = store.session_units_by_slot(strict=True)
        except OSError as exc:
            results["strict"] = exc

    first = threading.Thread(target=store.session_units_by_slot)
    first.start()
    assert inside.wait(FALLBACK_TIMEOUT_SECS)
    waiters = [
        threading.Thread(target=strict_call),
        threading.Thread(
            target=lambda: results.setdefault("reader", store.session_units_by_slot())
        ),
    ]
    for thread in waiters:
        thread.start()
    for _ in waiters:
        assert gate.waiting.acquire(timeout=FALLBACK_TIMEOUT_SECS)
    refuse.set()
    release.set()
    for thread in [first, *waiters]:
        thread.join(FALLBACK_TIMEOUT_SECS)
        assert not thread.is_alive()
    assert isinstance(results["strict"], PermissionError)
    assert results["reader"] == {}
    assert len(listed) == 2


def test_a_cache_write_inside_the_window_changes_no_answer(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Something sets the cached map to None while a strict caller's check runs (a
    teardown, a test's forget): main gives the reader the map and the strict caller the
    refusal. The gate reads no module global for its answer, so it gives the same."""
    from kiro_crew.crew_log.errors import CrewLogError

    _create("acp-good-1")
    broken = _root() / "acp-broken-1"
    broken.mkdir()
    (broken / "log.jsonl").write_text("not a header\n", encoding="utf-8")
    real_refuse = store_units._refuse_unprovable_unit

    def refuse_with_forget(*args: Any, **kwargs: Any) -> None:
        store._slot_index = None  # type: ignore[attr-defined]
        real_refuse(*args, **kwargs)

    monkeypatch.setattr(store, "_refuse_unprovable_unit", refuse_with_forget)
    _forget_the_map()
    assert SLOT in store.session_units_by_slot()
    _forget_the_map()
    with pytest.raises(CrewLogError):
        store.session_units_by_slot(strict=True)


@pytest.mark.usefixtures("runtime_fabric_on")
def test_the_shared_listing_reads_the_clock_before_the_root_stat(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order main takes and ``_next_trust`` states: clock, then stat, then list."""
    _create("acp-order-0")
    _forget_the_map()
    calls: list[str] = []
    real_clock, real_stat, real_list = (
        store_units._monotonic_ns,
        store_units._root_stat_key,
        fabric_store_units._list_slot_index,
    )

    def clock() -> int:
        calls.append("clock")
        return real_clock()

    def stat(root: Path) -> Any:
        calls.append("stat")
        return real_stat(root)

    def listing(*args: Any, **kwargs: Any) -> Any:
        calls.append("list")
        return real_list(*args, **kwargs)

    monkeypatch.setattr(store, "_monotonic_ns", clock)
    monkeypatch.setattr(store, "_root_stat_key", stat)
    monkeypatch.setattr(fabric_store_units, "_list_slot_index", listing)
    store.session_units_by_slot()
    at = calls.index("list")
    assert calls[at - 2 : at] == ["clock", "stat"], calls


def test_a_strict_caller_checks_the_names_its_own_listing_returned(
    listings: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Something replaces the cached triple between the listing's return and the strict
    caller's check: the check uses the listing's own unproven names, not the global."""
    _create("acp-own-0")
    stray = _root() / "acp-stray-0"
    _forget_the_map()
    real_list = fabric_store_units._list_slot_index

    def listing_then_replaced(*args: Any, **kwargs: Any) -> Any:
        result = real_list(*args, **kwargs)
        stray.mkdir(exist_ok=True)
        (stray / "log.jsonl").write_text("not a header\n", encoding="utf-8")
        cached = store_units._slot_index
        assert cached is not None
        store._slot_index = (cached[0], cached[1], ("acp-stray-0",))  # type: ignore[attr-defined]
        return result

    monkeypatch.setattr(fabric_store_units, "_list_slot_index", listing_then_replaced)
    assert SLOT in store.session_units_by_slot(strict=True)


# --------------------------------------------------------------------------- #
# A rebuild after the listing only GAINED names reads just those and changes only
# the slots they joined; any other change rebuilds in full. The kept map must equal
# the full rebuild at every step.
# --------------------------------------------------------------------------- #

_SLOTS = ("chat-k0", "chat-k1", "chat-k2", "")


def _state() -> "tuple[Any, Any, Any]":
    """The index as it is now. Its rows are copied: the next listing adds to them in place."""
    held = store_units._PROVED_ROWS[0]
    if held is not None:
        held = (held[0], copy.deepcopy(held[1]), held[2])
    return store_units._slot_index, held, store_units._SLOT_INDEX_TRUST[0]


def _set_state(state: "tuple[Any, Any, Any]") -> None:
    store._slot_index = state[0]  # type: ignore[attr-defined]
    store_units._PROVED_ROWS[0] = state[1]
    store_units._SLOT_INDEX_TRUST[0] = state[2]


def _cold_map() -> "dict[str, tuple[str, ...]]":
    """Every provable unit of the root, read from scratch: the answer with no memo at all."""
    root = _root()
    found: "dict[str, list[tuple[int, str]]]" = {}
    for name in sorted(os.listdir(root)):
        parsed = store_units._proved_header(root / name)
        if parsed is None or not parsed.get("slot") or not isinstance(parsed.get("id"), str):
            continue
        created = parsed.get("createdAt")
        order = created if isinstance(created, int) and not isinstance(created, bool) else 0
        found.setdefault(parsed["slot"], []).append((order, parsed["id"]))
    return {key: tuple(unit for _o, unit in sorted(pairs)) for key, pairs in found.items()}


def _without(
    by_slot: "dict[str, tuple[str, ...]]", units: "set[str]"
) -> "dict[str, tuple[str, ...]]":
    kept = {key: tuple(u for u in found if u not in units) for key, found in by_slot.items()}
    return {key: found for key, found in kept.items() if found}


@contextlib.contextmanager
def _full_rebuild(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The next listing rebuilds over every name with the SAME memo: the memo is handed
    over as a new process's file rows, which never extend a map."""
    from kiro_crew.crew_log import slot_index_file

    held = store_units._PROVED_ROWS[0]
    rows = {} if held is None else dict(held[1])
    with monkeypatch.context() as patched:
        store_units._PROVED_ROWS[0] = None
        patched.setattr(slot_index_file, "load", lambda _root, _root_id: rows)
        yield


def _kept_and_full(monkeypatch: pytest.MonkeyPatch) -> "tuple[Any, Any]":
    """One read as the code runs it, and the full rebuild from the same starting state.

    Returns both triples; the state left behind is the one the real read left."""
    before = _state()
    store.session_units_by_slot()
    kept = _state()
    _set_state(before)
    with _full_rebuild(monkeypatch):
        store.session_units_by_slot()
    full = store_units._slot_index
    _set_state(kept)
    return kept[0], full


def _segment_of(unit_id: str) -> Path:
    directory = _root() / store._store_name(unit_id)
    return next(p for p in directory.iterdir() if store_units._segment_first_seq(p) is not None)


def _rewrite_header(unit_id: str, **fields: Any) -> None:
    """Rewrite line 1 of *unit_id*'s crew log in place (what no writer does)."""
    import json

    segment = _segment_of(unit_id)
    first, _sep, rest = segment.read_text(encoding="utf-8").partition("\n")
    header = json.loads(first)
    header.update(fields)
    segment.write_text(json.dumps(header) + "\n" + rest, encoding="utf-8")


def _step(rng: Any, live: "list[str]", gone: "list[str]", serial: "list[int]") -> "str | None":
    """One random change to the root. Returns the unit id whose row a memo may now hold
    stale (a change no listing can see), else None."""
    import shutil

    kind = rng.choice(
        [
            "add",
            "add",
            "add",
            "remove",
            "readd",
            "replace_unseen",
            "rewrite",
            "pending",
            "misnamed",
            "twin",
        ]
    )
    serial[0] += 1
    if kind == "add" or not live and kind in ("remove", "replace_unseen", "rewrite", "twin"):
        unit = f"acp-k{serial[0]:04d}"
        _create(unit, slot=rng.choice(_SLOTS))
        live.append(unit)
    elif kind == "remove":
        unit = live.pop(rng.randrange(len(live)))
        assert store.remove_unit(KIND_SESSION, unit, guard=lambda _p: True) == store.REMOVE_REMOVED
        gone.append(unit)
    elif kind == "readd" and gone:
        unit = gone.pop(rng.randrange(len(gone)))
        _create(unit, slot=rng.choice(_SLOTS))
        live.append(unit)
    elif kind == "replace_unseen":
        unit = rng.choice(live)
        assert store.remove_unit(KIND_SESSION, unit, guard=lambda _p: True) == store.REMOVE_REMOVED
        _create(unit, slot=rng.choice(_SLOTS))
        return unit
    elif kind == "rewrite":
        unit = rng.choice(live)
        _rewrite_header(unit, slot=rng.choice(_SLOTS[:3]), createdAt=rng.randrange(10))
        return unit
    elif kind == "pending":
        # ``create``'s first half: the directory, no header yet; published on a later step.
        unit = f"acp-k{serial[0]:04d}"
        (_root() / store._store_name(unit)).mkdir()
        gone.append(unit)
    elif kind == "misnamed":
        # A header whose id does not fold to its directory's name.
        unit = f"acp-k{serial[0]:04d}"
        _create(unit, slot=rng.choice(_SLOTS))
        rename_with_retry(_root() / store._store_name(unit), _root() / f"misnamed-{serial[0]:04d}")
    elif kind == "twin" and live:
        # Two directories carrying one header id.
        unit = rng.choice(live)
        shutil.copytree(_root() / store._store_name(unit), _root() / f"twin-{serial[0]:04d}")
    return None


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("seed", range(8))
def test_the_kept_map_equals_a_full_rebuild_after_every_change(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    import random

    rng = random.Random(seed)
    _forget_the_map()
    for index in range(6):
        _create(f"acp-seed-{index}", slot=_SLOTS[index % 4])
    live = [f"acp-seed-{index}" for index in range(6)]
    gone: "list[str]" = []
    serial = [0]
    stale: "set[str]" = set()
    store.session_units_by_slot()
    for _ in range(40):
        held = store_units._slot_index
        held_copy = None if held is None else dict(held[1])
        changed = _step(rng, live, gone, serial)
        if changed is not None:
            stale.add(changed)
        kept, full = _kept_and_full(monkeypatch)
        assert kept[1] == full[1] and kept[2] == full[2], "the kept map is not the full rebuild"
        assert held is None or dict(held[1]) == held_copy, "a map a caller holds was changed"
        # Rows a memo keeps across a change no listing saw are the documented shortcut,
        # the same before and after; every other unit must be what the root holds.
        assert _without(kept[1], stale) == _without(_cold_map(), stale), "not what the root holds"
        # A unit that left a listing is read again when it comes back.
        stale &= set(live)


def test_a_rebuild_after_a_create_reads_only_the_new_header(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forget_the_map()
    for index in range(20):
        _create(f"acp-many-{index}", slot=_SLOTS[index % 3])
    store.session_units_by_slot()
    reads: "list[str]" = []
    real = store_units._proved_header

    def counting(directory: Path) -> Any:
        reads.append(directory.name)
        return real(directory)

    monkeypatch.setattr(store, "_proved_header", counting)
    _create("acp-many-new", slot="chat-k9")
    assert store.session_units_by_slot()["chat-k9"] == ("acp-many-new",)
    assert reads == [store._store_name("acp-many-new")]


def test_a_planted_map_is_never_extended_by_the_kept_path(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The memo belongs to the map it built; any other map rebuilds in full."""
    _forget_the_map()
    _create("acp-plant-a")
    store.session_units_by_slot()
    held = store_units._slot_index
    assert held is not None
    store._slot_index = (("other",), {SLOT: ("planted",)}, ())  # type: ignore[attr-defined]
    _create("acp-plant-b")
    assert store.session_units_by_slot() == _cold_map()


def test_a_map_built_on_another_data_home_is_never_extended(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The memo held is another root's (another data home), so it gives no rows: the
    read after the switch is the new root's own answer, with no slot only the old root had."""
    _forget_the_map()
    _create("acp-home-a", slot="chat-only-on-a")
    _create("acp-home-a2", slot=SLOT)
    assert "chat-only-on-a" in store.session_units_by_slot()
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home-b"))
    _root()
    _create("acp-home-b", slot=SLOT)
    assert store.session_units_by_slot() == _cold_map()
    cached = store_units._slot_index
    assert cached is not None and cached[2] == ()
    assert "chat-only-on-a" not in cached[1] and cached[1] == {SLOT: ("acp-home-b",)}


def test_rows_loaded_from_the_file_never_extend_a_map(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new process (no memo of its own) holding a map it did not list: the rows the
    file gives are used for a full rebuild only, never to extend that map."""
    from kiro_crew.crew_log import slot_index_file

    _forget_the_map()
    _create("acp-file-a")
    store.session_units_by_slot()
    held = store_units._PROVED_ROWS[0]
    assert held is not None
    rows = dict(held[1])
    store_units._PROVED_ROWS[0] = None
    planted = {SLOT: ("planted",), "chat-ghost": ("ghost",)}
    store._slot_index = (("other",), planted, ())  # type: ignore[attr-defined]
    monkeypatch.setattr(slot_index_file, "load", lambda _root, _root_id: rows)
    _create("acp-file-b")
    assert store.session_units_by_slot() == _cold_map()


@pytest.mark.parametrize("fail_at", range(3))
def test_one_failed_header_read_gives_the_full_rebuilds_answer_and_is_read_again(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch, fail_at: int
) -> None:
    """The header read of a new unit fails once: that read equals the full rebuild
    under the same failure (the unit is not proved yet), and the next read has it."""
    _forget_the_map()
    _create("acp-fail-old")
    store.session_units_by_slot()
    for index in range(3):
        _create(f"acp-fail-{index}", slot=_SLOTS[index])
    real = store_units._read_header_line
    calls = [0]

    def failing(path: Path) -> Any:
        calls[0] += 1
        if calls[0] == fail_at + 1:
            raise OSError("injected")
        return real(path)

    monkeypatch.setattr(store, "_read_header_line", failing)
    before = _state()
    store.session_units_by_slot()
    kept = _state()
    assert calls[0] >= fail_at + 1
    _set_state(before)
    calls[0] = 0
    with _full_rebuild(monkeypatch):
        store.session_units_by_slot()
    assert kept[0][1] == store_units._slot_index[1] and kept[0][2] == store_units._slot_index[2]
    _set_state(kept)
    monkeypatch.setattr(store, "_read_header_line", real)
    restored_at = calls[0]
    assert store.session_units_by_slot() == _cold_map()
    assert calls[0] == restored_at


@pytest.mark.usefixtures("runtime_fabric_on")
def test_an_error_inside_the_kept_path_writes_nothing(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forget_the_map()
    _create("acp-raise-old")
    store.session_units_by_slot()
    before = _state()
    memo_copy = dict(before[1][1])
    _create("acp-raise-new", slot="chat-k1")
    monkeypatch.setattr(
        store, "_proved_header", lambda _d: (_ for _ in ()).throw(RuntimeError("x"))
    )
    with pytest.raises(RuntimeError):
        fabric_store_units._list_slot_index(_root(), store_units._root_stat_key(_root()), clock())
    assert _state() == before and before[1][1] == memo_copy, "a global moved before the tail"


def test_a_listing_error_is_mains_empty_answer_then_the_full_map(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _forget_the_map()
    _create("acp-list-old")
    store.session_units_by_slot()
    _create("acp-list-new", slot="chat-k2")
    root = _root()
    real = os.listdir

    def failing(path: "os.PathLike[str] | str" = ".") -> list[str]:
        if Path(path) == root:
            raise PermissionError("injected")
        return real(path)

    monkeypatch.setattr(store_units.os, "listdir", failing)
    assert store.session_units_by_slot() == {}
    with pytest.raises(PermissionError):
        store.session_units_by_slot(strict=True)
    monkeypatch.setattr(store_units.os, "listdir", real)
    assert store.session_units_by_slot() == _cold_map()


# --------------------------------------------------------------------------- #
# A workers read lists the unit root for the crewmate's own units and once for all
# of its workers, not once per worker.
# --------------------------------------------------------------------------- #

CREWMATE = "chat-crewmate"
WORKERS = tuple(f"chat-worker-{index}" for index in range(6))


def _worker_unit(slot: str, parent: str = "") -> str:
    unit = f"acp-w-{slot}-{len(os.listdir(_root()))}"
    handle = CrewLog.create(KIND_SESSION, unit, owner="owner", agent="kirocrew", slot=slot)
    opened: "dict[str, Any]" = {
        "agent": "kirocrew-worker",
        "slot": slot,
        "model": "",
        "cwd": "/tmp",
    }
    opened.update({"owner": "owner", "resumed": False})
    if parent:
        opened["parent"] = {"slot": parent}
    handle.append("session/opened", opened, src="gateway")
    return unit


@pytest.fixture
def crewmate(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.crew_log import projection as crew_log
    from kiro_crew.crew_log import session_tree_projection as stp

    monkeypatch.setattr(stp, "created_children", lambda slot: WORKERS if slot == CREWMATE else ())
    monkeypatch.setattr(crew_log, "tree_seeded", lambda: True)
    _forget_the_map()
    _worker_unit(CREWMATE)
    for worker in WORKERS:
        _worker_unit(worker, CREWMATE)


def test_a_workers_read_after_a_start_lists_the_root_twice(
    crewmate: None, listings: list[str], clock: _Clock, runtime_fabric_on: None
) -> None:
    from kiro_crew.crew_log import projection as crew_log

    crew_log.read_slot_projection(CREWMATE, "workers")
    _worker_unit("chat-elsewhere")
    listings.clear()
    crew_log.read_slot_projection(CREWMATE, "workers")
    assert listings == ["listdir", "listdir"], "own units, then one for every worker"


def test_a_unit_created_during_a_workers_read_shows_on_the_next_read(
    crewmate: None, clock: _Clock, monkeypatch: pytest.MonkeyPatch, runtime_fabric_on: None
) -> None:
    from kiro_crew.crew_log import projection as crew_log
    from kiro_crew.crew_log import projection_readers

    seen: "dict[str, list[tuple[str, ...]]]" = {}
    real = projection_readers.worker_units
    created: "list[str]" = []

    def spying(child: str, units: "tuple[str, ...]") -> Any:
        seen.setdefault(child, []).append(tuple(units))
        if child == WORKERS[0] and not created:
            created.append(_worker_unit(WORKERS[-1], CREWMATE))
        return real(child, units)

    monkeypatch.setattr(crew_log, "worker_units", spying)
    crew_log.read_slot_projection(CREWMATE, "workers")
    crew_log.read_slot_projection(CREWMATE, "workers")
    first, second = seen[WORKERS[-1]]
    assert created[0] not in first, "one listing serves the whole read"
    assert created[0] in second


def _set_created_at(unit_id: str, created_at: int) -> None:
    _rewrite_header(unit_id, createdAt=created_at)


def test_the_listing_a_workers_read_hands_over_orders_a_worker_like_its_own(
    crewmate: None, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A worker with units the succession chain cannot relate (roots, so the clock and
    then the store's listing order decide), whose clock order is not their id order and
    two of which tie: the order a workers read folds them in is the order the worker's
    own listing gives. It pins that the tie between roots of equal createdAt follows the
    handed-over listing's order, the same as the worker's own listing."""
    from kiro_crew.crew_log import projection as crew_log
    from kiro_crew.crew_log import projection_readers

    worker = WORKERS[1]
    for _ in range(3):
        _worker_unit(worker, CREWMATE)
    ids = sorted(store.session_units_for_slot(worker))
    assert len(ids) == 4
    for unit, created_at in zip(reversed(ids), (10, 20, 20, 30)):
        _set_created_at(unit, created_at)
    _forget_the_map()
    projection_readers._NEWEST_UNITS.clear()
    own = projection_readers.units_in_succession(worker)
    assert own != tuple(ids), "the clock order must not be the id order"
    seen: "list[tuple[str, ...]]" = []
    real = projection_readers.worker_units

    def spying(child: str, units: "tuple[str, ...]") -> Any:
        if child == worker:
            seen.append(tuple(units))
        return real(child, units)

    projection_readers._NEWEST_UNITS.clear()
    monkeypatch.setattr(crew_log, "worker_units", spying)
    crew_log.read_slot_projection(CREWMATE, "workers")
    assert seen == [own]
