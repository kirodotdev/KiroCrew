"""A YOLO turn-off whose record delete the disk refuses says the change may not be saved.

The off is in force in memory either way. When the kept record is still on disk, a
restart reads it back, so the off's answer must carry ``kept_grants.NOT_SAVED``
instead of confirming the change for good. The answer reads the disk for its own
record (``kept_grants.settle(off=...)``), so an unrelated change's answer is never
warned about an earlier off. When the delete holds (the normal case), the answer is
unchanged.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from slack_handler_coverage_helpers import (  # noqa: F401 -- fixtures are requested by name
    _clean_handler_state,
    _texts,
    owner_fixture,
    sessions_fixture,
    slack_fixture,
)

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
    """The YOLO record's unlink is refused, as for a file another process holds open."""
    real = Path.unlink

    def _unlink(self: Path, *args, **kwargs) -> None:
        if self.name == kept_grants.YOLO_RECORD:
            raise PermissionError(13, "held open by another process", str(self))
        real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _unlink)


def _refuse_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every lookup of the YOLO record fails, as in a folder that can be read, not searched."""
    real_lstat, real_stat = os.lstat, os.stat

    def _guard(real):
        def _call(path, *args, **kwargs):
            if os.fspath(path).endswith(kept_grants.YOLO_RECORD):
                raise PermissionError(13, "search refused", os.fspath(path))
            return real(path, *args, **kwargs)

        return _call

    monkeypatch.setattr(os, "lstat", _guard(real_lstat))
    monkeypatch.setattr(os, "stat", _guard(real_stat))


OFF = kept_grants.YOLO_RECORD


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
        assert await kept_grants.settle(off=OFF) is False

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

    def test_a_lookup_error_is_not_read_as_removed(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _armed_with_record(home)
        _refuse_unlink(monkeypatch)
        _refuse_lookup(monkeypatch)
        assert kept_grants.remove_record(kept_grants.YOLO_RECORD) is False

    @pytest.mark.asyncio
    async def test_an_unconfirmed_absence_is_not_saved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        kept_yolo.restore_at_boot()
        _refuse_lookup(monkeypatch)
        assert await kept_grants.settle(off=OFF) is False

    @pytest.mark.asyncio
    async def test_a_slack_off_with_no_grant_says_the_retry_was_not_saved(
        self, home: Path, monkeypatch: pytest.MonkeyPatch, slack, sessions, owner
    ) -> None:
        from kiro_crew.slack import handler as h

        _armed_with_record(home)
        with monkeypatch.context() as mp:
            _refuse_unlink(mp)
            so.safety_override().deactivate("dashboard")
        assert not so.safety_override().has_grant()
        _refuse_unlink(monkeypatch)
        await h._handle_slash_command(
            "!yolo off", slack, sessions, "C1", "t1", "msg1", "t1", "U1", None
        )
        texts = _texts(slack)
        assert "already off" in texts
        assert kept_grants.NOT_SAVED in texts

    @pytest.mark.asyncio
    async def test_a_later_delete_that_holds_clears_the_warning(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _armed_with_record(home)
        with monkeypatch.context() as mp:
            _refuse_unlink(mp)
            assert kept_yolo.drop_record() is False
        assert await kept_grants.settle(off=OFF) is False
        assert kept_yolo.drop_record() is True
        assert await kept_grants.settle(off=OFF) is True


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
        assert await kept_grants.settle(off=OFF) is True

    @pytest.mark.asyncio
    async def test_off_with_no_record_is_saved(self, home: Path) -> None:
        kept_yolo.restore_at_boot()
        so.safety_override().deactivate("dashboard")
        assert await kept_grants.settle(off=OFF) is True

    def test_removing_an_absent_record_is_removed(self, home: Path) -> None:
        assert kept_grants.remove_record(kept_grants.YOLO_RECORD) is True

    @pytest.mark.asyncio
    async def test_an_unrelated_change_is_not_warned_about_an_earlier_off(
        self, home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _armed_with_record(home)
        with monkeypatch.context() as mp:
            _refuse_unlink(mp)
            so.safety_override().deactivate("dashboard")
        assert _record(home).exists()
        # A Trust change for one chat names no record: its answer is the sync alone.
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
