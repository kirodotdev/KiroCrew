"""A stalled credential helper holds no search worker past its budget.

``_get_client`` runs the profile's ``credential_process`` helper with no time
limit. Under a search budget the setup runs on its own thread, so these tests
stand a fake ``_get_client`` held on an event in for a hung helper. A fake
clock drives every budget decision: the module's ``time`` is patched, and the
setup wait (``_wait_for_setup``) is replaced so that a search either parks
until the test finishes the setup, or spends its wait on the fake clock.
Nothing sleeps, and no assertion depends on a real wait running out.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_bedrock_kb_connector import FakeClient, _add_source, _hit

from kiro_crew.knowledge.connectors import bedrock_kb
from kiro_crew.testing.wait import default_timeout, wait_until


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


class _Waits:
    """The setup wait, on the fake clock.

    A search on a thread named in ``spend`` spends its whole wait at once: the
    clock moves on by the timeout and the wait answers whether the setup is
    done. Any other search parks until the setup is done, bounded only by
    ``default_timeout()`` as a safety net; ``parked(name)`` is set once that
    thread parks. ``timeouts[name]`` is the last wait that thread asked for.
    """

    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.spend: set[str] = set()
        self.timeouts: dict[str, float] = {}
        self._parked: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def parked(self, name: str) -> threading.Event:
        with self._lock:
            return self._parked.setdefault(name, threading.Event())

    def __call__(self, setup, timeout: float) -> bool:
        name = threading.current_thread().name
        self.timeouts[name] = timeout
        if name in self.spend:
            self.clock.now += timeout
            return setup.done.is_set()
        self.parked(name).set()
        return setup.done.wait(default_timeout())


def _source(sid: str, profile: str, region: str = "us-east-1") -> dict:
    props = {"kb_ids": "KBAAA11111", "region": region, "profile": profile}
    return {
        "id": sid,
        "name": "KB",
        "uri": f"bedrock-kb://{region}/KBAAA11111",
        "properties": json.dumps(props),
    }


def _search(connector, source: dict, deadline: float) -> list:
    """One search of ``source`` that must end by ``deadline`` on the fake clock."""
    return connector.search(source, "q", 3, deadline=deadline)


def _bounded(store, timeout: float) -> list:
    """One bounded search of every source in ``store``, with budget ``timeout``."""
    return bedrock_kb.search_remote_sources_bounded(store, "q", 3, timeout=timeout)


@pytest.fixture()
def store():
    # Read from the bounded search's pool thread.
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT, source_type TEXT, "
        "uri TEXT, properties TEXT)"
    )
    yield SimpleNamespace(db=conn)
    conn.close()


@pytest.fixture()
def pool(monkeypatch):
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kb-pool")
    monkeypatch.setattr(bedrock_kb, "_search_pool", executor)
    monkeypatch.setattr(
        bedrock_kb,
        "_search_slots",
        threading.BoundedSemaphore(bedrock_kb._MAX_PENDING_SEARCHES),
    )
    yield executor
    executor.shutdown(wait=True)


@pytest.fixture()
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(bedrock_kb, "time", SimpleNamespace(monotonic=fake.monotonic))
    monkeypatch.setattr(bedrock_kb, "_grant_still_current", lambda expected, current: True)
    monkeypatch.setattr(
        bedrock_kb, "_registration_still_attested", lambda registration, attested: True
    )
    monkeypatch.setattr(bedrock_kb, "_last_searches", {})
    return fake


@pytest.fixture()
def waits(monkeypatch, clock):
    fake = _Waits(clock)
    monkeypatch.setattr(bedrock_kb, "_wait_for_setup", fake)
    return fake


class _Helper:
    """A fake ``_get_client``: ``team`` in ``us-east-1`` blocks until released."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls: list[str] = []
        self.client = FakeClient(results_by_kb={"KBAAA11111": [_hit("hit", 0.9)]})

    def __call__(self, region, profile):
        self.calls.append(profile)
        if (profile, region) == ("team", "us-east-1") and not self.release.is_set():
            self.entered.set()
            # Released by the test; the bound only stops a broken test hanging.
            self.release.wait(default_timeout())
        return self.client, None


def _no_setup_in_flight() -> bool:
    with bedrock_kb._client_setups_lock:
        return not bedrock_kb._client_setups


def _setup_of(profile: str, region: str):
    with bedrock_kb._client_setups_lock:
        return bedrock_kb._client_setups[(profile, region)]


def _in_thread(target, name: str) -> threading.Thread:
    thread = threading.Thread(target=target, name=name)
    thread.start()
    return thread


def test_a_stalled_helper_frees_the_worker_and_fails_searches_once_a_budget_old(
    monkeypatch, clock, waits, caplog
):
    helper = _Helper()
    probes: list[str] = []
    budget = bedrock_kb.REMOTE_SEARCH_TIMEOUT_SECS
    first_deadline = clock.now + budget

    def consent(profile, region, timeout=None):
        probes.append(profile)
        # The probe answers just before the deadline, so the client setup
        # gets the last moment of the budget and the hung helper outlives it.
        clock.now = first_deadline - 0.001
        return True

    monkeypatch.setattr(bedrock_kb, "_consent_allows", consent)
    monkeypatch.setattr(bedrock_kb, "_get_client", helper)
    connector = bedrock_kb.BedrockKBConnector()
    waits.spend.add(threading.current_thread().name)
    try:
        with caplog.at_level(logging.WARNING, logger=bedrock_kb.logger.name):
            with pytest.raises(RuntimeError, match="did not finish within the search budget"):
                _search(connector, _source("s1", "team"), first_deadline)
        waits.spend.clear()
        # The search returned at its deadline with the helper still blocked,
        # and its outcome is recorded now, not when the helper exits.
        assert helper.entered.wait(default_timeout())
        assert not helper.release.is_set()
        assert clock.now == pytest.approx(first_deadline)
        assert bedrock_kb.last_searches()["s1"]["outcome"] == "error"
        assert "AWS credential resolution for profile team" in caplog.text

        # Once the setup has run a whole search budget, a later search for the
        # target fails open before the consent probe and before any client
        # setup: neither runs the helper.
        caplog.clear()
        clock.now = _setup_of("team", "us-east-1").started + budget
        with caplog.at_level(logging.WARNING, logger=bedrock_kb.logger.name):
            with pytest.raises(RuntimeError, match="has run longer than a search budget"):
                _search(connector, _source("s2", "team"), clock.now + budget)
        assert probes == ["team"]
        assert helper.calls == ["team"]
        assert bedrock_kb.last_searches()["s2"]["outcome"] == "error"
        assert "AWS credential resolution for profile team" in caplog.text

        # A healthy profile is not held behind the stalled one.
        monkeypatch.setattr(bedrock_kb, "_consent_allows", lambda p, r, timeout=None: True)
        results = _search(connector, _source("s3", "other"), clock.now + budget)
        assert [r["content"] for r in results] == ["hit"]
        assert bedrock_kb.last_searches()["s3"]["outcome"] == "ok"
        # Nor is the same profile in another region, which has its own setup.
        results = _search(connector, _source("s4", "team", "us-west-2"), clock.now + budget)
        assert [r["content"] for r in results] == ["hit"]
    finally:
        helper.release.set()
        wait_until(_no_setup_in_flight)
    # Once the helper returns, the profile is searched again.
    results = _search(connector, _source("s2", "team"), clock.now + budget)
    assert [r["content"] for r in results] == ["hit"]
    assert helper.calls == ["team", "other", "team", "team"]


def test_an_overlapping_search_shares_a_slow_but_healthy_setup(monkeypatch, clock, waits):
    helper = _Helper()
    probes: list[str] = []

    def consent(profile, region, timeout=None):
        probes.append(profile)
        return True

    monkeypatch.setattr(bedrock_kb, "_consent_allows", consent)
    monkeypatch.setattr(bedrock_kb, "_get_client", helper)
    connector = bedrock_kb.BedrockKBConnector()
    deadline = clock.now + bedrock_kb.REMOTE_SEARCH_TIMEOUT_SECS
    outcomes: dict[str, list] = {"first": [], "second": []}

    def search(name: str, sid: str):
        def run() -> None:
            found = _search(connector, _source(sid, "team"), deadline)
            outcomes[name].extend(r["content"] for r in found)

        return run

    threads = [_in_thread(search("first", "s1"), "first")]
    try:
        assert helper.entered.wait(default_timeout())
        # A search whose own budget is gone gets no answer, not a refusal.
        spent = bedrock_kb._setup_in_flight("us-east-1", "team", clock.now)
        assert spent is bedrock_kb._BUDGET_SPENT
        threads.append(_in_thread(search("second", "s2"), "second"))
        assert waits.parked("second").wait(default_timeout())
        # Parked before its consent probe, which would run the same helper.
        assert probes == ["team"]
    finally:
        helper.release.set()
        for thread in threads:
            thread.join(default_timeout())
    # The setup finished inside the budget, so neither search was turned away,
    # and the second ran its own consent probe but shared the first's setup.
    assert outcomes == {"first": ["hit"], "second": ["hit"]}
    assert probes == ["team", "team"]
    assert helper.calls == ["team"]
    assert bedrock_kb.last_searches()["s2"]["outcome"] == "ok"


def test_a_failed_setup_under_a_budget_raises_as_before(monkeypatch, clock, waits):
    def no_credentials(region, profile):
        raise RuntimeError("no AWS credentials resolve for profile team")

    monkeypatch.setattr(bedrock_kb, "_consent_allows", lambda p, r, timeout=None: True)
    monkeypatch.setattr(bedrock_kb, "_get_client", no_credentials)
    with pytest.raises(RuntimeError, match="no AWS credentials resolve"):
        _search(
            bedrock_kb.BedrockKBConnector(),
            _source("s1", "team"),
            clock.now + bedrock_kb.REMOTE_SEARCH_TIMEOUT_SECS,
        )
    assert bedrock_kb.last_searches()["s1"]["outcome"] == "error"
    assert _no_setup_in_flight()


def test_a_setup_started_late_in_one_budget_serves_searches_that_join_it(monkeypatch, clock, waits):
    """A slow but healthy setup that started late in search A's budget: B,
    whose own deadline covers the rest of it, gets results, and C, arriving
    while the setup is still within one budget of its start, is not refused."""
    budget = bedrock_kb.REMOTE_SEARCH_TIMEOUT_SECS
    start = clock.now
    helper = _Helper()
    probes: list[str] = []

    def consent(profile, region, timeout=None):
        probes.append(profile)
        if len(probes) == 1:
            # A's consent probe spends most of A's budget.
            clock.now = start + 0.8 * budget
        return True

    monkeypatch.setattr(bedrock_kb, "_consent_allows", consent)
    monkeypatch.setattr(bedrock_kb, "_get_client", helper)
    connector = bedrock_kb.BedrockKBConnector()
    outcomes: dict[str, list] = {"A": [], "B": [], "C": []}
    errors: dict[str, str] = {}

    def search(name: str, deadline: float):
        def run() -> None:
            try:
                found = _search(connector, _source(name, "team"), deadline)
                outcomes[name].extend(r["content"] for r in found)
            except RuntimeError as e:
                errors[name] = str(e)

        return run

    threads = [_in_thread(search("A", start + budget), "A")]
    try:
        assert helper.entered.wait(default_timeout())
        # A parks before the clock passes its deadline.
        assert waits.parked("A").wait(default_timeout())
        assert _setup_of("team", "us-east-1").started == start + 0.8 * budget
        for name, arrives in (("B", 0.9), ("C", 1.2)):
            clock.now = start + arrives * budget
            threads.append(_in_thread(search(name, clock.now + budget), name))
            assert waits.parked(name).wait(default_timeout())
    finally:
        helper.release.set()
        for thread in threads:
            thread.join(default_timeout())
    assert outcomes["B"] == ["hit"] and outcomes["C"] == ["hit"]
    assert "B" not in errors and "C" not in errors
    assert bedrock_kb.last_searches()["B"]["outcome"] == "ok"
    assert bedrock_kb.last_searches()["C"]["outcome"] == "ok"
    # One setup served every search; each ran its own consent probe.
    assert helper.calls == ["team"]
    assert probes == ["team", "team", "team"]


def test_a_setup_thread_that_cannot_start_frees_the_target(monkeypatch, clock, waits):
    class _NoThread:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    helper = _Helper()
    monkeypatch.setattr(bedrock_kb, "_get_client", helper)
    deadline = clock.now + bedrock_kb.REMOTE_SEARCH_TIMEOUT_SECS
    with monkeypatch.context() as m:
        m.setattr(bedrock_kb, "threading", SimpleNamespace(Thread=_NoThread, Event=threading.Event))
        with pytest.raises(RuntimeError, match="can't start new thread"):
            bedrock_kb._get_client_by("us-west-2", "team", deadline)
    assert _no_setup_in_flight()
    # The target is not refused afterwards.
    assert bedrock_kb._get_client_by("us-west-2", "team", deadline) == (helper.client, None)


def test_searches_sharing_a_failed_setup_each_raise_their_own_copy():
    error = RuntimeError("no AWS credentials resolve for profile team")
    outcome = {"error": error}
    raised = []
    for _ in range(2):
        with pytest.raises(RuntimeError, match="no AWS credentials resolve") as info:
            bedrock_kb._client_from(outcome)
        raised.append(info.value)
    assert raised[0] is not raised[1]
    assert all(each is not error for each in raised)


def test_a_setup_started_by_a_longer_bounded_search_is_stalled_only_after_its_budget(
    monkeypatch, clock, waits, store, pool
):
    """A bounded search with a budget longer than the default starts the
    setup: its own ``timeout``, not what is left of it, sets the stall limit,
    so a search arriving after the default has passed is not refused, and one
    is refused at once only after the setup has run that whole budget."""
    default = bedrock_kb.REMOTE_SEARCH_TIMEOUT_SECS
    budget = 2 * default
    _add_source(store)
    helper = _Helper()
    probes: list[str] = []

    def consent(profile, region, timeout=None):
        probes.append(profile)
        # The probe spends more than the budget's surplus over the default,
        # so what is left of it at client setup is under the default.
        clock.now += budget - 0.5 * default
        return True

    monkeypatch.setattr(bedrock_kb, "_consent_allows", consent)
    monkeypatch.setattr(bedrock_kb, "_get_client", helper)
    out: list = []
    caller = _in_thread(lambda: out.extend(_bounded(store, budget)), "owner-caller")
    try:
        assert helper.entered.wait(default_timeout())
        # The owner's pool thread parks on the setup before the clock moves
        # past its deadline, so it is not turned away first.
        assert waits.parked("kb-pool_0").wait(default_timeout())
        setup = _setup_of("team", "us-east-1")
        assert setup.stall_after == budget
        # After the default, a search with a short budget of its own is not
        # refused: its budget runs out first, which is a spent budget.
        here = threading.current_thread().name
        waits.spend.add(here)
        clock.now = setup.started + 1.5 * default
        spent = bedrock_kb._setup_in_flight("us-east-1", "team", clock.now + 1.0)
        assert spent is bedrock_kb._BUDGET_SPENT
        waits.spend.discard(here)
        # Once the setup has run the whole longer budget, it is refused at once.
        clock.now = setup.started + budget
        with pytest.raises(RuntimeError, match="has run longer than a search budget"):
            bedrock_kb._setup_in_flight("us-east-1", "team", clock.now + 1.0)
    finally:
        # Back inside the bounded search's budget, then let the helper return.
        clock.now = _setup_of("team", "us-east-1").started
        helper.release.set()
        caller.join(default_timeout())
    assert [r["content"] for r in out] == ["hit"]
    assert probes == ["team"]
    # The pool thread does not keep that search's budget for the next one.
    assert pool.submit(bedrock_kb._search_budget.get).result(default_timeout()) is None


def test_a_longer_bounded_search_joining_after_the_default_gets_the_shared_result(
    monkeypatch, clock, waits, store, pool
):
    """A default-budget search starts a slow but healthy setup; a bounded
    search with a 30 s budget joins it after the 5 s mark and gets its result."""
    default = bedrock_kb.REMOTE_SEARCH_TIMEOUT_SECS
    _add_source(store)
    helper = _Helper()
    probes: list[str] = []

    def consent(profile, region, timeout=None):
        probes.append(profile)
        return True

    monkeypatch.setattr(bedrock_kb, "_consent_allows", consent)
    monkeypatch.setattr(bedrock_kb, "_get_client", helper)
    connector = bedrock_kb.BedrockKBConnector()
    start = clock.now
    threads = [_in_thread(lambda: _search(connector, _source("A", "team"), start + default), "A")]
    joined: list = []
    try:
        assert helper.entered.wait(default_timeout())
        # A parks before the clock passes its deadline.
        assert waits.parked("A").wait(default_timeout())
        setup = _setup_of("team", "us-east-1")
        assert setup.stall_after == default
        clock.now = setup.started + 1.2 * default
        threads.append(_in_thread(lambda: joined.extend(_bounded(store, 6 * default)), "B-caller"))
        # The bounded search's pool thread parks on the shared setup, before
        # its consent probe, instead of being refused.
        assert waits.parked("kb-pool_0").wait(default_timeout())
        assert probes == ["team"]
    finally:
        helper.release.set()
        for thread in threads:
            thread.join(default_timeout())
    assert [r["content"] for r in joined] == ["hit"]
    assert helper.calls == ["team"]
    assert probes == ["team", "team"]


def test_the_next_search_after_a_stall_fails_open_at_the_stall_limit(
    monkeypatch, clock, waits, caplog
):
    """The search after the one that started a hung setup joins it and fails
    open once the setup has run one budget, before its own deadline, and
    before its consent probe runs the helper again."""
    budget = bedrock_kb.REMOTE_SEARCH_TIMEOUT_SECS
    start = clock.now
    helper = _Helper()
    probes: list[str] = []

    def consent(profile, region, timeout=None):
        probes.append(profile)
        # The first search's probe spends part of its budget before the setup starts.
        clock.now += 0.3 * budget
        return True

    monkeypatch.setattr(bedrock_kb, "_consent_allows", consent)
    monkeypatch.setattr(bedrock_kb, "_get_client", helper)
    connector = bedrock_kb.BedrockKBConnector()
    waits.spend.add(threading.current_thread().name)
    try:
        with pytest.raises(RuntimeError, match="did not finish within the search budget"):
            _search(connector, _source("s1", "team"), start + budget)
        assert helper.entered.wait(default_timeout())
        assert clock.now == pytest.approx(start + budget)
        stalled_at = _setup_of("team", "us-east-1").started + budget
        assert stalled_at == pytest.approx(start + 1.3 * budget)
        second_deadline = clock.now + budget
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger=bedrock_kb.logger.name):
            with pytest.raises(RuntimeError, match="has run longer than a search budget"):
                _search(connector, _source("s2", "team"), second_deadline)
        # It stopped waiting at the stall limit, not at its own deadline.
        assert clock.now == pytest.approx(stalled_at)
        assert clock.now < second_deadline
        assert probes == ["team"]
        assert helper.calls == ["team"]
        assert bedrock_kb.last_searches()["s2"]["outcome"] == "error"
        assert "AWS credential resolution for profile team" in caplog.text
    finally:
        waits.spend.clear()
        helper.release.set()
        wait_until(_no_setup_in_flight)


def test_a_joiner_waits_only_to_the_stall_limit_and_takes_a_setup_finished_by_then(
    monkeypatch, clock, waits
):
    """A search joining a slow setup asks to wait only until the setup's stall
    limit, which is before its own deadline, and still takes the result of a
    setup that finishes in that time."""
    budget = bedrock_kb.REMOTE_SEARCH_TIMEOUT_SECS
    start = clock.now
    helper = _Helper()
    probes: list[str] = []

    def consent(profile, region, timeout=None):
        probes.append(profile)
        if len(probes) == 1:
            clock.now = start + 0.5 * budget
        return True

    monkeypatch.setattr(bedrock_kb, "_consent_allows", consent)
    monkeypatch.setattr(bedrock_kb, "_get_client", helper)
    connector = bedrock_kb.BedrockKBConnector()
    outcomes: dict[str, list] = {"A": [], "B": []}

    def search(name: str, deadline: float):
        def run() -> None:
            found = _search(connector, _source(name, "team"), deadline)
            outcomes[name].extend(r["content"] for r in found)

        return run

    threads = [_in_thread(search("A", start + budget), "A")]
    try:
        assert helper.entered.wait(default_timeout())
        assert waits.parked("A").wait(default_timeout())
        stalled_at = _setup_of("team", "us-east-1").started + budget
        clock.now = start + 0.9 * budget
        threads.append(_in_thread(search("B", clock.now + budget), "B"))
        assert waits.parked("B").wait(default_timeout())
        assert waits.timeouts["B"] == pytest.approx(stalled_at - clock.now)
        assert stalled_at < start + 1.9 * budget
    finally:
        helper.release.set()
        for thread in threads:
            thread.join(default_timeout())
    assert outcomes == {"A": ["hit"], "B": ["hit"]}
    assert bedrock_kb.last_searches()["B"]["outcome"] == "ok"
    assert helper.calls == ["team"]
