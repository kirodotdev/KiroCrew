"""The wake rate file's parse memo with the runtime fabric on (``ledger_wake_fabric``).

A charge does not re-parse the file its own write just put there, a replace by
another writer is read, and a refused read never turns into a rewrite that drops an
entry. Split from ``test_probe_work_ledger.py``, whose constants and data-home
fixture these tests share.
"""

from __future__ import annotations

import json
import os

import pytest
from test_probe_work_ledger import _isolated_home  # noqa: F401 -- autouse, per test
from test_probe_work_ledger import CONDUCTOR, ITEM, OTHER_ITEM
from windows_sim import read_sharing_violation

from kiro_crew import atomic_write
from kiro_crew import ledger_wake as lw
from kiro_crew import ledger_wake_fabric


@pytest.mark.usefixtures("runtime_fabric_on")
class TestRateFileParsedOncePerWrite:
    """A charge does not re-parse the file its own write just put there: the runtime
    fabric's parse memo (``ledger_wake_fabric``), on only."""

    @staticmethod
    def _counting_loads(monkeypatch):
        calls = []
        real = lw.json.loads

        def loads(text, *args, **kwargs):
            calls.append(len(text))
            return real(text, *args, **kwargs)

        monkeypatch.setattr(lw.json, "loads", loads)
        return calls

    @staticmethod
    def _spend(item, token, at):
        # The probe's own order for one wake (``WorkLedgerProbe._spend``).
        assert not lw.already_woke(CONDUCTOR, item, token, watcher="w")
        assert lw.within_rate_limit(CONDUCTOR, item, now=at)
        assert lw.note_wake(CONDUCTOR, item, token=token, watcher="w", now=at)

    def test_k_spends_parse_the_file_no_more_than_once(self, monkeypatch):
        for index in range(20):
            lw.note_wake(CONDUCTOR, f"it_{index:08x}", token="seed", watcher="w", now=1000.0)
        calls = self._counting_loads(monkeypatch)
        for index in range(10):
            self._spend(f"it_{index:08x}", f"tok-{index}", 1000.0 + index)
        assert len(calls) <= 1
        for index in range(10):
            assert lw.already_woke(CONDUCTOR, f"it_{index:08x}", f"tok-{index}", watcher="w")

    def test_a_replace_by_another_writer_is_read(self, monkeypatch):
        lw.note_wake(CONDUCTOR, ITEM, token="mine", watcher="w", now=1000.0)
        path = lw._rate_path(CONDUCTOR)
        other = path.with_name("other-writer.tmp")
        other.write_text(
            '{"%s": {"wakes": [1000.0], "seen": {"w": ["theirs"]}}}' % ITEM, encoding="utf-8"
        )
        os.replace(other, path)  # rename-ok: stands in for another process writing the file
        assert lw.already_woke(CONDUCTOR, ITEM, "theirs", watcher="w")
        assert not lw.already_woke(CONDUCTOR, ITEM, "mine", watcher="w")
        assert lw.note_wake(CONDUCTOR, OTHER_ITEM, token="next", watcher="w", now=1001.0)
        assert lw.already_woke(CONDUCTOR, ITEM, "theirs", watcher="w")

    def test_a_failed_write_stores_nothing(self, monkeypatch):
        lw.note_wake(CONDUCTOR, ITEM, token="first", watcher="w", now=1000.0)

        def refuse(src, dst):
            raise OSError("no space")

        monkeypatch.setattr(lw, "replace_with_retry", refuse)
        assert lw.note_wake(CONDUCTOR, ITEM, token="lost", watcher="w", now=1001.0) is False
        assert not lw.already_woke(CONDUCTOR, ITEM, "lost", watcher="w")
        assert lw.already_woke(CONDUCTOR, ITEM, "first", watcher="w")

    def test_an_unreadable_file_another_writer_replaced_is_not_written_over(self, monkeypatch):
        """The memo misses on another writer's file; a refused read then refuses the charge."""
        lw.note_wake(CONDUCTOR, ITEM, token="mine", watcher="w", now=1000.0)
        path = lw._rate_path(CONDUCTOR)
        other = path.with_name("other-writer.tmp")
        other.write_text('{"%s": {"wakes": [1000.0], "seen": {}}}' % ITEM, encoding="utf-8")
        os.replace(other, path)  # rename-ok: stands in for another process writing the file
        before = path.read_bytes()
        monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
        with read_sharing_violation(match=str(path), times=10_000):
            assert lw.note_wake(CONDUCTOR, OTHER_ITEM, now=1001.0) is False
        assert path.read_bytes() == before

    def test_a_memo_hit_under_a_refused_read_keeps_every_entry(self, monkeypatch):
        """The file is the one the memo stamped, so the charge rewrites its own content."""
        lw.note_wake(CONDUCTOR, ITEM, token="tok-a", watcher="w", now=1000.0)
        path = lw._rate_path(CONDUCTOR)
        before = json.loads(path.read_bytes())
        monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
        with read_sharing_violation(match=str(path), times=10_000):
            assert lw.note_wake(CONDUCTOR, OTHER_ITEM, now=1001.0) is True
        after = json.loads(path.read_bytes())
        assert {k: v for k, v in after.items() if k != OTHER_ITEM} == before
        assert OTHER_ITEM in after

    def test_a_lenient_read_under_a_refusal_does_not_seed_the_memo(self, monkeypatch):
        """A read that found nothing it could parse is not kept, so the charge reads strict."""
        lw.note_wake(CONDUCTOR, ITEM, token="mine", watcher="w", now=1000.0)
        path = lw._rate_path(CONDUCTOR)
        other = path.with_name("other-writer.tmp")
        other.write_text('{"%s": {"wakes": [1000.0], "seen": {}}}' % ITEM, encoding="utf-8")
        os.replace(other, path)  # rename-ok: stands in for another process writing the file
        before = path.read_bytes()
        monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
        with read_sharing_violation(match=str(path), times=10_000):
            assert lw.within_rate_limit(CONDUCTOR, OTHER_ITEM, now=1001.0)
            assert lw.note_wake(CONDUCTOR, OTHER_ITEM, now=1001.0) is False
        assert path.read_bytes() == before

    def test_a_charge_never_changes_the_shared_map(self):
        lw.note_wake(CONDUCTOR, ITEM, token="first", watcher="w", now=1000.0)
        shared = ledger_wake_fabric.read_rate_shared(CONDUCTOR)
        before = json.dumps(shared, sort_keys=True)
        lw.note_wake(CONDUCTOR, ITEM, token="second", watcher="w", now=1001.0)
        assert json.dumps(shared, sort_keys=True) == before
