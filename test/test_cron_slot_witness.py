"""A persisted ``cron:`` creator stamp is kept on restart only with a witness.

``metadata_codec._read_created_by`` restores a slot's ``created_by`` claim. A
sandboxed shell can write that transcript line, so the claim is only a claim: a
session-named claim is checked against the crew log, and a plain ``cron:<id>``
stamp is checked against the gateway-only witness store
(:mod:`kiro_crew.cron_slot_witness`). The gateway records ``(slot key, cron key)``
when it stamps a slot, and the restore keeps a ``cron:`` claim only when that store
names the same cron for the slot. Without a witness the claim is fenced, so a
forged ``cron:<id>`` stamp planted on the owner's OWN tab cannot capture it on
restart (finding R6-2). A first-start migration window vouches a pre-upgrade stamp
once, so a running cron keeps its own tab across the upgrade.

These scenarios drive the real restore path (``restore_recent_sessions``), as
``TestCreatedByRecentSessionRestore`` does, plus the witness store's own unit
behaviour.
"""

from __future__ import annotations

import json as _json

import pytest
from chat_test_helpers import _make_state

from kiro_crew import cron_slot_witness
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat import restore_recent_sessions


def _restore_line(tmp_path, monkeypatch, slot_key: str, created_by: str):
    """Write one transcript line claiming *created_by* and run the recent restore."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    meta_line = {"_type": "metadata", "title": "Tab", "created_by": created_by}
    (tmp_path / f"dashboard_{slot_key}.jsonl").write_text(
        _json.dumps(meta_line) + "\n" + _json.dumps({"role": "user", "content": "hi"}) + "\n",
        encoding="utf-8",
    )
    state = _make_state(tmp_path)
    assert restore_recent_sessions(state, window_minutes=60) == 1
    return state, state._slots[slot_key]


class TestWitnessStore:
    """The gateway-only record of which cron opened which slot."""

    def test_record_then_read_round_trips(self):
        cron_slot_witness.record_cron_slot_creator("mytab", "cron:nightly")
        assert cron_slot_witness.witnessed_cron_creator("mytab") == "cron:nightly"

    def test_an_unrecorded_slot_reads_as_empty(self):
        assert cron_slot_witness.witnessed_cron_creator("never-stamped") == ""

    def test_forget_removes_the_witness(self):
        cron_slot_witness.record_cron_slot_creator("mytab", "cron:nightly")
        cron_slot_witness.forget_cron_slot_creator("mytab")
        assert cron_slot_witness.witnessed_cron_creator("mytab") == ""

    def test_a_blank_key_records_nothing(self):
        cron_slot_witness.record_cron_slot_creator("", "cron:nightly")
        cron_slot_witness.record_cron_slot_creator("mytab", "")
        assert cron_slot_witness.witnessed_cron_creator("mytab") == ""

    def test_the_migration_marker_closes_the_window(self):
        assert cron_slot_witness.migration_window_open() is True
        cron_slot_witness.close_migration_window()
        assert cron_slot_witness.migration_window_open() is False


class TestForgedCronStampIsDropped:
    def test_a_forged_cron_stamp_on_the_owner_tab_is_dropped_on_restart(
        self, tmp_path, monkeypatch
    ):
        # The attack: a sandboxed write stamps the owner's own tab with a cron the
        # attacker planted. With the migration closed and no witness for the slot,
        # the restore must fence the claim, so the cron is not admitted on the tab.
        cron_slot_witness.close_migration_window()
        _state, restored = _restore_line(tmp_path, monkeypatch, "chat-1-mine", "cron:planted")

        assert restored._created_by == sc.UNVERIFIED_CREATOR
        assert sc._created_by_other(restored, "cron:planted") is True

    def test_a_witness_for_another_cron_does_not_vouch_the_claim(self, tmp_path, monkeypatch):
        # A witness naming a DIFFERENT cron for the slot (for example a reused key)
        # must not vouch a forged claim; only an exact match keeps it.
        cron_slot_witness.close_migration_window()
        cron_slot_witness.record_cron_slot_creator("chat-1-mine", "cron:real")
        _state, restored = _restore_line(tmp_path, monkeypatch, "chat-1-mine", "cron:planted")

        assert restored._created_by == sc.UNVERIFIED_CREATOR
        assert sc._created_by_other(restored, "cron:planted") is True


class TestGenuineCronStampIsKept:
    def test_a_witnessed_cron_slot_keeps_its_stamp_across_restart(self, tmp_path, monkeypatch):
        # A slot the gateway genuinely stamped has a witness; it survives a restart
        # even after the migration window has closed.
        cron_slot_witness.close_migration_window()
        cron_slot_witness.record_cron_slot_creator("nightly-dispatch", "cron:nightly")
        _state, restored = _restore_line(tmp_path, monkeypatch, "nightly-dispatch", "cron:nightly")

        assert restored._created_by == "cron:nightly"
        assert sc._created_by_other(restored, "cron:nightly") is False


class TestPreUpgradeMigration:
    def test_a_pre_upgrade_cron_stamp_is_vouched_once_and_recorded(self, tmp_path, monkeypatch):
        # First start after the fix: a genuine cron tab has a stamp but no witness.
        # The open window vouches it AND records the witness, so it is kept now and
        # judged by the witness on every later start.
        assert cron_slot_witness.migration_window_open() is True
        _state, restored = _restore_line(tmp_path, monkeypatch, "nightly-dispatch", "cron:nightly")

        assert restored._created_by == "cron:nightly"
        assert cron_slot_witness.witnessed_cron_creator("nightly-dispatch") == "cron:nightly"

    def test_after_the_window_closes_an_unwitnessed_stamp_is_fenced(self, tmp_path, monkeypatch):
        # Once the migration has run, a cron stamp that the gateway never witnessed
        # is a forgery, so it is fenced — the hole the fix closes.
        cron_slot_witness.close_migration_window()
        _state, restored = _restore_line(tmp_path, monkeypatch, "nightly-dispatch", "cron:nightly")

        assert restored._created_by == sc.UNVERIFIED_CREATOR


class TestClosedTabAdmission:
    """cron_creator_admission judges a persisted cron claim against the witness too.

    The restore fence covers a LIVE tab; a closed tab a cron reopens is judged here,
    from the persisted metadata line. Without the witness, a forged cron stamp on
    the owner's closed tab would admit the cron and the reopen would record a
    permanent witness for the forgery.
    """

    @staticmethod
    def _persist(tmp_path, monkeypatch, slot_key: str, created_by: str):
        from kiro_crew.dashboard.chat import restore_recent_sessions  # noqa: F401 (import parity)

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        meta_line = {"_type": "metadata", "title": "Tab", "created_by": created_by}
        (tmp_path / f"dashboard_{slot_key}.jsonl").write_text(
            _json.dumps(meta_line) + "\n" + _json.dumps({"role": "user", "content": "hi"}) + "\n",
            encoding="utf-8",
        )
        return _make_state(tmp_path)

    @pytest.mark.asyncio
    async def test_a_forged_cron_stamp_on_a_closed_owner_tab_is_refused(
        self, tmp_path, monkeypatch
    ):
        from unittest.mock import AsyncMock, MagicMock

        from kiro_crew.dashboard.handlers import _shared_route_guards as guards

        cron_slot_witness.close_migration_window()
        state = self._persist(tmp_path, monkeypatch, "chat-1-mine", "cron:planted")
        monkeypatch.setattr(guards, "_audit_cron_chat_denial", AsyncMock())
        request = MagicMock()

        refusal, _persisted, _meta = await guards.cron_creator_admission(
            request, state, "chat-1-mine", "cron:planted"
        )

        assert refusal is not None
        assert refusal.status == 403
        # And the forgery never earns a witness.
        assert cron_slot_witness.witnessed_cron_creator("chat-1-mine") == ""

    @pytest.mark.asyncio
    async def test_a_witnessed_closed_cron_tab_is_admitted(self, tmp_path, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock

        from kiro_crew.dashboard.handlers import _shared_route_guards as guards

        cron_slot_witness.close_migration_window()
        cron_slot_witness.record_cron_slot_creator("nightly-dispatch", "cron:nightly")
        state = self._persist(tmp_path, monkeypatch, "nightly-dispatch", "cron:nightly")
        monkeypatch.setattr(guards, "_audit_cron_chat_denial", AsyncMock())
        request = MagicMock()

        refusal, persisted, _meta = await guards.cron_creator_admission(
            request, state, "nightly-dispatch", "cron:nightly"
        )

        assert refusal is None
        assert persisted is True


class TestFirstStartMigrationScan:
    """The first start witnesses every pre-upgrade cron tab, not only restored ones.

    A cron whose own tab is closed or older than the restore window would otherwise
    have no witness and be refused on its next run — a capability loss. The boot scan
    records a witness for every persisted cron-stamped transcript.
    """

    def test_a_cold_closed_cron_tab_is_witnessed_by_the_boot_scan(self, tmp_path, monkeypatch):
        import kiro_crew.dashboard.server  # noqa: F401 -- runs the facade compose so logger binds
        from kiro_crew.dashboard.server_runtime.session_restore import (
            _bootstrap_cron_slot_witnesses,
        )

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        # A closed cron tab the boot restore would skip, persisted on disk.
        (tmp_path / "dashboard_nightly-report.jsonl").write_text(
            _json.dumps({"_type": "metadata", "title": "Report", "created_by": "cron:nightly"})
            + "\n"
            + _json.dumps({"role": "user", "content": "run"})
            + "\n",
            encoding="utf-8",
        )
        state = _make_state(tmp_path)

        assert cron_slot_witness.migration_window_open() is True
        _bootstrap_cron_slot_witnesses(state)

        assert cron_slot_witness.witnessed_cron_creator("nightly-report") == "cron:nightly"

    def test_the_scan_leaves_a_non_cron_tab_alone(self, tmp_path, monkeypatch):
        import kiro_crew.dashboard.server  # noqa: F401
        from kiro_crew.dashboard.server_runtime.session_restore import (
            _bootstrap_cron_slot_witnesses,
        )

        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        (tmp_path / "dashboard_chat-1-mine.jsonl").write_text(
            _json.dumps({"_type": "metadata", "title": "Mine", "created_by": "member-x"})
            + "\n"
            + _json.dumps({"role": "user", "content": "hi"})
            + "\n",
            encoding="utf-8",
        )
        state = _make_state(tmp_path)
        _bootstrap_cron_slot_witnesses(state)

        assert cron_slot_witness.witnessed_cron_creator("chat-1-mine") == ""


class TestSessionClaimsUnchanged:
    @pytest.mark.parametrize("recorded", ["", "chat-conductor"], ids=["no-record", "another"])
    def test_a_session_claim_the_crew_log_does_not_record_is_still_fenced(
        self, tmp_path, monkeypatch, recorded
    ):
        # The session-claim branch is unchanged: a claim naming a session the crew
        # log does not record for this slot is fenced, witness store or not.
        monkeypatch.setattr(
            sc, "_creation_parent", lambda key: recorded if key == "chat-1-mine" else ""
        )
        _state, restored = _restore_line(tmp_path, monkeypatch, "chat-1-mine", "member-x")

        assert restored._created_by == sc.UNVERIFIED_CREATOR
