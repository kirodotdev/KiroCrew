"""A YOLO turn-off whose record delete the disk refuses says the change may not be saved.

The off is in force in memory either way. When the kept record is still on disk, a
restart reads it back, so the off's answer must carry ``kept_grants.NOT_SAVED``
instead of confirming the change for good. When the delete holds (the normal case),
the answer is unchanged.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from kiro_crew import kept_grants, kept_yolo
from kiro_crew import safety_override as so
from kiro_crew.dashboard import token_secret


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(token_secret, "_SECRET", None)
    monkeypatch.setattr(token_secret, "_EPHEMERAL_SECRET", None)
    monkeypatch.setattr(so, "_breadcrumb_path", lambda: tmp_path / "last_grant.json")
    monkeypatch.setattr(so, "_enqueue_job", lambda job: job())
    monkeypatch.setattr(so, "sel", MagicMock())
    _new_process()
    yield tmp_path
    _new_process()


def _new_process() -> None:
    kept_grants._reset_for_tests()
    kept_yolo._reset_for_tests()
    so.reset_singleton()


def _record(home: Path) -> Path:
    return home / kept_grants.KEPT_GRANTS_LEAF / kept_grants.YOLO_RECORD


def _armed_with_record(home: Path) -> None:
    kept_yolo.restore_at_boot()
    assert (
        so.safety_override()
        .activate("dashboard", ttl=600)  # flake-ok: a grant lifetime, not a wait
        .active
    )
    assert _record(home).exists()


def _refuse_unlink(monkeypatch: pytest.MonkeyPatch) -> None:
    def _refused(path: Path) -> None:
        raise PermissionError(13, "held open by another process", str(path))

    monkeypatch.setattr(kept_grants, "_remove", _refused)


async def _off_reply() -> str:
    from kiro_crew.messaging import commands

    return await commands.run_yolo_command(
        "off",
        source="telegram",
        caller="telegram:1",
        caller_is_owner=True,
        phrasing=commands.YOLO_PHRASING_PLAIN,
    )


class TestARefusedDelete:
    def test_drop_record_says_the_record_is_left(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _armed_with_record(home)
        _refuse_unlink(monkeypatch)
        assert kept_yolo.drop_record() is False
        assert _record(home).exists()

    @pytest.mark.asyncio
    async def test_settle_reports_not_saved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _armed_with_record(home)
        _refuse_unlink(monkeypatch)
        so.safety_override().deactivate("dashboard")
        assert not so.safety_override().is_active()
        assert await kept_grants.settle() is False

    @pytest.mark.asyncio
    async def test_the_off_answer_carries_not_saved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.messaging import commands

        monkeypatch.setattr(commands, "sel", lambda: MagicMock())
        _armed_with_record(home)
        _refuse_unlink(monkeypatch)
        reply = await _off_reply()
        assert kept_grants.NOT_SAVED in reply
        assert not so.safety_override().is_active()

    @pytest.mark.asyncio
    async def test_a_later_delete_that_holds_clears_the_warning(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _armed_with_record(home)
        with monkeypatch.context() as mp:
            _refuse_unlink(mp)
            assert kept_yolo.drop_record() is False
        assert await kept_grants.settle() is False
        assert kept_yolo.drop_record() is True
        assert await kept_grants.settle() is True

    @pytest.mark.asyncio
    async def test_any_later_delete_that_holds_clears_the_warning(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _armed_with_record(home)
        with monkeypatch.context() as mp:
            _refuse_unlink(mp)
            so.safety_override().deactivate("dashboard")
        assert await kept_grants.settle() is False
        # A later sync with no grant deletes the record through the store.
        assert kept_grants.remove_record(kept_grants.YOLO_RECORD) is True
        assert await kept_grants.settle() is True


class TestNormalOffKeepsWorking:
    def test_off_removes_the_record_and_boot_restores_nothing(self, home: Path) -> None:
        _armed_with_record(home)
        so.safety_override().deactivate("dashboard")
        assert not _record(home).exists()
        _new_process()
        assert kept_yolo.restore_at_boot() is None

    @pytest.mark.asyncio
    async def test_the_off_answer_is_unchanged_when_the_delete_holds(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.messaging import commands

        monkeypatch.setattr(commands, "sel", lambda: MagicMock())
        _armed_with_record(home)
        reply = await _off_reply()
        assert reply == "🔴 YOLO OFF — tools ask for approval again."
        assert await kept_grants.settle() is True

    @pytest.mark.asyncio
    async def test_off_with_no_record_is_saved(self, home: Path) -> None:
        kept_yolo.restore_at_boot()
        so.safety_override().deactivate("dashboard")
        assert await kept_grants.settle() is True

    @pytest.mark.asyncio
    async def test_a_new_arm_after_a_refused_off_is_not_flagged(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _armed_with_record(home)
        with monkeypatch.context() as mp:
            _refuse_unlink(mp)
            so.safety_override().deactivate("dashboard")
        # Arming again writes a fresh record over the one the off left.
        assert (
            so.safety_override()
            .activate("dashboard", ttl=600)  # flake-ok: a grant lifetime, not a wait
            .active
        )
        assert _record(home).exists()
        assert await kept_grants.settle() is True
