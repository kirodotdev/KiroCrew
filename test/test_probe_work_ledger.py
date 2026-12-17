"""The work-ledger wake gate's decision layer.

Phase 3 of ``rfc-conductor-work-ledger``. These are the exit criteria that live
in the decision layer rather than in the probe: which events wake, which only
advance the revision, that the revision is stable across a re-read of an
unchanged ledger, and the rate limit and kill switch.

Everything here runs without a gateway, which is the point of keeping the policy
out of the probe: a probe defect cannot look like a policy defect.
"""

from __future__ import annotations

import functools
import json
import os

import pytest
from windows_sim import read_sharing_violation, read_text_sharing_violation

from kiro_crew import atomic_write
from kiro_crew import ledger_wake as lw
from kiro_crew import ledger_wake_fabric
from kiro_crew import session_ledger as sl
from kiro_crew import work_ledger

CONDUCTOR = "chat-conductor"
ITEM = "it_abcd1234"
OTHER_ITEM = "it_beef5678"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Own data home per test, so no rate file outlives its own test."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))


class TestActionableEvents:
    """Exit criteria 2, 3 and 4: what wakes, what only advances the revision."""

    @pytest.mark.parametrize("status", sorted(lw.WAKE_STATUSES))
    def test_a_worker_report_with_a_waking_status_wakes(self, status):
        assert lw.is_actionable_event("report", status, remote_dispatch=True)

    def test_a_reply_wakes_only_under_the_remote_dispatch_preview(self):
        """Off (the default) the gate's wake set is the one from before ``reply``."""
        assert lw.is_actionable_event("report", "reply", remote_dispatch=True)
        assert not lw.is_actionable_event("report", "reply")
        for status in ("done", "blocked", "question"):
            assert lw.is_actionable_event("report", status)

    def test_a_progress_report_does_not_wake(self):
        """It advances the revision instead, so chatter stays free."""
        assert not lw.is_actionable_event("report", "progress")

    @pytest.mark.parametrize("kind", ["create", "bind", "decision", "verdict", "close", "ask"])
    def test_the_conductors_own_writes_never_wake_it(self, kind):
        """A gate woken by its owner's writes never sleeps.

        ``verdict`` matters most: it carries a status-shaped field, so a check on
        the status alone would wake the conductor on every ruling it made.
        """
        assert not lw.is_actionable_event(kind, "done")

    def test_every_conductor_action_kind_is_covered(self):
        """Guards the test above from drifting from the store's own vocabulary."""
        worker_owned = lw.WORKER_EVENT_KINDS
        # ``steer`` is the person's word (a Crew Mode side-panel steer); it reaches
        # the worker directly and wakes no conductor through this gate.
        assert work_ledger.EVENT_KINDS - worker_owned == {
            "create",
            "bind",
            "decision",
            "verdict",
            "close",
            "steer",
            "retire",
            "destroy",
            "ask",
            "release",
        }
        assert not lw.is_actionable_event("steer", "done")
        # ``retire`` is written during the conductor's own read, which shows it.
        assert not lw.is_actionable_event("retire", "done")
        # ``release`` (a deleted worker's item left unbound) arms no new wake: the
        # conductor reads the unbound item on its next patrol.
        assert not lw.is_actionable_event("release", "done")

    def test_the_waking_set_is_a_subset_of_the_stores_worker_statuses(self):
        """A status the store refuses could never reach the gate."""
        assert lw.WAKE_STATUSES <= work_ledger.WORKER_STATUSES

    def test_request_is_absent_until_the_store_has_it(self):
        """Phase 5's status is not on this base, so the set must not name it.

        This fails the day ``request`` is added, which is the reminder to add it
        here in the same change rather than leaving the two to disagree.
        """
        assert ("request" in lw.WAKE_STATUSES) == ("request" in work_ledger.WORKER_STATUSES)

    def test_an_unknown_kind_or_status_does_not_wake(self):
        assert not lw.is_actionable_event("", "")
        assert not lw.is_actionable_event("report", None)
        assert not lw.is_actionable_event("report", "nonsense")

    def test_surrounding_whitespace_does_not_change_the_verdict(self):
        assert lw.is_actionable_event("  report  ", "  done  ")


class TestRevision:
    """Exit criterion 1: an unchanged ledger must read as the same revision."""

    def test_a_re_read_of_an_unchanged_ledger_is_the_same_revision(self):
        ids = {ITEM: "ev-1", OTHER_ITEM: "ev-9"}
        assert lw.revision(ids) == lw.revision(dict(reversed(list(ids.items()))))

    def test_a_new_event_changes_the_revision(self):
        assert lw.revision({ITEM: "ev-1"}) != lw.revision({ITEM: "ev-2"})

    def test_a_new_item_changes_the_revision(self):
        assert lw.revision({ITEM: "ev-1"}) != lw.revision({ITEM: "ev-1", OTHER_ITEM: "ev-1"})

    def test_no_items_is_an_empty_token_not_a_digest(self):
        """Empty disables epoch resets; a digest would assert a revision of nothing."""
        assert lw.revision({}) == ""

    def test_the_token_carries_no_clock(self):
        """A wall clock would make every tick a new revision and defeat the dedupe."""
        import time

        first = lw.revision({ITEM: "ev-1"})
        time.sleep(0.01)
        assert lw.revision({ITEM: "ev-1"}) == first


class TestRateLimit:
    """A runaway worker cannot spend its conductor's whole turn budget."""

    def test_a_fresh_item_is_within_the_limit(self):
        assert lw.within_rate_limit(CONDUCTOR, ITEM, now=1000.0)

    def test_asking_does_not_spend_the_budget(self):
        for _ in range(lw.MAX_WAKES_PER_ITEM_PER_HOUR + 5):
            assert lw.within_rate_limit(CONDUCTOR, ITEM, now=1000.0)

    def test_the_budget_runs_out(self):
        for _ in range(lw.MAX_WAKES_PER_ITEM_PER_HOUR):
            lw.note_wake(CONDUCTOR, ITEM, now=1000.0)
        assert not lw.within_rate_limit(CONDUCTOR, ITEM, now=1000.0)

    def test_the_window_slides_rather_than_muting_the_item(self):
        for _ in range(lw.MAX_WAKES_PER_ITEM_PER_HOUR):
            lw.note_wake(CONDUCTOR, ITEM, now=1000.0)
        assert lw.within_rate_limit(CONDUCTOR, ITEM, now=1000.0 + lw._RATE_WINDOW_SECS)

    def test_no_hour_anywhere_holds_more_than_the_budget(self):
        """The property a start-of-window marker plus a tally does not have.

        A marker resets its tally on expiry, which caps each hour-long block from the
        marker independently rather than every hour. Spending half the allowance early
        and half later, then asking once the early half has aged out, separates the two
        shapes: the marker form has reset and offers the WHOLE budget again, while the
        hour ending at that moment already holds the later half.
        """
        half = lw.MAX_WAKES_PER_ITEM_PER_HOUR // 2
        for _ in range(half):
            lw.note_wake(CONDUCTOR, ITEM, now=1000.0)
        for _ in range(lw.MAX_WAKES_PER_ITEM_PER_HOUR - half):
            lw.note_wake(CONDUCTOR, ITEM, now=2000.0)
        assert not lw.within_rate_limit(CONDUCTOR, ITEM, now=2000.0)
        # One second past the first group's window. Those have aged out; the second
        # group has not, so exactly the aged-out count may be spent again.
        after = 1000.0 + lw._RATE_WINDOW_SECS + 1.0
        for index in range(half):
            assert lw.within_rate_limit(CONDUCTOR, ITEM, now=after), index
            lw.note_wake(CONDUCTOR, ITEM, now=after)
        assert not lw.within_rate_limit(CONDUCTOR, ITEM, now=after)

    def test_items_have_separate_budgets(self):
        for _ in range(lw.MAX_WAKES_PER_ITEM_PER_HOUR):
            lw.note_wake(CONDUCTOR, ITEM, now=1000.0)
        assert not lw.within_rate_limit(CONDUCTOR, ITEM, now=1000.0)
        assert lw.within_rate_limit(CONDUCTOR, OTHER_ITEM, now=1000.0)

    def test_a_damaged_rate_file_does_not_refuse_a_wake(self):
        """Fail toward spending: a wrongly-quiet tick is silence, which is worse."""
        lw.note_wake(CONDUCTOR, ITEM, now=1000.0)
        lw._rate_path(CONDUCTOR).write_text("[]", encoding="utf-8")
        assert lw.within_rate_limit(CONDUCTOR, ITEM, now=1000.0)

    def test_a_rate_file_that_cannot_be_read_is_not_written_over(self, monkeypatch):
        """A refused read is not an empty map: a rewrite from one drops every other item."""
        lw.note_wake(CONDUCTOR, ITEM, token="tok-a", now=1000.0)
        path = lw._rate_path(CONDUCTOR)
        before = path.read_bytes()
        monkeypatch.setattr(atomic_write, "_REPLACE_BACKOFF_SECONDS", 0)
        # Held open by another program for longer than the read retry waits.
        with (
            read_sharing_violation(match=str(path), times=10_000),
            read_text_sharing_violation(match=str(path), times=10_000),
        ):
            assert lw.note_wake(CONDUCTOR, OTHER_ITEM, now=1001.0) is False
            assert lw.forget_items(CONDUCTOR, [ITEM]) is False
        assert path.read_bytes() == before
        # Once the hold ends, the charge lands beside the other item's.
        assert lw.note_wake(CONDUCTOR, OTHER_ITEM, now=1001.0) is True
        assert lw.already_woke(CONDUCTOR, ITEM, "tok-a")
        assert set(lw._read_rate(CONDUCTOR)) == {ITEM, OTHER_ITEM}

    def test_the_budget_lives_in_watch_state_not_in_fenced_control_state(self):
        """Disposable state must not sit where deletion is deliberately prevented.

        ``control_dir`` is fence-inherited and every purge and sweep skips it by
        design, so a counter placed there is protected from the cleanup it wants.
        Nothing sweeps the watch directory today either, so this asserts WHERE the
        file lives, not that anything collects it: what changes is that deletion
        becomes permitted rather than prevented.
        """
        from kiro_crew import irq

        lw.note_wake(CONDUCTOR, ITEM, now=1000.0)
        path = lw._rate_path(CONDUCTOR)
        assert path.is_file()
        assert irq._state_dir() in path.parents
        assert not sl.control_dir(CONDUCTOR).exists()

    def test_a_read_creates_no_directory(self):
        assert lw.within_rate_limit(CONDUCTOR, ITEM, now=1000.0)
        assert not sl.control_dir(CONDUCTOR).exists()
        assert not lw._rate_path(CONDUCTOR).parent.exists()

    def test_an_unusable_stored_number_cannot_wedge_the_window(self):
        """``float()`` has three failure shapes and only one of them raises.

        A NaN is the dangerous one: it does not raise, and every comparison against it
        is false, so the window would neither open nor expire and each actionable tick
        would fall back to the timer this gate exists to replace.
        """
        assert lw._as_number("nan") == -1.0
        assert lw._as_number(float("inf")) == -1.0
        assert lw._as_number(10**400) == -1.0
        assert lw._as_number("oops") == -1.0
        assert lw._as_number(None) == -1.0
        assert lw._as_number("12.5") == 12.5

    def test_a_symlinked_directory_cannot_redirect_the_write(self, tmp_path):
        """The redirect an unpredictable temporary name does not close.

        Pre-planting a temporary is defeated by an unguessable name, but replacing the
        DIRECTORY with a symlink moves the whole write one level up:
        ``mkdir(exist_ok=True)`` succeeds against it, ``mkstemp(dir=...)`` creates
        inside the target, and the rename lands the file there. So the directory is
        the component to check, and the property asserted here is that nothing is
        written through it and the charge reports as not persisted.
        """
        import sys

        if sys.platform == "win32":
            pytest.skip("creating a symlink needs a privilege Windows does not grant here")

        lw.note_wake(CONDUCTOR, ITEM, now=1000.0)
        path = lw._rate_path(CONDUCTOR)
        parent = path.parent
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        import shutil

        shutil.rmtree(parent)
        parent.symlink_to(elsewhere, target_is_directory=True)

        assert lw.note_wake(CONDUCTOR, OTHER_ITEM, now=1001.0) is False
        # Nothing reached the directory the link points at, so the write did not
        # follow it, and no temporary was abandoned there either.
        assert sorted(p.name for p in elsewhere.iterdir()) == []

    def test_a_junction_directory_cannot_redirect_the_write(self, tmp_path):
        """The same redirect through a Windows JUNCTION, which is not a symlink.

        ``Path.is_symlink()`` returns False for a directory junction, so a guard
        spelled ``parent.is_symlink()`` screened the symlink case and left the
        junction open -- the identical redirect on Windows, where a junction needs
        no privilege to create while a symlink does. ``make_dir_link`` plants a
        junction on Windows and a directory symlink on POSIX, so this asserts the
        junction-aware guard on the platform the gap was reachable on rather than
        skipping it. Same property as the symlink case: nothing is written through
        the link and the charge reports as not persisted.
        """
        from conftest import make_dir_link

        lw.note_wake(CONDUCTOR, ITEM, now=1000.0)
        path = lw._rate_path(CONDUCTOR)
        parent = path.parent
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        import shutil

        shutil.rmtree(parent)
        make_dir_link(parent, elsewhere)

        assert lw.note_wake(CONDUCTOR, OTHER_ITEM, now=1001.0) is False
        # Nothing reached the directory the link points at, so the write did not
        # follow the junction, and no temporary was abandoned there either.
        assert sorted(p.name for p in elsewhere.iterdir()) == []

    def test_the_write_does_not_use_a_guessable_temporary_name(self):
        """A pre-plantable temporary is an arbitrary-overwrite primitive.

        An actor able to create entries in this directory can put a symlink at a
        GUESSABLE temporary path and have the write follow it, overwriting the link's
        target. ``mkstemp`` defeats that twice over: the name cannot be guessed, and
        the create uses O_EXCL so it fails rather than following anything already
        there. This asserts the property (no predictable leftover, correct content,
        restrictive mode) rather than the call, so a different unpredictable-name
        implementation still passes.
        """
        import stat
        import sys

        lw.note_wake(CONDUCTOR, ITEM, now=1000.0)
        path = lw._rate_path(CONDUCTOR)
        assert path.is_file()
        # The heart of it, and platform-independent: plant a file at the name the old
        # implementation would have written through, take another wake, and require
        # the plant to be untouched. The old code called write_text on exactly this
        # path, so it would have clobbered the sentinel -- which is the overwrite
        # primitive the finding named, reproduced without needing a symlink.
        planted = path.with_name(f"{path.name}.tmp")
        planted.write_text("do not touch", encoding="utf-8")
        lw.note_wake(CONDUCTOR, OTHER_ITEM, now=1001.0)
        assert planted.exists(), "the write consumed the planted temporary path"
        assert planted.read_text(encoding="utf-8") == "do not touch"
        planted.unlink()
        # No temporary survives a successful write, in a directory nothing sweeps;
        # the lock sidecar is the only other entry.
        assert sorted(p.name for p in path.parent.iterdir()) == sorted(
            [path.name, f"{path.name}.lock"]
        )
        if sys.platform != "win32":
            # POSIX only. ``mkstemp`` creates at 0o600 there, which is the second
            # thing it buys us. Windows does not express permissions in ``st_mode``
            # -- it reports 0o666 whatever the ACL says -- so asserting the bits
            # there would test the reporting convention rather than the file's
            # access, and the unpredictable NAME above is what defeats pre-planting
            # on both platforms.
            assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0
        # Still round-trips, so the atomic replace kept the payload.
        assert ITEM in lw._read_rate(CONDUCTOR)

    def test_a_failed_write_leaves_no_temporary_behind(self, monkeypatch):
        """Cleanup is load-bearing here, not boilerplate.

        Nothing sweeps the watch directory, so a temporary abandoned by a failed write
        is permanent, and one accumulates per failure.
        """
        lw.note_wake(CONDUCTOR, ITEM, now=1000.0)
        path = lw._rate_path(CONDUCTOR)
        before = sorted(p.name for p in path.parent.iterdir())

        def _boom(*_args, **_kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(lw.json, "dump", _boom)
        assert lw.note_wake(CONDUCTOR, OTHER_ITEM, now=1001.0) is False
        assert sorted(p.name for p in path.parent.iterdir()) == before

    @pytest.mark.usefixtures("_runtime_fabric_off")
    def test_the_tracked_set_is_bounded(self, monkeypatch):
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
        monkeypatch.setattr(lw, "_MAX_TRACKED_ITEMS", 2)
        for index, item in enumerate(("a", "b", "c")):
            lw.note_wake(CONDUCTOR, item, now=1000.0 + index)
        assert len(lw._read_rate(CONDUCTOR)) == 2

    @pytest.mark.usefixtures("runtime_fabric_on")
    def test_the_tracked_set_is_bounded_by_the_fabrics_bound_on(self, monkeypatch):
        monkeypatch.setattr(ledger_wake_fabric, "MAX_TRACKED_ITEMS", 2)
        for index, item in enumerate(("a", "b", "c")):
            lw.note_wake(CONDUCTOR, item, now=1000.0 + index)
        assert len(lw._read_rate(CONDUCTOR)) == 2

    def test_the_bound_is_derived_from_the_stores_own_item_cap(self):
        """A hardcoded number would drift from the cap it is meant to cover."""
        assert lw._MAX_TRACKED_ITEMS >= work_ledger.MAX_ITEMS_PER_CONDUCTOR


class TestTwoWatchesShareOneRateFile:
    """Two watches on one ledger charge one rate file, and neither charge is lost.

    The overlap is forced in one thread: the first rate-file read runs a second
    watch's whole call before it returns, which is two ticks that both read before
    either writes. In one thread the lock's holder is the caller itself, so the
    nested take uses the helper's single-shot form, which refuses at once.
    """

    @pytest.fixture(autouse=True)
    def _single_shot_lock(self, _floor_monkeypatch):
        from kiro_crew import platform_lock_compat

        single_shot = functools.partial(platform_lock_compat.file_lock, wait=False)
        _floor_monkeypatch.setattr(lw, "file_lock", single_shot, raising=False)

    @staticmethod
    def _during_first_read(monkeypatch, other_watch):
        """Run *other_watch* inside the next rate-file read; its answer lands in the list."""
        real_read = lw._read_rate
        armed = [True]
        answers: list[bool] = []

        def read(conductor_key, **kwargs):
            snapshot = real_read(conductor_key, **kwargs)
            if armed:
                armed.clear()
                answers.append(other_watch())
            return snapshot

        monkeypatch.setattr(lw, "_read_rate", read)
        return answers, real_read

    def test_every_charge_that_reports_landed_is_in_the_stored_budget(self, monkeypatch):
        answers, real_read = self._during_first_read(
            monkeypatch,
            lambda: lw.note_wake(CONDUCTOR, ITEM, token="tok-b", watcher="b", now=1001.0),
        )
        first = lw.note_wake(CONDUCTOR, ITEM, token="tok-a", watcher="a", now=1000.0)

        assert first is True
        assert len(answers) == 1
        entry = real_read(CONDUCTOR)[ITEM]
        for landed, moment, watcher, token in (
            (first, 1000.0, "a", "tok-a"),
            (answers[0], 1001.0, "b", "tok-b"),
        ):
            if landed:
                assert moment in entry["wakes"], watcher
                assert entry["seen"][watcher][0] == token, watcher
        # A charge that did not land left the budget unspent, so the next tick charges it.
        assert lw.note_wake(CONDUCTOR, ITEM, token="tok-b", watcher="b", now=1001.0) is True
        entry = real_read(CONDUCTOR)[ITEM]
        assert sorted(entry["wakes"]) == [1000.0, 1001.0]
        assert sorted(entry["seen"]) == ["a", "b"]

    def test_closing_an_item_keeps_a_charge_another_watch_made_meanwhile(self, monkeypatch):
        lw.note_wake(CONDUCTOR, ITEM, token="tok-a", watcher="a", now=1000.0)
        answers, real_read = self._during_first_read(
            monkeypatch,
            lambda: lw.note_wake(CONDUCTOR, OTHER_ITEM, token="tok-b", watcher="b", now=1001.0),
        )

        assert lw.forget_items(CONDUCTOR, [ITEM]) is True

        assert answers == [True]
        stored = real_read(CONDUCTOR)
        assert ITEM not in stored
        assert stored.get(OTHER_ITEM, {}).get("wakes") == [1001.0]

    def test_a_lock_that_cannot_be_taken_charges_nothing_and_says_so(self, monkeypatch):
        """The probe refuses a wake it could not charge, so no wake goes out uncounted."""
        lw.note_wake(CONDUCTOR, ITEM, now=1000.0)
        path = lw._rate_path(CONDUCTOR)
        before = path.read_bytes()

        def _held(*_args, **_kwargs):
            raise BlockingIOError("file lock is held; not waiting for it")

        monkeypatch.setattr(lw, "file_lock", _held, raising=False)
        assert lw.note_wake(CONDUCTOR, OTHER_ITEM, now=1001.0) is False
        assert lw.forget_items(CONDUCTOR, [ITEM]) is False
        assert path.read_bytes() == before

    def test_a_quiet_close_takes_no_lock_and_creates_no_directory(self):
        assert lw.forget_items(CONDUCTOR, [ITEM]) is True
        assert not lw._rate_path(CONDUCTOR).parent.exists()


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

    def test_a_charge_never_changes_the_shared_map(self):
        lw.note_wake(CONDUCTOR, ITEM, token="first", watcher="w", now=1000.0)
        shared = ledger_wake_fabric.read_rate_shared(CONDUCTOR)
        before = json.dumps(shared, sort_keys=True)
        lw.note_wake(CONDUCTOR, ITEM, token="second", watcher="w", now=1001.0)
        assert json.dumps(shared, sort_keys=True) == before


class TestBriefs:
    def test_a_wake_brief_names_the_item_and_its_status(self):
        text = lw.wake_brief(item_id=ITEM, status="blocked")
        assert f"item={ITEM}" in text
        assert "status=blocked" in text

    def test_a_brief_carries_no_ledger_prose(self):
        """The wake text is structural, and this is a boundary test, not a style one.

        ``irq`` persists a brief into its own watch-state file, which is not the
        work ledger and is not behind the store's identity-gated read path. A
        worker's reported summary or a conductor's item title copied into a brief
        would leave that boundary, so the helpers take no prose at all -- the
        signature is the guarantee, not a redaction step that could be skipped.
        """
        import inspect

        for helper in (lw.wake_brief, lw.stall_brief):
            names = set(inspect.signature(helper).parameters)
            assert "summary" not in names
            assert "title" not in names

    def test_a_stall_brief_is_distinguishable_from_a_report_wake(self):
        """The two say opposite things, so a conductor must be able to tell them apart.

        Compared against the report brief rather than by substring: the stall
        brief's own ``last_status=`` field CONTAINS ``status=``, so a naive
        substring check passes for the wrong reason.
        """
        stall = lw.stall_brief(item_id=ITEM, status="progress")
        report = lw.wake_brief(item_id=ITEM, status="blocked")
        assert "reason=stall" in stall
        assert "reason=stall" not in report

    def test_a_stall_brief_with_no_report_yet_still_names_the_status(self):
        text = lw.stall_brief(item_id=ITEM, status=None)
        assert "reason=stall" in text
        assert "last_status=(none yet)" in text

    def test_a_stall_brief_says_whether_the_worker_is_closed_or_idle(self):
        assert lw.stall_brief(item_id=ITEM, status="progress").endswith(" worker=idle")
        closed = lw.stall_brief(item_id=ITEM, status="progress", closed=True)
        assert closed.endswith(" worker=closed")

    def test_a_stall_brief_names_an_idle_workers_newest_background_launch(self):
        text = lw.stall_brief(item_id=ITEM, status="progress", background_launch_secs=1530.0)
        assert text.endswith(" worker=idle background_launched=25m_ago")

    def test_a_closed_worker_or_an_unusable_age_names_no_launch(self):
        closed = lw.stall_brief(
            item_id=ITEM, status="progress", closed=True, background_launch_secs=60.0
        )
        assert "background" not in closed
        nan = lw.stall_brief(item_id=ITEM, status="progress", background_launch_secs=float("nan"))
        assert "background" not in nan


class TestLivenessIsNotReimplemented:
    """The conjunction belongs to the store, and this pins that it stays there."""

    def test_the_gate_defers_to_the_stores_staleness_rule(self):
        """``is_stale`` already requires all three conditions of the conjunction.

        Restating any of them in the gate would be a second copy of a shipped
        rule, so this asserts the store still owns it rather than testing a
        duplicate here.
        """
        assert callable(work_ledger.is_stale)
        assert callable(work_ledger._worker_owns_next_move)
        assert work_ledger.STALE_ELIGIBLE_STATUSES == {"progress"}

    def test_a_done_item_is_not_stale_eligible_on_its_own(self):
        """After ``done`` the move is the conductor's, so silence there is expected."""
        assert "done" not in work_ledger.STALE_ELIGIBLE_STATUSES


# ── the probe itself, against a real ledger on disk ──────────────────────
#
# Imports are function-local on purpose: this file's import block is sorted, and
# adding a second top-level block for the probe would either break that order or
# land below the module docstring's contract. Nothing here is hot enough to care.


def _open_ledger(goal: str = "drive the fleet") -> None:
    work_ledger.ensure_conductor(CONDUCTOR, goal=goal)


def _create(title: str = "port the gate") -> str:
    result = work_ledger.apply_conductor_action(
        CONDUCTOR, "create", title=title, acceptance={"kind": "human_approval"}
    )
    return str(result["item"].item_id)


def _report(item_id: str, status: str, summary: str = "moving") -> None:
    work_ledger.apply_worker_report(CONDUCTOR, item_id, status=status, summary=summary)


class _Job:
    id = "loop-1"


class _Ctx:
    """The two attributes the kernel reads off a ctx, and nothing else."""

    def __init__(self, message: str) -> None:
        self.message = message
        self.job = _Job()


def _ctx(key: str = CONDUCTOR) -> _Ctx:
    import json

    return _Ctx(json.dumps({"conductor": key}))


def _probe(*, running: bool = False):
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    return WorkLedgerProbe(worker_running=lambda _key: running)


def _observe(probe, ctx):
    probe.identity(ctx)
    return probe.observe(ctx)


def _briefs(tick) -> str:
    return "\n".join(obs.brief for obs in tick.observations)


def test_build_serves_the_work_ledger_kind_and_still_refuses_a_stranger():
    from kiro_crew import probes

    assert probes.WORK_LEDGER == "work-ledger"
    assert probes.build(probes.WORK_LEDGER) is not None
    assert probes.build(probes.GH_PR) is not None
    assert probes.build("deployment") is None


def test_both_monitor_schemas_accept_the_work_ledger_watch():
    """The field the arm chain was waiting for, now that every hop forwards it.

    This REPLACES an absence pin. That pin existed because a schema accepting ``watch``
    while no path forwarded it is a worse contract than one rejecting it -- the caller is
    told the request was valid and handed an ordinary timer. The payload, the applier and
    the authz forward all exist now, so the condition it was holding for is met.

    Both schemas, and the same bound on each: a loop must not be updatable into a state
    the arm would have refused.
    """
    from kiro_crew import validation

    for schema in (validation.MONITOR_START_SCHEMA, validation.MONITOR_UPDATE_SCHEMA):
        fields = [f for f in schema.fields if f.name == "watch"]
        assert len(fields) == 1
        field = fields[0]
        assert field.required is False, "a loop armed before this field existed must still arm"
        assert field.allowed == frozenset({validation._WATCH_WORK_LEDGER})


def test_the_watch_field_is_spelled_the_same_at_every_layer():
    """Three modules spell ``work-ledger`` as their own literal; they must agree.

    Each spelling is deliberate and documented at its site: the schema must not import the
    observation layer to validate a string, the MCP descriptor must not import it to
    advertise one, and ``probes`` must not import the ledger store to name a kind. What
    that buys is a clean gateway boot path; what it costs is this test, which is the thing
    keeping the three equal.
    """
    from kiro_crew import probes, validation
    from kiro_crew.mcp_tools import control

    assert validation._WATCH_WORK_LEDGER == probes.WORK_LEDGER
    assert control._WATCH_WORK_LEDGER == probes.WORK_LEDGER


def test_inference_names_the_sessions_own_ledger_only_when_it_is_asked():
    from kiro_crew.probes import targets

    asked = targets.infer("dispatch the queue", watch="work-ledger", slot_key=CONDUCTOR)
    assert asked is not None
    assert (asked.kind, asked.subject) == ("work-ledger", CONDUCTOR)
    assert CONDUCTOR in asked.message
    # The same text with no request names nothing observable, which is the whole
    # reason the field exists: a session's identity is not in its own prose.
    assert targets.infer("dispatch the queue") is None
    # And a request with no session to be about cannot invent one.
    assert targets.infer("dispatch the queue", watch="work-ledger", slot_key="") is None


def test_an_explicit_ledger_watch_ignores_a_pull_request_in_the_same_text():
    from kiro_crew.probes import targets

    text = "watch my ledger; worker A is driving https://github.com/o/r/pull/7"
    ledger = targets.infer(text, watch="work-ledger", slot_key=CONDUCTOR)
    assert ledger is not None and ledger.kind == "work-ledger"
    # Without the request the very same text gates on the pull request, so the
    # precedence is what decides this, not the wording.
    assert targets.infer(text) is not None
    assert targets.infer(text).kind == "gh-pr"


def test_a_gh_pr_hint_falls_through_to_the_text_rather_than_refusing():
    from kiro_crew.probes import targets

    text = "babysit https://github.com/o/r/pull/7"
    hinted = targets.infer(text, watch="gh-pr", slot_key=CONDUCTOR)
    assert hinted is not None and hinted.subject == "o/r#7"


def test_identity_parses_the_conductor_and_refuses_a_config_it_cannot_use():
    probe = _probe()
    assert probe.identity(_ctx()) == ("work-ledger", CONDUCTOR)
    for bad in ("", "not json", "[]", '{"conductor": ""}'):
        with pytest.raises(ValueError):
            probe.identity(_Ctx(bad))


def test_an_unreadable_ledger_is_a_blind_tick_not_a_quiet_one():
    # No ledger at all. QUIET would assert "nothing changed" about something this
    # tick never read, which is how a broken read becomes a silent watch.
    tick = _observe(_probe(), _ctx())
    assert tick.fetch_ok is False
    assert tick.observations == []


def test_the_epoch_moves_when_an_item_reports_and_holds_when_nothing_does():
    _open_ledger()
    item = _create()
    first = _observe(_probe(), _ctx()).epoch
    assert first == _observe(_probe(), _ctx()).epoch
    _report(item, "progress")
    assert _observe(_probe(), _ctx()).epoch != first


def test_the_probe_publishes_a_worker_report_revision_and_none_when_it_read_nothing():
    # The AutoNudge gate compares this value across delivered turns to stretch a
    # quiet floor, so a blind read must leave it unset rather than empty.
    probe = _probe()
    _observe(probe, _ctx())
    assert probe.revision is None

    _open_ledger()
    item = _create()
    _observe(probe, _ctx())
    no_reports = probe.revision
    assert no_reports, "a read board with no report yet still gets a token"

    _report(item, "progress")
    _observe(probe, _ctx())
    reported = probe.revision
    assert reported and reported != no_reports, "a worker report moves it"


def test_the_conductors_own_writes_do_not_move_the_floor_revision():
    # A verdict or a new item is something the conductor already knows. Counting
    # it would spend the next floor turn reading the conductor's own write back.
    _open_ledger()
    item = _create()
    _report(item, "progress")
    probe = _probe()
    before = _observe(probe, _ctx())
    revision = probe.revision
    work_ledger.apply_conductor_action(CONDUCTOR, "verdict", item_id=item, verdict="fail", fails=1)
    _create("a second item")
    after = _observe(probe, _ctx())
    assert probe.revision == revision
    assert after.epoch != before.epoch, "the kernel epoch still moves on every event"


def test_a_report_evicted_from_the_event_tail_does_not_move_the_floor_revision(monkeypatch):
    # The probe reads only a short event tail, so enough conductor writes push the
    # last worker report out of it. A revision built from that tail would move with
    # no worker saying anything; the item's worker-owned fields do not.
    _open_ledger()
    item = _create()
    _report(item, "progress")
    probe = _probe()
    _observe(probe, _ctx())
    revision = probe.revision
    real_read = work_ledger.read_events

    def _tail_without_reports(*args, **kwargs):
        return [event for event in real_read(*args, **kwargs) if event.kind != "report"]

    monkeypatch.setattr(work_ledger, "read_events", _tail_without_reports)
    _observe(probe, _ctx())
    assert probe.revision == revision


def test_each_waking_status_produces_one_observation():
    from kiro_crew import irq

    for status in ("done", "blocked", "question"):
        work_ledger.ensure_conductor(CONDUCTOR, goal="g")
        item = _create(title=f"item for {status}")
        _report(item, status, summary=f"{status} here")
        tick = _observe(_probe(), _ctx())
        mine = [o for o in tick.observations if item in o.brief]
        assert len(mine) == 1, status
        # WAKE, not IMMEDIATE: the kernel delivers an IMMEDIATE alone and masks only
        # its key, so two reports in one tick would wake twice. The probe's tuning()
        # sets the coalescing window to zero instead, so every fresh WAKE of the
        # tick is delivered at once and masked together.
        assert mine[0].severity is irq.Severity.WAKE
        assert f"status={status}" in mine[0].brief
        # Keyed on a content-addressed event id, so the key cannot recur and must
        # NOT be cleared when some other item reports.
        assert mine[0].resets_on is irq.ResetsOn.NEVER


def test_two_reports_in_one_tick_deliver_once_and_mask_both():
    """Two workers report in the same tick: ONE wake carries both, and nothing re-fires.

    The kernel delivers an ``IMMEDIATE`` alone and masks only its own key, so two
    such observations in one tick would wake for the first and again later for the
    second -- news the first turn had already read. With ``WAKE`` and the probe's
    zero coalescing window the kernel folds every fresh wake into one report and
    masks all of them, so the next tick has nothing to say.
    """
    from kiro_crew import irq
    from kiro_crew.cron_script import Report, Skip

    work_ledger.ensure_conductor(CONDUCTOR, goal="g")
    first = _create(title="first worker's item")
    second = _create(title="second worker's item")
    _report(first, "question", summary="RULING needed on first")
    _report(second, "blocked", summary="second is blocked")

    with pytest.raises(Report) as delivered:
        irq.run(_ctx(), _probe())
    text = str(delivered.value)
    assert first in text and second in text, "one wake carries both reports"

    with pytest.raises(Skip):
        irq.run(_ctx(), _probe())


def _ticks_across(monkeypatch, *, hours: float, every_secs: float, stall_after: float | None):
    """Drive ``irq.run`` on a fake clock and return the text of every delivered wake.

    The kernel forgets a sticky key once it is ``realert_secs`` old, so a span past
    that window is what separates "the probe says it once" from "the kernel masked it
    for a while". *stall_after* makes the item read stale that many seconds in.
    """
    from kiro_crew import irq
    from kiro_crew.cron_script import Report, Skip
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, irq)
    clock.install(monkeypatch, lw)
    start = clock.time()
    monkeypatch.setattr(
        work_ledger,
        "is_stale",
        lambda _item, **_kw: stall_after is not None and clock.time() - start >= stall_after,
    )
    delivered: list[str] = []
    steps = int(hours * 3600 // every_secs) + 1
    for step in range(steps):
        if step:
            clock.advance(every_secs)
        try:
            irq.run(_ctx(), _probe())
        except Report as report:
            delivered.append(str(report))
        except Skip:
            pass
    return delivered, clock


def test_one_blocked_report_wakes_once_across_the_kernels_realert_window(monkeypatch):
    """The kernel masks a sticky key for ``irq.DEFAULT_REALERT_SECS`` only.

    So the probe itself must not re-report an event or a silence it already woke for:
    an open ``blocked`` item otherwise re-wakes its conductor every six hours for a
    report it read long ago, and its stall token re-fires on the same cycle.
    """
    from kiro_crew import irq

    _open_ledger()
    item = _create()
    _report(item, "blocked", summary="stuck")
    hours = irq.DEFAULT_REALERT_SECS / 3600 + 1.5
    delivered, _clock = _ticks_across(monkeypatch, hours=hours, every_secs=1800, stall_after=1800)

    reports = [text for text in delivered if f"item={item} status=blocked" in text]
    stalls = [text for text in delivered if f"item={item} reason=stall" in text]
    assert len(reports) == 1, delivered
    assert len(stalls) == 1, delivered


def test_a_new_report_on_an_already_woken_item_still_wakes(monkeypatch):
    from kiro_crew import irq

    _open_ledger()
    item = _create()
    _report(item, "blocked", summary="stuck")
    hours = irq.DEFAULT_REALERT_SECS / 3600 + 1
    first, clock = _ticks_across(monkeypatch, hours=hours, every_secs=1800, stall_after=None)
    assert len(first) == 1

    _report(item, "question", summary="stuck again, on something else")
    from kiro_crew.cron_script import Report

    clock.advance(1800)
    with pytest.raises(Report) as again:
        irq.run(_ctx(), _probe())
    assert f"item={item} status=question" in str(again.value)


def _waking(item: str) -> list[str]:
    tick = _observe(_probe(), _ctx())
    return [o.brief for o in tick.observations if item in o.brief and "reason=stall" not in o.brief]


def test_a_repeated_status_does_not_wake_again():
    _open_ledger()
    item = _create()
    _report(item, "blocked", summary="stuck")
    assert len(_waking(item)) == 1, "the first report wakes"
    for n in range(4):
        _report(item, "blocked", summary=f"still stuck {n}")
        assert _waking(item) == [], "the same status again is no news"


@pytest.mark.parametrize("status", ["question", "reply"])
def test_a_second_question_or_reply_in_a_row_still_wakes(monkeypatch, status):
    monkeypatch.setattr("kiro_crew.work_preview.remote_dispatch", lambda: True)
    _open_ledger()
    item = _create()
    _report(item, status, summary="first")
    assert len(_waking(item)) == 1
    _report(item, status, summary="second")
    assert len(_waking(item)) == 1, "each question or reply is a new ask"


def test_a_repeat_rolling_into_the_oldest_tail_slot_does_not_wake():
    from kiro_crew.probes import work_ledger as probe_module

    _open_ledger()
    item = _create()
    _report(item, "blocked", summary="stuck")
    assert len(_waking(item)) == 1
    for n in range(probe_module._EVENT_TAIL + 3):
        _report(item, "blocked", summary=f"still stuck {n}")
        assert _waking(item) == [], f"repeat {n} past the tail woke"


@pytest.mark.parametrize("then", ["question", "done"])
def test_a_changed_status_after_blocked_wakes(then):
    _open_ledger()
    item = _create()
    _report(item, "blocked", summary="stuck")
    assert len(_waking(item)) == 1
    _report(item, then, summary="moved")
    assert [b for b in _waking(item) if f"status={then}" in b], then


def test_the_same_wait_after_the_conductors_decision_does_not_wake():
    """The owner's case it_bc232b0e: blocked, a decide, the same blocked again."""
    _open_ledger()
    item = _create()
    work_ledger.apply_worker_report(
        CONDUCTOR, item, status="blocked", summary="stuck", reason="needs_human"
    )
    assert len(_waking(item)) == 1
    work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=item, decision="wait")
    work_ledger.apply_worker_report(
        CONDUCTOR, item, status="blocked", summary="still waiting", reason="needs_human"
    )
    assert _waking(item) == [], "the same cause across a decide is no news"


def test_the_same_status_with_a_new_reason_wakes():
    _open_ledger()
    item = _create()
    work_ledger.apply_worker_report(
        CONDUCTOR, item, status="blocked", summary="stuck", reason="approval"
    )
    assert len(_waking(item)) == 1
    work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=item, decision="ok")
    work_ledger.apply_worker_report(
        CONDUCTOR, item, status="blocked", summary="now a person", reason="needs_human"
    )
    assert len(_waking(item)) == 1, "a new reason is news"
    work_ledger.apply_worker_report(
        CONDUCTOR, item, status="blocked", summary="back to approval", reason="approval"
    )
    assert len(_waking(item)) == 1, "a reason back-to-back but changed is news too"


def test_an_identical_question_across_a_decide_does_not_wake_but_a_new_one_does(monkeypatch):
    clock = _store_clock(monkeypatch)
    _open_ledger()
    item = _create()
    _report(item, "question", summary="A or B?")
    assert len(_waking(item)) == 1
    clock.advance(60)
    work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=item, decision="thinking")
    clock.advance(60)
    _report(item, "question", summary="A or B?")
    assert _waking(item) == [], "the identical question again is no news"
    clock.advance(60)
    _report(item, "question", summary="C or D?")
    assert len(_waking(item)) == 1, "a different question is a new ask"


def test_a_progress_between_two_blocked_reports_makes_the_second_news():
    _open_ledger()
    item = _create()
    _report(item, "blocked", summary="stuck")
    assert len(_waking(item)) == 1
    _report(item, "progress", summary="unstuck")
    _report(item, "blocked", summary="stuck on the next step")
    assert len(_waking(item)) == 1


def test_progress_reports_that_keep_the_status_raise_one_stall(monkeypatch):
    """The owner's case it_6782b470: a worker reports ``progress`` and stops, again and
    again. Each report moves ``last_report_at``, but the stall is about the same
    status run, so it wakes once for the ``blocked`` and once for the ``progress``
    that followed it -- not once per report -- and the ``blocked`` report's own
    token is never crowded out."""
    _open_ledger()
    item = _create()
    _report(item, "blocked", summary="stuck")
    monkeypatch.setattr(work_ledger, "is_stale", lambda _item, **_kw: True)
    # The probe is observed directly, without the kernel, because the kernel's own
    # mask would hide a repeat and the probe's answer is what is under test.
    # An hour per step, so the hourly budget never refuses a stall.
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, lw)
    clock.install(monkeypatch, work_ledger, time=False, datetime=True)
    briefs: list[str] = []
    for index in range(lw._MAX_REMEMBERED_TOKENS + 4):
        if index:
            clock.advance(lw._RATE_WINDOW_SECS)
            _report(item, "progress", summary=f"step {index}")
        briefs.extend(o.brief for o in _observe(_probe(), _ctx()).observations)
    assert sum(f"item={item} status=blocked" in brief for brief in briefs) == 1
    stalls = [brief for brief in briefs if f"item={item} reason=stall" in brief]
    assert stalls == [
        f"[work-ledger wake] item={item} reason=stall last_status=blocked worker=idle",
        f"[work-ledger wake] item={item} reason=stall last_status=progress worker=idle",
    ]


def _store_clock(monkeypatch):
    """A clock the store stamps ``last_report_at`` and ``decided_at`` from."""
    from kiro_crew import work_ledger_records
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, work_ledger_records, time=False, datetime=True)
    return clock


def _stalls(item: str, probe=None) -> list[str]:
    tick = _observe(probe or _probe(), _ctx())
    return [o.brief for o in tick.observations if f"item={item} reason=stall" in o.brief]


def test_a_parked_worker_answering_each_decide_with_progress_stalls_once(monkeypatch):
    """The owner's case it_d2445efa: the conductor parks the worker with a decide, the
    worker answers with ``progress`` and waits; a later decide answered the same way
    is not a second stall."""
    monkeypatch.setattr(work_ledger, "is_stale", lambda _item, **_kw: True)
    clock = _store_clock(monkeypatch)
    _open_ledger()
    item = _create()
    for step in range(3):
        clock.advance(600)
        work_ledger.apply_conductor_action(
            CONDUCTOR, "decide", item_id=item, decision=f"hold {step}"
        )
        clock.advance(60)
        _report(item, "progress", summary=f"holding {step}")
        assert len(_stalls(item)) == (1 if step == 0 else 0), step


def test_an_unanswered_decide_re_arms_the_stall(monkeypatch):
    monkeypatch.setattr(work_ledger, "is_stale", lambda _item, **_kw: True)
    clock = _store_clock(monkeypatch)
    _open_ledger()
    item = _create()
    _report(item, "progress", summary="working")
    assert len(_stalls(item)) == 1
    clock.advance(60)
    work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=item, decision="do X")
    assert len(_stalls(item)) == 1, "the worker has not answered the new decide"
    assert _stalls(item) == []


def test_a_closed_session_re_arms_the_stall(monkeypatch):
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    monkeypatch.setattr(work_ledger, "is_stale", lambda _item, **_kw: True)
    _open_ledger()
    item = _create()
    _report(item, "progress", summary="working")
    assert len(_stalls(item)) == 1
    assert _stalls(item) == []
    gone = WorkLedgerProbe(worker_closed=lambda _k: True)
    assert len(_stalls(item, gone)) == 1, "the session ending is news"


def _bind(item: str, worker: str = "chat-worker") -> None:
    work_ledger.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=worker)


def test_a_stall_names_the_idle_workers_background_launch(monkeypatch):
    """A worker parked on its own backgrounded command still stalls, and the wake
    says how long ago it launched that command, so the conductor can tell it from a
    worker that died."""
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    monkeypatch.setattr(work_ledger, "is_stale", lambda _item, **_kw: True)
    _open_ledger()
    item = _create()
    _bind(item)
    _report(item, "progress", summary="running the suite in the background")
    asked: list[str] = []

    def background(key: str) -> float:
        asked.append(key)
        return 600.0

    stalls = _stalls(item, WorkLedgerProbe(worker_background=background))
    assert stalls == [
        f"[work-ledger wake] item={item} reason=stall last_status=progress "
        "worker=idle background_launched=10m_ago"
    ]
    assert asked == ["chat-worker"]


def test_a_closed_worker_or_a_failed_background_read_still_stalls(monkeypatch):
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    def broken(_key: str) -> float:
        raise RuntimeError("no session")

    monkeypatch.setattr(work_ledger, "is_stale", lambda _item, **_kw: True)
    _open_ledger()
    item = _create()
    _bind(item)
    _report(item, "progress", summary="working")
    assert _stalls(item, WorkLedgerProbe(worker_background=broken)) == [
        f"[work-ledger wake] item={item} reason=stall last_status=progress worker=idle"
    ]
    gone = WorkLedgerProbe(worker_closed=lambda _k: True, worker_background=lambda _k: 60.0)
    assert _stalls(item, gone) == [
        f"[work-ledger wake] item={item} reason=stall last_status=progress worker=closed"
    ]


def test_an_item_waiting_on_a_person_raises_no_stall(monkeypatch):
    """An open ``ask`` record means the item waits on a person, so the probe raises no
    stall; the board's ``stale`` flag is left alone, a closed worker session still
    raises, and the conductor's next ``decide`` (which clears the record) re-arms it."""
    from datetime import datetime, timedelta, timezone

    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    _open_ledger()
    item = _create()
    _report(item, "progress", summary="table written, waiting")
    work_ledger.apply_ask_record(CONDUCTOR, item, what="owner picks the fix")
    later = datetime.now(timezone.utc) + timedelta(hours=2)
    asked = work_ledger.read_work_item(CONDUCTOR, item)
    assert work_ledger.is_stale(asked, worker_running=False, now=later), "board flag unchanged"
    monkeypatch.setattr(work_ledger, "is_stale", lambda _item, **_kw: True)
    assert _stalls(item) == []
    assert len(_stalls(item, WorkLedgerProbe(worker_closed=lambda _k: True))) == 1
    work_ledger.apply_conductor_action(CONDUCTOR, "decide", item_id=item, decision="go")
    assert len(_stalls(item)) == 1


def test_a_re_armed_stall_is_delivered_through_the_kernel_mask(monkeypatch):
    """The kernel masks an observation key for ``realert_secs``, so a re-armed stall
    (here the worker's session ending) must carry a key of its own to be delivered."""
    from kiro_crew import irq
    from kiro_crew.cron_script import Report, Skip
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    monkeypatch.setattr(work_ledger, "is_stale", lambda _item, **_kw: True)
    _open_ledger()
    item = _create()
    _report(item, "progress", summary="working")
    with pytest.raises(Report):
        irq.run(_ctx(), _probe())
    with pytest.raises(Skip):
        irq.run(_ctx(), _probe())
    with pytest.raises(Report) as closed:
        irq.run(_ctx(), WorkLedgerProbe(worker_closed=lambda _k: True))
    assert f"item={item} reason=stall" in str(closed.value)


def test_a_driver_that_discards_its_verdict_cannot_spend_another_drivers_wake():
    """Two drivers on one ledger keep separate seen sets.

    A second driver -- the gate's terminal recheck polls under its own identity and
    throws the verdict away -- must not mark a report as delivered for the main tick,
    or that report never wakes the conductor at all.
    """
    import json

    from kiro_crew import irq
    from kiro_crew.cron_script import Report

    _open_ledger()
    item = _create()
    _report(item, "blocked", summary="stuck")
    discarded = irq.poll("loop-1:recheck", json.dumps({"conductor": CONDUCTOR}), _probe())
    assert discarded.outcome is not irq.Outcome.TERMINAL

    with pytest.raises(Report) as delivered:
        irq.run(_ctx(), _probe())
    assert f"item={item} status=blocked" in str(delivered.value)


def test_a_dropped_delivery_falls_back_to_the_shipped_quiet_floor():
    """A wake lost after the tick is not retried by the probe; the timer brings it back.

    The probe marks a token seen when it emits it. What surfaces a report whose turn
    never landed is the gate's quiet floor: it stretches only while the ledger reads
    the revision the last DELIVERED turn saw, and the report moved that revision, so
    an undelivered report keeps the loop on its shipped floor and a plain patrol turn
    reads the board.
    """
    from types import SimpleNamespace

    from kiro_crew import irq, probes
    from kiro_crew.autonudge_service import gate
    from kiro_crew.cron_script import Report, Skip

    _open_ledger()
    item = _create()
    probe = _probe()
    with pytest.raises(Skip):
        irq.run(_ctx(), probe)
    monitor = SimpleNamespace(
        kind=probes.WORK_LEDGER, ledger_revision="", ledger_delivered_revision=""
    )
    loop = SimpleNamespace(consecutive_start_failures=0, consecutive_failed_cycles=0)
    gate._note_ledger_revision(monitor, probe)
    gate._record_delivered_revision(monitor)
    assert gate._ledger_is_idle(loop, monitor), "a delivered, unchanged board is idle"

    _report(item, "blocked", summary="stuck")
    with pytest.raises(Report):
        irq.run(_ctx(), probe)
    # The delivery is dropped here: nothing records the revision as delivered.
    with pytest.raises(Skip):
        irq.run(_ctx(), probe)
    gate._note_ledger_revision(monitor, probe)
    assert not gate._ledger_is_idle(loop, monitor)


def test_a_parked_items_seen_set_outlives_closed_items_under_the_tracked_cap(monkeypatch):
    """The tracked-item cap evicts the item whose newest wake is oldest.

    A long-parked open item is exactly that item, so closed items charged after it
    would push its seen set out and its report would wake the conductor again.
    Dropping closed items' entries keeps the cap for the items still open.
    """
    monkeypatch.setattr(lw, "_MAX_TRACKED_ITEMS", 2)
    _open_ledger()
    parked = _create(title="parked")
    _report(parked, "blocked", summary="waiting on a person")
    briefs = [o.brief for o in _observe(_probe(), _ctx()).observations]
    for index in range(3):
        finished = _create(title=f"finished {index}")
        _report(finished, "done", summary="shipped")
        briefs.extend(o.brief for o in _observe(_probe(), _ctx()).observations)
        work_ledger.apply_conductor_action(CONDUCTOR, "verdict", item_id=finished, verdict="pass")
        work_ledger.apply_conductor_action(
            CONDUCTOR, "close", item_id=finished, state="accepted", decision="verified"
        )
        briefs.extend(o.brief for o in _observe(_probe(), _ctx()).observations)
    assert sum(f"item={parked} status=blocked" in brief for brief in briefs) == 1


def test_the_oldest_written_watcher_set_is_the_one_evicted():
    order = ["b", "c", "d", "a"]
    for index, watcher in enumerate(order[: lw._MAX_WATCHERS_PER_ITEM]):
        lw.note_wake(CONDUCTOR, ITEM, token=f"t{index}", watcher=watcher, now=1000.0 + index)
    lw.note_wake(CONDUCTOR, ITEM, token="t-new", watcher="e", now=2000.0)
    kept = set(lw._read_rate(CONDUCTOR)[ITEM]["seen"])
    assert kept == set(order[1 : lw._MAX_WATCHERS_PER_ITEM]) | {"e"}


def test_a_closed_items_seen_tokens_are_dropped(monkeypatch):
    from kiro_crew.cron_script import Report

    _open_ledger()
    done = _create(title="finished")
    still_open = _create(title="still open")
    _report(done, "done", summary="shipped")
    with pytest.raises(Report):
        _run_once()
    assert done in lw._read_rate(CONDUCTOR)

    work_ledger.apply_conductor_action(CONDUCTOR, "verdict", item_id=done, verdict="pass")
    work_ledger.apply_conductor_action(
        CONDUCTOR, "close", item_id=done, state="accepted", decision="verified"
    )
    _observe(_probe(), _ctx())
    remembered = lw._read_rate(CONDUCTOR)
    assert done not in remembered
    assert still_open not in remembered


def _run_once():
    from kiro_crew import irq

    return irq.run(_ctx(), _probe())


def test_a_progress_report_advances_the_epoch_without_waking():
    _open_ledger()
    item = _create()
    _report(item, "progress", summary="halfway")
    tick = _observe(_probe(), _ctx())
    assert tick.epoch
    assert [o for o in tick.observations if item in o.brief] == []


def test_a_conductor_written_event_never_wakes_its_own_author():
    # ``verdict`` carries a status-shaped field, so a gate that checked only the
    # status would wake the conductor on every ruling it made.
    _open_ledger()
    item = _create()
    work_ledger.apply_conductor_action(CONDUCTOR, "verdict", item_id=item, verdict="fail", fails=1)
    tick = _observe(_probe(), _ctx())
    assert [o for o in tick.observations if "reason=stall" not in o.brief] == []


def test_a_silent_worker_wakes_only_while_its_session_is_not_running(monkeypatch):
    _open_ledger()
    item = _create()
    seen: list[bool] = []

    def _stale(_item, *, worker_running, **_kw):
        seen.append(worker_running)
        return not worker_running

    monkeypatch.setattr(work_ledger, "is_stale", _stale)
    idle = _observe(_probe(running=False), _ctx())
    assert "reason=stall" in _briefs(idle)
    assert item in _briefs(idle)
    busy = _observe(_probe(running=True), _ctx())
    assert "reason=stall" not in _briefs(busy)
    # The probe asks with the RESOLVER's answer rather than deciding liveness
    # itself; the conjunction stays the store's.
    assert seen == [False, True]


def test_the_probe_hands_the_looping_resolvers_answer_to_is_stale(monkeypatch):
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    _open_ledger()
    item = _create()
    asked: list[str] = []
    seen: list[bool] = []

    def _looping(key: str) -> bool:
        asked.append(key)
        return True

    def _stale(_item, *, worker_looping=False, **_kw):
        seen.append(worker_looping)
        return not worker_looping

    monkeypatch.setattr(work_ledger, "is_stale", _stale)
    looping = _observe(WorkLedgerProbe(worker_looping=_looping), _ctx())
    assert "reason=stall" not in _briefs(looping)
    # The default resolver answers "not looping", so an unwired probe still flags.
    unwired = _observe(_probe(), _ctx())
    assert "reason=stall" in _briefs(unwired)
    assert item in _briefs(unwired)
    assert seen == [True, False]
    assert asked == [""]


def test_a_quiet_progress_item_whose_worker_is_looping_raises_no_stall(monkeypatch):
    """The real rule end to end: past the window, not running, but its loop is active."""
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    _open_ledger()
    item = _create()
    _report(item, "progress", summary="waiting on CI")
    real_list = work_ledger.list_work_items

    def _aged(key):
        rows = real_list(key)
        for row in rows:
            row.last_report_at = "2000-01-01T00:00:00+00:00"
        return rows

    monkeypatch.setattr(work_ledger, "list_work_items", _aged)
    looping = _observe(WorkLedgerProbe(worker_looping=lambda _k: True), _ctx())
    idle = _observe(WorkLedgerProbe(worker_looping=lambda _k: False), _ctx())
    assert "reason=stall" not in _briefs(looping)
    assert "reason=stall" in _briefs(idle)
    assert item in _briefs(idle)


def test_a_wake_at_on_a_held_loop_does_not_hide_a_stall(monkeypatch):
    """A worker reports ``progress`` with a ``wake_at`` hours out, counting on its own
    loop, but that loop is held on an unanswered approval and never fires. A
    held loop voids the ``wake_at``, so the normal window flags the item; a loop that
    can fire, or no loop at all, keeps the declared wait."""
    from datetime import datetime, timedelta, timezone

    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    _open_ledger()
    item = _create()
    wake = (datetime.now(timezone.utc) + timedelta(hours=6)).isoformat()
    work_ledger.apply_worker_report(
        CONDUCTOR, item, status="progress", summary="my loop checks every 20 min", wake_at=wake
    )
    real_list = work_ledger.list_work_items
    reported = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()

    def _aged(key):
        rows = real_list(key)
        for row in rows:
            row.last_report_at = reported
        return rows

    monkeypatch.setattr(work_ledger, "list_work_items", _aged)
    held = _observe(WorkLedgerProbe(worker_loop_held=lambda _k: True), _ctx())
    alive = _observe(WorkLedgerProbe(worker_looping=lambda _k: True), _ctx())
    no_loop = _observe(WorkLedgerProbe(), _ctx())
    assert "reason=stall" in _briefs(held) and item in _briefs(held)
    assert "reason=stall" not in _briefs(alive)
    assert "reason=stall" not in _briefs(no_loop)


class TestWorkerLoopHeld:
    """``ledger_wake.worker_loop_held``: an ACTIVE loop that cannot fire."""

    def test_a_loop_held_on_an_approval_is_held(self):
        held = _Loop("chat-1", approval_stalled=True)
        assert lw.worker_loop_held(_Service(held), "dashboard_chat-1") is True

    def test_a_loop_past_its_bound_is_held(self):
        import time

        spent = _Loop("chat-1", max_runtime_secs=60, created_ts=time.time() - 3600)
        assert lw.worker_loop_held(_Service(spent), "chat-1") is True
        capped = _Loop("chat-1", max_cycles=5, cycle_count=5)
        assert lw.worker_loop_held(_Service(capped), "chat-1") is True

    def test_a_loop_that_can_fire_a_stopped_loop_or_none_is_not_held(self):
        assert lw.worker_loop_held(_Service(_Loop("chat-1")), "chat-1") is False
        unbounded = _Loop("chat-1", max_cycles=0, max_runtime_secs=0)
        assert lw.worker_loop_held(_Service(unbounded), "chat-1") is False
        stopped = _Loop("chat-1", active=False, approval_stalled=True)
        assert lw.worker_loop_held(_Service(stopped), "chat-1") is False
        assert lw.worker_loop_held(_Service(), "chat-1") is False
        assert lw.worker_loop_held(None, "chat-1") is False


class TestWorkerLoopWillFire:
    """``ledger_wake.worker_loop_will_fire``: ``worker_looping`` less the person-wait hold."""

    def test_a_loop_in_its_person_wait_hold_will_not_fire_but_still_loops(self):
        held = _Loop("chat-1", waiting_on_person=True)
        assert lw.worker_loop_will_fire(_Service(held), "dashboard_chat-1") is False
        assert lw.worker_looping(_Service(held), "dashboard_chat-1") is True

    def test_a_held_loop_under_one_spelling_does_not_hide_one_that_fires(self):
        held = _Loop("dashboard_chat-1", waiting_on_person=True)
        fires = _Loop("chat-1")
        assert lw.worker_loop_will_fire(_Service(held, fires), "dashboard_chat-1") is True
        both_held = _Service(held, _Loop("chat-1", waiting_on_person=True))
        assert lw.worker_loop_will_fire(both_held, "dashboard_chat-1") is False

    def test_a_loop_that_can_fire_answers_as_worker_looping_does(self):
        assert lw.worker_loop_will_fire(_Service(_Loop("chat-1")), "chat-1") is True
        stalled = _Loop("chat-1", approval_stalled=True)
        assert lw.worker_loop_will_fire(_Service(stalled), "chat-1") is False
        stopped = _Loop("chat-1", active=False)
        assert lw.worker_loop_will_fire(_Service(stopped), "chat-1") is False
        assert lw.worker_loop_will_fire(_Service(), "chat-1") is False
        assert lw.worker_loop_will_fire(None, "chat-1") is False


class _Loop:
    def __init__(self, slot_key: str, **fields) -> None:
        self.slot_key = slot_key
        self.active = fields.pop("active", True)
        self.max_cycles = fields.pop("max_cycles", 24)
        self.cycle_count = fields.pop("cycle_count", 0)
        self.max_runtime_secs = fields.pop("max_runtime_secs", 0)
        self.created_ts = fields.pop("created_ts", 0.0)
        self.approval_stalled = fields.pop("approval_stalled", False)
        self.waiting_on_person = fields.pop("waiting_on_person", False)
        assert not fields


class _Service:
    def __init__(self, *loops: _Loop) -> None:
        self._loops = {loop.slot_key: loop for loop in loops}

    def get_by_slot(self, slot_key: str):
        return self._loops.get(slot_key)


def test_build_passes_the_looping_resolver_to_the_work_ledger_probe():
    from kiro_crew import probes
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    probe = probes.build(probes.WORK_LEDGER, worker_looping=lambda _k: True)
    assert probe is not None
    assert probe._worker_looping("chat-1") is True
    assert WorkLedgerProbe()._worker_looping("chat-1") is False


def test_the_service_answers_looping_from_its_own_loops():
    """The service owns the loop table, so it answers without an injected resolver."""
    import time

    from kiro_crew.autonudge import AutoNudgeService, NudgeLoop

    svc = AutoNudgeService.__new__(AutoNudgeService)
    svc._loops = {
        "a": NudgeLoop(
            id="a", slot_key="chat-live", message="m", max_cycles=24, created_ts=time.time()
        ),
        "b": NudgeLoop(id="b", slot_key="chat-stopped", message="m", active=False),
    }
    assert svc._worker_looping("chat-live") is True
    assert svc._worker_looping("chat-stopped") is False
    assert svc._worker_looping("chat-none") is False
    assert svc._worker_looping("") is False


class TestWorkerLooping:
    """``ledger_wake.worker_looping``: an ACTIVE loop on the worker's own session."""

    def test_an_active_loop_on_the_worker_session_is_alive(self):
        assert lw.worker_looping(_Service(_Loop("chat-1")), "chat-1") is True

    def test_the_dashboard_prefixed_spelling_finds_the_same_loop(self):
        assert lw.worker_looping(_Service(_Loop("chat-1")), "dashboard_chat-1") is True

    def test_a_stopped_loop_is_not_alive(self):
        assert lw.worker_looping(_Service(_Loop("chat-1", active=False)), "chat-1") is False

    def test_a_loop_past_its_runtime_budget_is_not_alive(self):
        import time

        spent = _Loop("chat-1", max_runtime_secs=60, created_ts=time.time() - 3600)
        assert lw.worker_looping(_Service(spent), "chat-1") is False
        fresh = _Loop("chat-1", max_runtime_secs=3600, created_ts=time.time() - 60)
        assert lw.worker_looping(_Service(fresh), "chat-1") is True

    def test_a_loop_at_its_cycle_cap_is_not_alive(self):
        capped = _Loop("chat-1", max_cycles=5, cycle_count=5)
        assert lw.worker_looping(_Service(capped), "chat-1") is False

    def test_a_loop_held_on_an_approval_is_not_alive(self):
        held = _Loop("chat-1", approval_stalled=True)
        assert lw.worker_looping(_Service(held), "chat-1") is False

    def test_a_stopped_loop_under_one_spelling_does_not_hide_an_active_one(self):
        svc = _Service(_Loop("dashboard_chat-1", active=False), _Loop("chat-1"))
        assert lw.worker_looping(svc, "dashboard_chat-1") is True

    def test_an_unbounded_loop_is_not_alive(self):
        """A loop with no cycle cap and no runtime budget would hide a stall for as
        long as it exists, so it does not count; either bound alone is enough."""
        import time

        unbounded = _Loop("chat-1", max_cycles=0, max_runtime_secs=0)
        assert lw.worker_looping(_Service(unbounded), "chat-1") is False
        budget_only = _Loop("chat-1", max_cycles=0, max_runtime_secs=3600, created_ts=time.time())
        assert lw.worker_looping(_Service(budget_only), "chat-1") is True

    def test_an_aged_progress_item_with_an_unbounded_loop_goes_stale(self):
        _open_ledger()
        item_id = _create()
        _report(item_id, "progress", summary="waiting on CI")
        item = work_ledger.read_work_item(CONDUCTOR, item_id)
        assert item is not None
        item.last_report_at = "2000-01-01T00:00:00+00:00"
        unbounded = _Service(_Loop("chat-1", max_cycles=0, max_runtime_secs=0))
        bounded = _Service(_Loop("chat-1"))
        looping = lw.worker_looping(unbounded, "chat-1")
        assert work_ledger.is_stale(item, worker_running=False, worker_looping=looping) is True
        looping = lw.worker_looping(bounded, "chat-1")
        assert work_ledger.is_stale(item, worker_running=False, worker_looping=looping) is False

    def test_the_ledger_key_fold_finds_a_colon_prefixed_spelling(self):
        assert lw.worker_looping(_Service(_Loop("chat-1")), "dashboard:chat-1") is True

    def test_another_sessions_loop_does_not_count(self):
        assert lw.worker_looping(_Service(_Loop("chat-2")), "chat-1") is False

    def test_unknown_reads_as_not_alive(self):
        class _Broken:
            def get_by_slot(self, _key):
                raise RuntimeError("store unreadable")

        assert lw.worker_looping(None, "chat-1") is False
        assert lw.worker_looping(_Service(_Loop("chat-1")), "") is False
        assert lw.worker_looping(object(), "chat-1") is False
        assert lw.worker_looping(_Broken(), "chat-1") is False


def test_every_item_closed_ends_the_watch_once_the_conductor_is_idle():
    """A closed board ends the watch, but never under the conductor's own turn.

    While the conductor's session owns current or queued work the tick is quiet: the
    turn that closed the last item may still open the next. Once it is idle the
    board is one TERMINAL. An empty ledger (a watch armed before the first item)
    says nothing at all.
    """
    from kiro_crew import irq
    from kiro_crew.probes import work_ledger as probe_module

    _open_ledger()
    assert _observe(_probe(), _ctx()).observations == []
    item = _create()
    work_ledger.apply_conductor_action(CONDUCTOR, "verdict", item_id=item, verdict="pass")
    work_ledger.apply_conductor_action(
        CONDUCTOR, "close", item_id=item, state="accepted", decision="verified"
    )
    assert _observe(_probe(running=True), _ctx()).observations == []
    closed = _observe(_probe(), _ctx())
    assert [o.severity for o in closed.observations] == [irq.Severity.TERMINAL]
    assert closed.observations[0].key == probe_module.ACCEPTED_KEY
    assert "every item is closed and accepted (1 total)" in closed.observations[0].brief


def test_a_rejected_or_abandoned_board_says_it_did_not_finish_well():
    """A closed item ended accepted, rejected or abandoned; only the first met its bar."""
    from kiro_crew import irq
    from kiro_crew.probes import work_ledger as probe_module

    for state in ("rejected", "abandoned"):
        _open_ledger()
        item = _create()
        work_ledger.apply_conductor_action(
            CONDUCTOR, "close", item_id=item, state=state, decision="not met"
        )
        tick = _observe(_probe(), _ctx())
        assert [o.severity for o in tick.observations] == [irq.Severity.TERMINAL], state
        assert tick.observations[0].key == probe_module.CLOSED_KEY, state


def test_one_unaccepted_item_decides_the_whole_board_did_not_finish_well():
    from kiro_crew.probes import work_ledger as probe_module

    _open_ledger()
    good, bad = _create(), _create()
    work_ledger.apply_conductor_action(CONDUCTOR, "verdict", item_id=good, verdict="pass")
    work_ledger.apply_conductor_action(
        CONDUCTOR, "close", item_id=good, state="accepted", decision="verified"
    )
    work_ledger.apply_conductor_action(
        CONDUCTOR, "close", item_id=bad, state="rejected", decision="not met"
    )
    tick = _observe(_probe(), _ctx())
    assert [o.key for o in tick.observations] == [probe_module.CLOSED_KEY]
    # The count is in the text, so the end says which way it went without a re-read.
    assert "1 accepted of 2" in tick.observations[0].brief


def test_the_accepted_state_name_is_pinned_to_the_store_vocabulary():
    """A rename in the store must fail HERE, not silently fail every ledger.

    ``ACCEPTED_STATE`` is compared against ``item.state``, so a store that renamed
    its success state would make the comparison never hold and every finished ledger
    read as a failure -- a silent, plausible-looking wrong answer.
    """
    from kiro_crew.probes import work_ledger as probe_module

    assert probe_module.ACCEPTED_STATE in work_ledger.TERMINAL_ITEM_STATES
    assert probe_module.ACCEPTED_STATE in work_ledger.ITEM_STATES


class TestWorkerRunning:
    """The one hop the probe cannot make for itself, exercised without a gateway.

    The gateway binds this to its dashboard state and passes the result in, so this
    is where the two-spelling lookup and every unreadable case are pinned.
    """

    class _Slot:
        """Shaped like the real slot, which answers ``turn_running``.

        Deliberately not a looser double: a double that omits the attribute the
        resolver reads would let production code be shaped around the test rather
        than the other way round, which is how a fallback nothing reaches gets
        written.
        """

        def __init__(self, turn_running: bool) -> None:
            self.turn_running = turn_running

    class _Table:
        def __init__(self, slots: dict) -> None:
            self.slots = slots

        def get_slot(self, key):
            return self.slots.get(key)

    def test_a_bare_key_reports_its_running_flag(self):
        table = self._Table({"chat-9": self._Slot(True)})
        assert lw.worker_running(table, "chat-9") is True

    def test_an_idle_slot_is_not_running(self):
        table = self._Table({"chat-9": self._Slot(False)})
        assert lw.worker_running(table, "chat-9") is False

    def test_the_prefixed_spelling_is_found_too(self):
        # A dashboard slot is registered under the prefixed key as well as the bare
        # one; missing this spelling would read every dashboard worker as idle.
        table = self._Table({"dashboard_chat-9": self._Slot(True)})
        assert lw.worker_running(table, "chat-9") is True

    def test_an_unknown_key_is_not_running(self):
        assert lw.worker_running(self._Table({}), "chat-9") is False

    def test_no_table_and_no_key_are_not_running(self):
        assert lw.worker_running(None, "chat-9") is False
        assert lw.worker_running(self._Table({}), "") is False

    def test_a_table_without_the_reader_is_not_running(self):
        assert lw.worker_running(object(), "chat-9") is False

    def test_a_raising_lookup_is_not_running_rather_than_an_error(self):
        class _Angry:
            def get_slot(self, key):
                raise RuntimeError("slot table is mid-write")

        assert lw.worker_running(_Angry(), "chat-9") is False

    class _RealShapedSlot:
        """Both predicates, as the real slot has them.

        ``running`` on a real slot is the admission predicate, and its own docstring
        says to use ``turn_running`` for execution. This double carries both so a test can pin
        that the resolver reads the right one when they disagree.
        """

        def __init__(self, turn_running: bool, running: bool) -> None:
            self.turn_running = turn_running
            self.running = running

    def test_a_paused_stage_is_idle_even_though_admission_says_running(self):
        """The case that decides whether a stalled worker is ever reported.

        A paused stage leaves the boundary armed, so ``running`` is true while no turn
        is executing. Reading it would mark the worker live and SUPPRESS its stall
        wake, which is the one direction this module's docstring forbids an uncertain
        liveness from taking.
        """
        table = self._Table({"chat-9": self._RealShapedSlot(turn_running=False, running=True)})
        assert lw.worker_running(table, "chat-9") is False

    def test_an_executing_turn_is_running(self):
        table = self._Table({"chat-9": self._RealShapedSlot(turn_running=True, running=True)})
        assert lw.worker_running(table, "chat-9") is True

    def test_a_slot_that_does_not_answer_at_all_is_idle_not_busy(self):
        # No fallback to any other attribute: an unknown liveness must never SUPPRESS
        # a stall wake, so a slot object that answers nothing reads as idle.
        assert lw.worker_running(self._Table({"chat-9": object()}), "chat-9") is False


def test_a_merged_pull_request_and_an_all_accepted_board_are_the_terminal_successes():
    # The driver records success or blocked from the probe's own terminal keys. A
    # board closed short (rejected or abandoned) ended, but not well. The package
    # spells the ledger keys as literals, so they are held to the probe's here.
    from kiro_crew import probes
    from kiro_crew.probes import work_ledger as probe_module

    assert probes.terminal_succeeded((probe_module.ACCEPTED_KEY,)) is True
    assert probes.terminal_succeeded((probe_module.CLOSED_KEY,)) is False
    assert probes.LEDGER_FINISHED_KEYS == {probe_module.ACCEPTED_KEY, probe_module.CLOSED_KEY}
    assert probes.terminal_succeeded(("merged",)) is True
    assert probes.terminal_succeeded(("closed",)) is False
    # Empty or unusable keys mean "ended, not necessarily well", which is what
    # irq.Verdict already documents for an unattributable end.
    assert probes.terminal_succeeded(()) is False
    assert probes.terminal_succeeded(None) is False


def test_the_remembered_token_bound_covers_what_one_window_can_charge():
    """A bound below the budget re-charges evicted tokens and empties it early."""
    from kiro_crew.probes import work_ledger as probe_module

    assert lw._MAX_REMEMBERED_TOKENS >= lw.MAX_WAKES_PER_ITEM_PER_HOUR
    # The seen set must hold every token the probe can still re-read: one per report
    # in the tail, plus the newest silence.
    assert lw._MAX_REMEMBERED_TOKENS >= probe_module._EVENT_TAIL + 1


def test_an_unreadable_item_cannot_terminate_the_watch():
    from kiro_crew import irq

    _open_ledger()
    closed = _create(title="finished")
    torn = _create(title="still open, and unreadable")
    work_ledger.apply_conductor_action(CONDUCTOR, "verdict", item_id=closed, verdict="pass")
    work_ledger.apply_conductor_action(
        CONDUCTOR, "close", item_id=closed, state="accepted", decision="verified"
    )
    # The OPEN item's file is damaged. list_work_items skips it so one torn file
    # cannot hide the rest, which leaves every item this tick can read closed --
    # and a watch that trusted that would deactivate with live work outstanding.
    work_ledger.item_path(CONDUCTOR, torn).write_text("{ not json", encoding="utf-8")
    tick = _observe(_probe(), _ctx())
    assert [o for o in tick.observations if o.severity is irq.Severity.TERMINAL] == []


def test_no_config_switch_gates_the_wake():
    import inspect

    # The gate has no kill switch, and this asserts the SUBTRACTION rather than the
    # absence of a line: arming is already opt-in (a conductor must ask for the
    # subject by name) and a loop is already stoppable, so a third off-position was
    # a setting with one consumer -- and the one it had never read a persisted
    # value, because no loader hydration line was ever written for it. Two review
    # lanes asked for the removal on those grounds.
    from kiro_crew import ledger_wake as module
    from kiro_crew import probes as probes_module
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    assert not hasattr(module, "enabled")
    assert not hasattr(KiroCrewConfig, "ledger_wake")
    assert "enabled" not in inspect.signature(WorkLedgerProbe.__init__).parameters
    assert "enabled" not in inspect.signature(probes_module.build).parameters


def test_a_wake_whose_charge_cannot_be_recorded_is_refused(monkeypatch):
    """Waking on an unrecorded charge removes the ceiling instead of stretching it.

    An unwritable rate file is not one lost wake. Every later tick reads an unspent
    budget from the same file, so the item is authorized again on every tick with
    nothing counting them. Refusing costs the conductor its event-driven wakes while
    the file cannot be written, and its plain timer still runs the goal.
    """
    _open_ledger()
    item = _create()
    _report(item, "blocked", summary="stuck")
    monkeypatch.setattr(lw, "note_wake", lambda *_args, **_kwargs: False)
    tick = _observe(_probe(), _ctx())
    assert [o for o in tick.observations if item in o.brief] == []
    # The epoch still advances, so the board is current and the wake folds into the
    # next delivered one rather than being lost.
    assert tick.epoch


def test_the_budget_counts_distinct_wakes_rather_than_re_reads():
    for index in range(lw.MAX_WAKES_PER_ITEM_PER_HOUR):
        assert lw.within_rate_limit(CONDUCTOR, ITEM) is True
        lw.note_wake(CONDUCTOR, ITEM, token=f"e{index}")
    # Budget spent: a NEW wake folds forward.
    assert lw.within_rate_limit(CONDUCTOR, ITEM) is False
    # A wake already charged is answered by the seen set, before the budget is asked,
    # so a re-read of an unchanged condition spends nothing.
    last = f"e{lw.MAX_WAKES_PER_ITEM_PER_HOUR - 1}"
    assert lw.already_woke(CONDUCTOR, ITEM, last) is True
    assert lw.already_woke(CONDUCTOR, ITEM, "fresh") is False
    # A different item has its own budget.
    assert lw.within_rate_limit(CONDUCTOR, OTHER_ITEM) is True


@pytest.mark.parametrize(
    "conductor", [CONDUCTOR, "member-dm:crewmate-bot:1794359705"], ids=["conductor-mode", "bot"]
)
def test_a_bot_conductor_gets_the_same_once_per_reason_filter(monkeypatch, conductor):
    """A Bot conductor arms the same ``watch="work-ledger"`` probe on its own slot,
    so the repeat and stall rules hold for it exactly as for conductor mode."""
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    monkeypatch.setattr(work_ledger, "is_stale", lambda _item, **_kw: True)
    clock = _store_clock(monkeypatch)
    work_ledger.ensure_conductor(conductor, goal="g")
    item = str(
        work_ledger.apply_conductor_action(
            conductor, "create", title="t", acceptance={"kind": "human_approval"}
        )["item"].item_id
    )

    def briefs() -> list[str]:
        probe = WorkLedgerProbe()
        ctx = _ctx(conductor)
        probe.identity(ctx)
        return [o.brief for o in probe.observe(ctx).observations if item in o.brief]

    work_ledger.apply_worker_report(
        conductor, item, status="blocked", summary="a", reason="needs_human"
    )
    assert any("status=blocked" in b for b in briefs())
    clock.advance(60)
    work_ledger.apply_conductor_action(conductor, "decide", item_id=item, decision="wait")
    clock.advance(60)
    work_ledger.apply_worker_report(
        conductor, item, status="blocked", summary="b", reason="needs_human"
    )
    clock.advance(60)
    assert briefs() == [], "the same cause across a decide, and the same stall, are no news"
    work_ledger.apply_worker_report(conductor, item, status="progress", summary="p1")
    assert [b for b in briefs() if "status=blocked" in b] == []
    clock.advance(60)
    work_ledger.apply_worker_report(conductor, item, status="progress", summary="p2")
    assert briefs() == [], "a second progress is neither a repeat wake nor a new stall"


def test_last_activity_reads_the_newest_event_on_disk(monkeypatch):
    """The patrol backstop's measure, read from a real ledger: create, report, close.

    Every item write stamps its event, so each one moves the answer, a closed item's
    close included. No ledger answers ``None``.
    """
    from datetime import datetime

    from kiro_crew.probes import work_ledger as probe

    stamp = {"now": "2029-12-31T00:00:00+00:00"}
    monkeypatch.setattr(work_ledger, "_now_iso", lambda: stamp["now"])
    assert probe.last_activity_ts(CONDUCTOR) is None
    _open_ledger()
    first = _create()
    assert probe.last_activity_ts(CONDUCTOR) == datetime.fromisoformat(stamp["now"]).timestamp()

    stamp["now"] = "2030-01-01T00:00:00+00:00"
    _report(first, "progress")
    assert probe.last_activity_ts(CONDUCTOR) == datetime.fromisoformat(stamp["now"]).timestamp()

    stamp["now"] = "2030-01-02T00:00:00+00:00"
    work_ledger.apply_conductor_action(CONDUCTOR, "close", item_id=first, state="abandoned")
    assert probe.last_activity_ts(CONDUCTOR) == datetime.fromisoformat(stamp["now"]).timestamp()
