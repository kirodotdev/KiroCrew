"""A store-art prewarm batch outlives the listing that started it, and its window
survives a restart.

A clone on a remote forge can take ten seconds, so a batch that had to finish while
the listing waited warmed only a handful of rows per fresh index fetch and the rest
of a long index showed no art for hours. The listing now waits
``_PREWARM_LISTING_WAIT`` and returns; the batch keeps its ``_PREWARM_CONCURRENCY``
workers until ``_PREWARM_BATCH_BUDGET``, starts no stale row once the listing is
gone, and is stopped by the next batch of the same registry. The window position is
also kept on disk, so the first batch after a restart goes on where the last one
stopped.
"""

from __future__ import annotations

import asyncio
import dataclasses
import gc
import os
import threading
import weakref
from pathlib import Path
from typing import Any

import pytest
from registry_store_art_prewarm_helpers import (
    SIBLING,
    _await_barrier,
    _entry,
    _pin_registry,
    _settled,
)

from kiro_crew.apps import registry as reg_mod
from kiro_crew.apps.registry import _TRUST_OWNER, _prewarm_owner_tier_store_assets

#: Lost-run ceiling on a prewarm call returning: only names a hang (a ``wait_for``
#: ceiling is never under 30 s), far above the short listing waits below.
_RETURN_WITHIN = 30.0


def _rows(count: int) -> list[dict[str, Any]]:
    return [
        _entry(name=f"app-{i}", gitUrl=f"{SIBLING[:-4]}-{i}.git", repo=f"{SIBLING[:-4]}-{i}.git")
        for i in range(count)
    ]


async def _returns(aw: Any, what: str) -> Any:
    try:
        return await asyncio.wait_for(aw, timeout=_RETURN_WITHIN)
    except asyncio.TimeoutError:
        pytest.fail(f"{what} did not return within {_RETURN_WITHIN:.0f}s")


async def _background_done(what: str) -> None:
    tasks = list(reg_mod._PREWARM_BACKGROUND.values())
    if tasks:
        await _settled(asyncio.gather(*tasks, return_exceptions=True), what)


class _Forge:
    """A fake fetch that records rows, tracks clones in flight, and can hold rows."""

    def __init__(self, monkeypatch, held: set[str] = frozenset()) -> None:
        self.started: list[str] = []
        self.landed: list[str] = []
        self.cancelled: list[str] = []
        self.in_flight = 0
        self.peak = 0
        self.held = set(held)
        # Rows whose clone takes a while to stop once cancelled, like a process kill.
        self.slow_stop: set[str] = set()
        self.release = asyncio.Event()
        self.moved = asyncio.Event()
        monkeypatch.setattr(reg_mod, "_fetch_owner_tier_store_assets", self._fetch)

    async def started_count(self, count: int, what: str) -> None:
        while len(self.started) < count:
            self.moved.clear()
            await _await_barrier(self.moved, what, lambda: f"started {self.started}")

    async def _fetch(self, entry: dict[str, Any], registry_name: str) -> bool:
        name = entry["name"]
        self.started.append(name)
        self.moved.set()
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            if name in self.held:
                await self.release.wait()
            else:
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            self.cancelled.append(name)
            if name in self.slow_stop:
                await asyncio.sleep(0.3)
            raise
        finally:
            self.in_flight -= 1
        self.landed.append(name)
        return True


@pytest.fixture
def owner_registry(monkeypatch):
    reg = _pin_registry(monkeypatch, _TRUST_OWNER)
    monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 0.2, raising=False)
    monkeypatch.setattr(reg_mod, "_PREWARM_BATCH_BUDGET", 3600.0)
    return reg


class TestTheBatchOutlivesTheListing:
    @pytest.mark.asyncio
    async def test_rows_behind_a_slow_clone_still_land_after_the_listing_returns(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 2)
        forge = _Forge(monkeypatch, held={"app-0"})
        rows = _rows(6)

        await _returns(
            _prewarm_owner_tier_store_assets(owner_registry, rows), "the listing's prewarm"
        )

        assert "app-0" not in forge.landed, "the listing returned while app-0 still cloned"
        assert forge.cancelled == [], "the listing's wait cancels no clone"
        forge.release.set()
        await _background_done("the background batch")
        assert sorted(forge.landed) == [r["name"] for r in rows]
        assert forge.peak <= 2, "the batch never runs more clones than its width"
        assert reg_mod._read_prewarm_budget_mark(rows[0]) is None

    @pytest.mark.asyncio
    async def test_the_batch_budget_still_stops_the_background_batch_and_marks_the_row(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 0.1, raising=False)
        # The budget counts the row scan too, so it leaves the scan ample room.
        monkeypatch.setattr(reg_mod, "_PREWARM_BATCH_BUDGET", 3.0)
        forge = _Forge(monkeypatch, held={"app-0"})
        rows = _rows(1)

        assert (
            await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "prewarm") == 0
        )
        await forge.started_count(1, "the held clone")
        assert forge.cancelled == []
        await _background_done("the background batch reaching its budget")

        assert forge.cancelled == ["app-0"]
        assert reg_mod._read_prewarm_budget_mark(rows[0]) is not None
        assert reg_mod._PREWARM_BACKGROUND == {}

    @pytest.mark.asyncio
    async def test_no_stale_row_is_started_once_the_listing_is_gone(
        self, monkeypatch, owner_registry
    ):
        """An explicit refresh ages every manifest, so every row with art reads as
        stale; past the listing's wait those rows wait for the next batch instead of
        re-cloning the whole index in the background."""
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        rows = _rows(3)
        stale = {"app-1", "app-2"}
        monkeypatch.setattr(reg_mod, "_stale_row_art_present", lambda e: e["name"] in stale)
        forge = _Forge(monkeypatch, held={"app-0"})

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "prewarm")
        forge.release.set()
        await _background_done("the background batch")

        assert forge.started == ["app-0"]

    @pytest.mark.asyncio
    async def test_stale_rows_run_while_the_listing_waits_negative_control(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 3600.0, raising=False)
        rows = _rows(3)
        monkeypatch.setattr(reg_mod, "_stale_row_art_present", lambda e: e["name"] != "app-0")
        forge = _Forge(monkeypatch)

        assert (
            await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "prewarm") == 3
        )
        assert forge.started == ["app-0", "app-1", "app-2"]


class TestOneBatchPerRegistry:
    @pytest.mark.asyncio
    async def test_the_next_batch_stops_the_background_one_without_marking_it(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 2)
        forge = _Forge(monkeypatch, held={"app-0", "app-1"})
        rows = _rows(2)

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "batch 1")
        await forge.started_count(2, "batch 1's held clones")
        (first,) = reg_mod._PREWARM_BACKGROUND.values()

        forge.held.clear()
        await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "batch 2")
        await _settled(asyncio.gather(first, return_exceptions=True), "the stopped batch")
        await _background_done("batch 2")
        assert sorted(forge.landed) == ["app-0", "app-1"], "batch 2 lands both rows"

        assert first.cancelled()
        assert sorted(forge.cancelled) == ["app-0", "app-1"]
        assert forge.peak <= 2, "the two batches never clone side by side"
        assert all(reg_mod._read_prewarm_budget_mark(row) is None for row in rows)

    @pytest.mark.asyncio
    async def test_a_batch_started_while_another_listing_waits_stops_it(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 2)
        monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 3600.0, raising=False)
        forge = _Forge(monkeypatch, held={"app-0", "app-1"})
        rows = _rows(2)

        first = asyncio.ensure_future(_prewarm_owner_tier_store_assets(owner_registry, rows))
        await forge.started_count(2, "the first batch's clones")
        second = asyncio.ensure_future(_prewarm_owner_tier_store_assets(owner_registry, rows))
        assert await _returns(first, "the first listing, its batch stopped") == 0
        await forge.started_count(4, "the second batch's clones")
        forge.release.set()

        assert await _returns(second, "the second listing") == 2
        assert sorted(forge.cancelled) == ["app-0", "app-1"]
        assert forge.peak <= 2, "the two batches never clone side by side"

    @pytest.mark.asyncio
    async def test_the_new_batch_waits_for_every_old_clone_to_stop(
        self, monkeypatch, owner_registry
    ):
        """A replaced batch's gather settles only once each of its workers has
        unwound, so a clone that is slow to stop never overlaps the new pool."""
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 2)
        forge = _Forge(monkeypatch, held={"app-0", "app-1"})
        forge.slow_stop.add("app-1")
        rows = _rows(2)

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "batch 1")
        await forge.started_count(2, "batch 1's held clones")
        forge.held.clear()
        await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "batch 2")
        await _background_done("batch 2")

        assert sorted(forge.cancelled) == ["app-0", "app-1"]
        assert forge.peak <= 2, "a replacement clone ran beside an old one still stopping"

    @pytest.mark.asyncio
    async def test_a_third_batch_waits_for_the_first_pool_to_stop(
        self, monkeypatch, owner_registry
    ):
        """A batch replaced while it still waits on the pool before it keeps waiting,
        so the next batch's wait covers that older pool too."""
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 2)
        forge = _Forge(monkeypatch, held={"app-0", "app-1"})
        forge.slow_stop.add("app-1")
        rows = _rows(2)

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "batch A")
        await forge.started_count(2, "batch A's held clones")
        forge.held.clear()
        second = asyncio.ensure_future(_prewarm_owner_tier_store_assets(owner_registry, rows))
        await asyncio.sleep(0)  # batch B registers its owner, which waits on batch A
        await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "batch C")
        await _returns(second, "batch B")
        await _background_done("batch C")

        assert forge.peak <= 2, "batch C cloned beside batch A's clone still stopping"
        assert sorted(forge.landed) == ["app-0", "app-1"]

    @pytest.mark.asyncio
    async def test_an_owner_cancelled_before_it_runs_leaves_no_worker(
        self, monkeypatch, owner_registry
    ):
        """The owner is registered before the row scan and the workers exist, so
        stopping it before its first step leaves nothing cloning."""
        monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 3600.0, raising=False)
        forge = _Forge(monkeypatch)

        listing = asyncio.ensure_future(_prewarm_owner_tier_store_assets(owner_registry, _rows(2)))
        await asyncio.sleep(0)  # the listing registers its owner; the owner has not run
        reg_mod._stop_background_prewarm("official")

        assert await _returns(listing, "the listing whose owner was stopped") == 0
        assert forge.started == [], "a stopped owner started a clone"

    @pytest.mark.asyncio
    async def test_a_fresh_empty_index_stops_the_background_batch(
        self, monkeypatch, owner_registry
    ):
        forge = _Forge(monkeypatch, held={"app-0"})
        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(1)), "batch 1")
        await forge.started_count(1, "batch 1's held clone")
        (first,) = reg_mod._PREWARM_BACKGROUND.values()

        assert await _prewarm_owner_tier_store_assets(owner_registry, []) == 0
        await _settled(asyncio.gather(first, return_exceptions=True), "the stopped batch")

        assert first.cancelled()
        assert forge.cancelled == ["app-0"]

    @pytest.mark.asyncio
    async def test_an_older_scan_does_not_replace_a_newer_batch(self, monkeypatch, owner_registry):
        """A listing still examining its rows when a fresher fetch of the same
        registry starts its batch gives up, and the fresher batch keeps running."""
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        loop = asyncio.get_running_loop()
        reached = asyncio.Event()
        gate = threading.Event()
        real_mark = reg_mod._read_prewarm_budget_mark

        def _mark(entry):
            if entry["name"] == "old-0":
                loop.call_soon_threadsafe(reached.set)
                gate.wait(_RETURN_WITHIN)
            return real_mark(entry)

        monkeypatch.setattr(reg_mod, "_read_prewarm_budget_mark", _mark)
        forge = _Forge(monkeypatch, held={"app-0"})
        old_rows = [dict(r, name="old-0") for r in _rows(1)]

        older = asyncio.ensure_future(_prewarm_owner_tier_store_assets(owner_registry, old_rows))
        try:
            await _await_barrier(reached, "the older scan parked mid-window")
            await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(1)), "newer")
            (newer,) = reg_mod._PREWARM_BACKGROUND.values()
        finally:
            gate.set()

        assert await _returns(older, "the older scan") == 0
        assert not newer.done(), "the older scan cancelled the newer batch"
        assert "old-0" not in forge.started
        forge.release.set()
        await _background_done("the newer batch")
        assert forge.landed == ["app-0"]


class TestTheDeadlineCoversTheScan:
    @pytest.mark.asyncio
    async def test_a_scan_past_the_deadline_is_stopped_and_clones_nothing(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 3600.0, raising=False)
        monkeypatch.setattr(reg_mod, "_PREWARM_BATCH_BUDGET", 0.3)
        gate = threading.Event()

        def _stalled_claims(name):
            gate.wait(_RETURN_WITHIN)
            return (False, [])

        monkeypatch.setattr(reg_mod, "_prewarm_foreign_claims", _stalled_claims)
        forge = _Forge(monkeypatch)
        try:
            fetched = await _returns(
                _prewarm_owner_tier_store_assets(owner_registry, _rows(2)), "the prewarm"
            )
        finally:
            gate.set()

        assert fetched == 0
        assert forge.started == [], "a scan past the deadline started a clone"


class TestAGatewayStopEndsTheBackgroundBatch:
    @pytest.mark.asyncio
    async def test_the_pre_exec_stops_cancel_a_held_background_clone(
        self, monkeypatch, owner_registry
    ):
        """The exit and in-place restart paths run the pre-exec stops; the prewarm's
        stop cancels a batch the listing already left, so its clone is killed and
        its scratch checkout removed by the clone's own cancel handler."""
        from kiro_crew import pre_exec_stops

        monkeypatch.setattr(pre_exec_stops, "_stops", {})
        forge = _Forge(monkeypatch, held={"app-0"})

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(1)), "prewarm")
        await forge.started_count(1, "the held clone")
        (owner,) = reg_mod._PREWARM_BACKGROUND.values()

        await _returns(pre_exec_stops.run_pre_exec_stops(occasion="exit"), "the pre-exec stops")

        assert forge.cancelled == ["app-0"]
        assert owner.cancelled()
        assert reg_mod._PREWARM_BACKGROUND == {}
        assert reg_mod._PREWARM_OWNERS == {}
        assert reg_mod._read_prewarm_budget_mark(_rows(1)[0]) is None, "a stop marks no row"

    @pytest.mark.asyncio
    async def test_the_stop_removes_the_held_clone_scratch_checkout(
        self, monkeypatch, owner_registry
    ):
        """With the real fetch, the cancelled clone's scratch checkout is gone once
        the stops return."""
        from kiro_crew import pre_exec_stops

        monkeypatch.setattr(pre_exec_stops, "_stops", {})
        parked = asyncio.Event()
        dests: list[Any] = []

        async def _held_clone(git_url, branch, dest, log_lines, **kw):
            dests.append(dest)
            parked.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(reg_mod, "_git_fetch_branch", _held_clone)

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(1)), "prewarm")
        await _await_barrier(parked, "the clone parked")
        await _returns(pre_exec_stops.run_pre_exec_stops(occasion="exit"), "the pre-exec stops")

        (dest,) = dests
        scratch = Path(dest).parent
        assert scratch.name.startswith("kirocrew-store-art-"), scratch
        assert not scratch.exists(), "the scratch checkout outlived the stop"

    def test_the_stop_is_registered_when_the_registry_is_imported(self):
        """A restart that begins before the first owner exists still closes the
        prewarm, because importing the registry registers the stop."""
        import subprocess
        import sys

        probe = (
            "import kiro_crew.apps.registry\n"
            "from kiro_crew import pre_exec_stops\n"
            "print('Store art prewarm' in pre_exec_stops._stops)\n"
        )
        src = Path(reg_mod.__file__).resolve().parents[2]
        out = subprocess.run(
            [sys.executable, "-c", probe],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=src,
            env={**os.environ, "PYTHONPATH": str(src)},
            timeout=_RETURN_WITHIN * 2,  # flake-ok: half the test deadline, names a hang
        )
        assert out.stdout.strip().splitlines()[-1:] == ["True"], out.stderr[-2000:]

    @pytest.mark.asyncio
    async def test_a_stop_during_a_replacement_still_waits_for_the_old_clone(
        self, monkeypatch, owner_registry
    ):
        """An owner a refresh already cancelled is not cancelled again by the stop,
        so the stop returns only once that owner's clone has stopped."""
        from kiro_crew import pre_exec_stops

        monkeypatch.setattr(pre_exec_stops, "_stops", {})
        forge = _Forge(monkeypatch, held={"app-0"})
        forge.slow_stop.add("app-0")
        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(1)), "batch 1")
        await forge.started_count(1, "the held clone")
        reg_mod._stop_background_prewarm("official")  # a refresh replaces the batch
        await asyncio.sleep(0)  # the owner starts settling its cancelled clone

        await _returns(pre_exec_stops.run_pre_exec_stops(occasion="restart"), "the stops")

        assert forge.cancelled == ["app-0"]
        assert forge.in_flight == 0, "the stop returned while the old clone still stopped"

    @pytest.mark.asyncio
    async def test_a_cancelled_listing_does_not_cut_a_replaced_owners_cleanup(
        self, monkeypatch, owner_registry
    ):
        """The listing's own cancel path does not cancel an owner a refresh already
        cancelled, so that owner still waits for its clone to stop."""
        monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 3600.0, raising=False)
        forge = _Forge(monkeypatch, held={"app-0"})
        forge.slow_stop.add("app-0")
        listing = asyncio.ensure_future(_prewarm_owner_tier_store_assets(owner_registry, _rows(1)))
        await forge.started_count(1, "the held clone")
        (owner,) = reg_mod._PREWARM_BACKGROUND.values()
        reg_mod._stop_background_prewarm("official")  # a refresh replaces the batch
        await asyncio.sleep(0)  # the owner starts settling its cancelled clone
        listing.cancel()
        await _settled(asyncio.gather(listing, return_exceptions=True), "the listing")
        await _settled(asyncio.gather(owner, return_exceptions=True), "the owner")

        assert forge.in_flight == 0, "the owner ended while its clone still stopped"

    @pytest.mark.asyncio
    async def test_no_new_batch_starts_after_the_stop(self, monkeypatch, owner_registry):
        from kiro_crew import pre_exec_stops

        monkeypatch.setattr(pre_exec_stops, "_stops", {})
        forge = _Forge(monkeypatch, held={"app-0"})
        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(1)), "batch 1")
        await forge.started_count(1, "the held clone")
        await _returns(pre_exec_stops.run_pre_exec_stops(occasion="restart"), "the stops")

        forge.held.clear()
        assert (
            await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(2)), "late") == 0
        )
        assert forge.started == ["app-0"], "a batch started after the restart stop ran"
        assert reg_mod._PREWARM_OWNERS == {}

    @pytest.mark.asyncio
    async def test_the_stop_has_nothing_to_do_once_the_batch_finished(
        self, monkeypatch, owner_registry
    ):
        from kiro_crew import pre_exec_stops

        monkeypatch.setattr(pre_exec_stops, "_stops", {})
        monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 3600.0, raising=False)
        forge = _Forge(monkeypatch)

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(1)), "prewarm")
        await _returns(pre_exec_stops.run_pre_exec_stops(occasion="exit"), "the pre-exec stops")

        assert forge.landed == ["app-0"] and forge.cancelled == []


class TestTheBackgroundRereadsWhatMayHaveChanged:
    @pytest.mark.asyncio
    async def test_an_installed_row_with_cached_art_is_not_started_in_the_background(
        self, monkeypatch, owner_registry, tmp_path
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        installed = tmp_path / "installed.json"
        installed.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(reg_mod, "_installed_manifest_cache_path", lambda e: installed)
        monkeypatch.setattr(reg_mod, "_stale_row_art_present", lambda e: e["name"] == "app-1")
        forge = _Forge(monkeypatch, held={"app-0"})

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(2)), "prewarm")
        forge.release.set()
        await _background_done("the background batch")

        assert forge.started == ["app-0"]

    @pytest.mark.asyncio
    async def test_a_row_a_sibling_claimed_meanwhile_is_not_cloned(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        rows = _rows(2)
        claimed: list[str] = []
        monkeypatch.setattr(reg_mod, "_prewarm_foreign_claims", lambda name: (False, claimed))
        forge = _Forge(monkeypatch, held={"app-0"})

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "prewarm")
        await forge.started_count(1, "the held clone")
        claimed.append(rows[1]["repo"])
        forge.release.set()
        await _background_done("the background batch")

        assert forge.started == ["app-0"]

    @pytest.mark.asyncio
    async def test_a_revoked_owner_tier_stops_background_clones(self, monkeypatch, owner_registry):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        tier = [_TRUST_OWNER]
        monkeypatch.setattr(reg_mod, "_registry_trust_tier_of", lambda reg: tier[0])
        forge = _Forge(monkeypatch, held={"app-0"})

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(2)), "prewarm")
        await forge.started_count(1, "the held clone")
        tier[0] = "index"
        forge.release.set()
        await _background_done("the background batch")

        assert forge.started == ["app-0"]

    @pytest.mark.asyncio
    async def test_a_registry_repointed_meanwhile_clones_nothing_more(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        forge = _Forge(monkeypatch, held={"app-0"})

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(2)), "prewarm")
        await forge.started_count(1, "the held clone")
        repointed = dataclasses.replace(owner_registry, repo="https://elsewhere.example/x.git")
        monkeypatch.setattr(reg_mod, "_effective_registries", lambda: [repointed])
        forge.release.set()
        await _background_done("the background batch")

        assert forge.started == ["app-0"]

    @pytest.mark.asyncio
    async def test_a_row_warmed_meanwhile_is_not_cloned_again(self, monkeypatch, owner_registry):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        forge = _Forge(monkeypatch, held={"app-0"})

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(2)), "prewarm")
        await forge.started_count(1, "the held clone")
        monkeypatch.setattr(reg_mod, "_store_assets_warm", lambda e, m: e["name"] == "app-1")
        forge.release.set()
        await _background_done("the background batch")

        assert forge.started == ["app-0"]

    @pytest.mark.asyncio
    async def test_an_unclaimed_row_is_still_cloned_negative_control(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_CONCURRENCY", 1)
        monkeypatch.setattr(reg_mod, "_prewarm_foreign_claims", lambda name: (False, []))
        forge = _Forge(monkeypatch, held={"app-0"})

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, _rows(2)), "prewarm")
        forge.release.set()
        await _background_done("the background batch")

        assert forge.started == ["app-0", "app-1"]


class TestTheBackgroundKeepsOnlyItsRows:
    @pytest.mark.asyncio
    async def test_the_full_index_is_released_while_the_workers_run(
        self, monkeypatch, owner_registry
    ):
        class _Row(dict):
            """A row that can be weakly referenced."""

        forge = _Forge(monkeypatch, held={"app-0"})
        rows = [_Row(row, description="x" * 4096) for row in _rows(2)]
        probe = weakref.ref(rows[0])

        await _returns(_prewarm_owner_tier_store_assets(owner_registry, rows), "prewarm")
        await forge.started_count(1, "the held clone")
        del rows
        gc.collect()

        assert probe() is None, "the background batch still holds the full index row"
        forge.release.set()
        await _background_done("the background batch")

    def test_the_cursor_file_name_fits_the_failure_marker_length(self, owner_registry):
        cursor = reg_mod._prewarm_cursor_path(owner_registry)
        marker = reg_mod._external_registry_failure_path(
            reg_mod._external_registry_cache_identity(owner_registry)
        )
        assert cursor.parent == marker.parent
        assert len(cursor.name) <= len(marker.name)

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
    def test_a_linked_cache_directory_is_not_written_through(self, owner_registry, tmp_path):
        from kiro_crew.config.loader import config_dir

        outside = tmp_path / "outside"
        outside.mkdir()
        cache = config_dir() / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        link = cache / "app-manifests"
        if link.exists():
            pytest.skip("the manifest cache directory already exists in this home")
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("this host cannot create a symlink")
        reg_mod._PREWARM_NEXT_ROW["official"] = 3

        reg_mod._write_prewarm_cursor(owner_registry, 3, "official")

        assert list(outside.iterdir()) == [], "the cursor was written through the link"

    def test_a_superseded_cursor_write_does_not_land(self, owner_registry):
        reg_mod._PREWARM_NEXT_ROW["official"] = 7
        reg_mod._write_prewarm_cursor(owner_registry, 3, "official")
        assert not reg_mod._prewarm_cursor_path(owner_registry).exists()

        reg_mod._write_prewarm_cursor(owner_registry, 7, "official")
        assert reg_mod._read_prewarm_cursor(owner_registry) == 7


class TestTheWindowSurvivesARestart:
    @staticmethod
    def _examined(monkeypatch) -> list[str]:
        examined: list[str] = []
        # No clone is held here, so the listing waits the whole batch: every read below
        # happens after the owner finished, however slow the scan.
        monkeypatch.setattr(reg_mod, "_PREWARM_LISTING_WAIT", 3600.0, raising=False)
        monkeypatch.setattr(reg_mod, "_read_manifest_cache", lambda entry: {"name": entry["name"]})

        def _warm(entry, manifest):
            examined.append(entry["name"])
            return True

        monkeypatch.setattr(reg_mod, "_store_assets_warm", _warm)
        return examined

    @pytest.mark.asyncio
    async def test_the_first_batch_after_a_restart_goes_on_where_the_last_stopped(
        self, monkeypatch, owner_registry
    ):
        monkeypatch.setattr(reg_mod, "_PREWARM_MAX_ROWS", 3)
        examined = self._examined(monkeypatch)
        rows = _rows(7)

        await _prewarm_owner_tier_store_assets(owner_registry, rows)
        assert examined == ["app-0", "app-1", "app-2"]
        reg_mod._PREWARM_NEXT_ROW.clear()  # a restart forgets the in-memory position

        examined.clear()
        await _prewarm_owner_tier_store_assets(owner_registry, rows)
        assert examined == ["app-3", "app-4", "app-5"]

    @pytest.mark.asyncio
    async def test_an_index_that_fits_drops_the_file(self, monkeypatch, owner_registry):
        monkeypatch.setattr(reg_mod, "_PREWARM_MAX_ROWS", 3)
        self._examined(monkeypatch)
        await _prewarm_owner_tier_store_assets(owner_registry, _rows(7))
        path = reg_mod._prewarm_cursor_path(owner_registry)
        assert path.read_text(encoding="utf-8") == "3"

        await _prewarm_owner_tier_store_assets(owner_registry, _rows(2))
        assert not path.exists()

    @pytest.mark.parametrize(
        "content", [b"abc", b"-4", b"\xff\xfe", b"9" * 64, b"\xd9\xa3"], ids=repr
    )
    def test_a_cursor_file_that_is_not_a_plain_number_reads_as_the_top(
        self, owner_registry, content
    ):
        path = reg_mod._prewarm_cursor_path(owner_registry)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        assert reg_mod._read_prewarm_cursor(owner_registry) == 0

    @pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")
    def test_a_linked_cursor_file_is_not_followed(self, owner_registry, tmp_path):
        target = tmp_path / "elsewhere"
        target.write_text("5", encoding="utf-8")
        path = reg_mod._prewarm_cursor_path(owner_registry)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.symlink_to(target)
        except OSError:
            pytest.skip("this host cannot create a symlink")
        assert reg_mod._read_prewarm_cursor(owner_registry) == 0
