"""A stalled credential helper holds at most one search worker per profile.

Credential resolution runs the profile's ``credential_process`` helper with
no time limit, before any boto timeout exists. These tests stand a blocking
``get_credentials`` in for that helper, held on an event, so nothing sleeps.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from test_bedrock_kb_connector import _add_source

from kiro_crew.knowledge.connectors import bedrock_kb
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_FROZEN = SimpleNamespace(access_key="AKIAFAKE", secret_key="sk", token=None)


class _StalledSession:
    """``get_credentials`` blocks until released, like a hung helper."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self.expired = False

    def get_credentials(self):
        self.entered.set()
        if not self.release.wait(60):
            # Never a release: the outcome lists, or ``expired``, fail the test.
            self.expired = True
            raise AssertionError("stalled helper was never released")
        return None  # the helper exited without credentials


def _healthy_session():
    creds = SimpleNamespace(get_frozen_credentials=lambda: _FROZEN)
    return SimpleNamespace(get_credentials=lambda: creds)


def _resolve_in_thread(session, profile: str, out: list) -> threading.Thread:
    def resolve() -> None:
        try:
            out.append(bedrock_kb._frozen_credentials(session, profile))
        except RuntimeError as e:
            out.append(str(e))

    worker = threading.Thread(target=resolve)
    worker.start()
    return worker


@pytest.fixture()
def store():
    # The same table as the connector tests' store, readable from pool threads.
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT, source_type TEXT, "
        "uri TEXT, properties TEXT)"
    )
    yield SimpleNamespace(db=conn)
    conn.close()


def test_a_resolution_past_the_grace_refuses_the_next_at_once(monkeypatch, caplog):
    monkeypatch.setattr(bedrock_kb, "_CREDENTIAL_GRACE_SECS", 0.0)
    stalled = _StalledSession()
    outcomes: list = []
    worker = _resolve_in_thread(stalled, "slow", outcomes)
    try:
        assert stalled.entered.wait(5)
        with caplog.at_level(logging.WARNING, logger=bedrock_kb.logger.name):
            with pytest.raises(RuntimeError, match="credential resolution for profile slow"):
                bedrock_kb._frozen_credentials(_healthy_session(), "slow")
        assert "credential resolution for profile slow" in caplog.text
        # Another profile is not held behind the stalled one.
        assert bedrock_kb._frozen_credentials(_healthy_session(), "other") is _FROZEN
    finally:
        stalled.release.set()
        worker.join(5)
    assert outcomes == ["no AWS credentials resolve for profile slow"]
    # The helper exited: the profile resolves again.
    assert bedrock_kb._frozen_credentials(_healthy_session(), "slow") is _FROZEN


def test_an_overlapping_resolution_inside_the_grace_waits_and_resolves(monkeypatch):
    monkeypatch.setattr(bedrock_kb, "_CREDENTIAL_GRACE_SECS", FALLBACK_TIMEOUT_SECS)
    first = _StalledSession()
    first_out: list = []
    second_out: list = []
    first_worker = _resolve_in_thread(first, "team", first_out)
    second_worker = None
    try:
        assert first.entered.wait(5)
        # Signal when the second caller parks on the first resolution's event.
        in_flight = bedrock_kb._resolving_profiles["team"][1]
        parked = threading.Event()
        real_wait = in_flight.wait

        def signalling_wait(timeout=None):
            parked.set()
            return real_wait(timeout)

        in_flight.wait = signalling_wait
        second_worker = _resolve_in_thread(_healthy_session(), "team", second_out)
        assert parked.wait(5)
        assert second_out == []
    finally:
        first.release.set()
        first_worker.join(5)
        if second_worker is not None:
            second_worker.join(5)
    # The second caller was not refused: it resolved once the first finished.
    assert second_out == [_FROZEN]
    assert first_out == ["no AWS credentials resolve for profile team"]


def test_bounded_search_behind_a_stalled_helper_fails_open_with_an_error(
    monkeypatch, store, caplog
):
    _add_source(store, sid="src1", kb_ids="KBAAA11111")
    stalled = _StalledSession()
    fake_boto3 = SimpleNamespace(session=SimpleNamespace(Session=lambda profile_name=None: stalled))
    monkeypatch.setattr(bedrock_kb, "boto3", fake_boto3)
    monkeypatch.setattr(bedrock_kb, "_BotoConfig", lambda **kwargs: kwargs)
    consent_probes: list = []

    def consent_allows(profile, region, timeout=None):
        # The real probe runs the same helper, so the stalled one must not reach it.
        consent_probes.append(profile)
        return True

    monkeypatch.setattr(bedrock_kb, "_consent_allows", consent_allows)
    monkeypatch.setattr(bedrock_kb, "_CREDENTIAL_GRACE_SECS", 0.0)
    monkeypatch.setattr(bedrock_kb, "_last_searches", {})
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bedrock-kb-test")
    monkeypatch.setattr(bedrock_kb, "_search_pool", pool)
    monkeypatch.setattr(bedrock_kb, "_search_slots", threading.BoundedSemaphore(3))
    first = threading.Thread(
        target=bedrock_kb.search_remote_sources_bounded,
        args=(store, "q", 3, None, FALLBACK_TIMEOUT_SECS),
    )
    first.start()
    try:
        # The first search's worker is inside the hung helper.
        assert stalled.entered.wait(5)
        # The next one is refused before it reaches the helper: it records an
        # error and names the cause, where a blocked worker would record
        # nothing until the helper exited.
        with caplog.at_level(logging.WARNING, logger=bedrock_kb.logger.name):
            assert (
                bedrock_kb.search_remote_sources_bounded(
                    store, "q", 3, timeout=FALLBACK_TIMEOUT_SECS
                )
                == []
            )
        assert bedrock_kb.last_searches()["src1"]["outcome"] == "error"
        assert "credential resolution for profile team" in caplog.text
        assert consent_probes == ["team"]
        assert not stalled.release.is_set() and not stalled.expired
    finally:
        stalled.release.set()
        first.join(10)
        pool.shutdown(wait=True)
