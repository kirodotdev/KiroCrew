"""A persisted ``cron:`` creator stamp is kept on restart only with a witness.

``metadata_codec._read_created_by`` restores a slot's ``created_by`` claim. A
sandboxed shell can write that transcript line, so the claim is only a claim: a
session-named claim is checked against the crew log, and a plain ``cron:<id>``
stamp is checked against the gateway-only witness store
(:mod:`kiro_crew.cron_slot_witness`). The gateway records ``(slot key, cron key)``
when the cron sends a message to its slot, and the restore keeps a ``cron:`` claim
only when that store names the same cron for the slot. Without a witness the claim
is fenced, so a forged ``cron:<id>`` stamp planted on the owner's OWN tab cannot
capture it on restart (finding R6-2).

A tab a cron opened BEFORE the fix has a stamp but no witness, so it is HELD
(fenced, like a forgery -- the two are identical on disk). Nothing auto-trusts it:
the owner adopts the genuine ones through :mod:`kiro_crew.cron_tab_adoption`.

These scenarios drive the real restore path (``restore_recent_sessions``), as
``TestCreatedByRecentSessionRestore`` does, the reopen-admission guard, and the
owner-gated adoption.
"""

from __future__ import annotations

import json as _json

import pytest
from chat_test_helpers import _make_state

from kiro_crew import cron_slot_witness, cron_tab_adoption
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat import restore_recent_sessions
from kiro_crew.history import ConversationLog


def _write_transcript(tmp_path, slot_key: str, created_by: str, *, title: str = "Tab") -> None:
    meta_line = {"_type": "metadata", "title": title, "created_by": created_by}
    (tmp_path / f"dashboard_{slot_key}.jsonl").write_text(
        _json.dumps(meta_line) + "\n" + _json.dumps({"role": "user", "content": "hi"}) + "\n",
        encoding="utf-8",
    )


def _restore_line(tmp_path, monkeypatch, slot_key: str, created_by: str):
    """Write one transcript line claiming *created_by* and run the recent restore."""
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    _write_transcript(tmp_path, slot_key, created_by)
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


class TestForgedCronStampIsDropped:
    def test_a_forged_cron_stamp_on_the_owner_tab_is_dropped_on_restart(
        self, tmp_path, monkeypatch
    ):
        # The attack: a sandboxed write stamps the owner's own tab with a planted
        # cron. With no witness for the slot, the restore fences the claim.
        _state, restored = _restore_line(tmp_path, monkeypatch, "chat-1-mine", "cron:planted")

        assert restored._created_by == sc.UNVERIFIED_CREATOR
        assert sc._created_by_other(restored, "cron:planted") is True

    def test_a_witness_for_another_cron_does_not_vouch_the_claim(self, tmp_path, monkeypatch):
        cron_slot_witness.record_cron_slot_creator("chat-1-mine", "cron:real")
        _state, restored = _restore_line(tmp_path, monkeypatch, "chat-1-mine", "cron:planted")

        assert restored._created_by == sc.UNVERIFIED_CREATOR
        assert sc._created_by_other(restored, "cron:planted") is True


class TestGenuineCronStampIsKept:
    def test_a_witnessed_cron_slot_keeps_its_stamp_across_restart(self, tmp_path, monkeypatch):
        # A slot the gateway genuinely stamped (on the cron's send) has a witness;
        # it survives a restart.
        cron_slot_witness.record_cron_slot_creator("nightly-dispatch", "cron:nightly")
        _state, restored = _restore_line(tmp_path, monkeypatch, "nightly-dispatch", "cron:nightly")

        assert restored._created_by == "cron:nightly"
        assert sc._created_by_other(restored, "cron:nightly") is False


class TestClosedTabAdmission:
    """cron_creator_admission judges a persisted cron claim against the witness too."""

    @staticmethod
    def _persist(tmp_path, monkeypatch, slot_key: str, created_by: str):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        _write_transcript(tmp_path, slot_key, created_by)
        return _make_state(tmp_path)

    @pytest.mark.asyncio
    async def test_a_forged_cron_stamp_on_a_closed_owner_tab_is_refused(
        self, tmp_path, monkeypatch
    ):
        from unittest.mock import AsyncMock, MagicMock

        from kiro_crew.dashboard.handlers import _shared_route_guards as guards

        state = self._persist(tmp_path, monkeypatch, "chat-1-mine", "cron:planted")
        monkeypatch.setattr(guards, "_audit_cron_chat_denial", AsyncMock())

        refusal, _persisted, _meta = await guards.cron_creator_admission(
            MagicMock(), state, "chat-1-mine", "cron:planted"
        )

        assert refusal is not None and refusal.status == 403
        assert cron_slot_witness.witnessed_cron_creator("chat-1-mine") == ""

    @pytest.mark.asyncio
    async def test_a_witnessed_closed_cron_tab_is_admitted(self, tmp_path, monkeypatch):
        from unittest.mock import AsyncMock, MagicMock

        from kiro_crew.dashboard.handlers import _shared_route_guards as guards

        cron_slot_witness.record_cron_slot_creator("nightly-dispatch", "cron:nightly")
        state = self._persist(tmp_path, monkeypatch, "nightly-dispatch", "cron:nightly")
        monkeypatch.setattr(guards, "_audit_cron_chat_denial", AsyncMock())

        refusal, persisted, _meta = await guards.cron_creator_admission(
            MagicMock(), state, "nightly-dispatch", "cron:nightly"
        )

        assert refusal is None
        assert persisted is True


class TestHeldPreUpgradeTabs:
    """A pre-upgrade cron tab is held until the owner adopts it; then it is restored."""

    def test_a_pre_upgrade_cron_tab_is_held_then_restored_after_adoption(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        _write_transcript(tmp_path, "nightly-dispatch", "cron:nightly", title="Nightly")
        log = ConversationLog(base_dir=tmp_path)

        # Held: listed, and fenced on restore before adoption.
        held = cron_tab_adoption.held_cron_tabs(log)
        assert [t.slot_key for t in held] == ["nightly-dispatch"]
        assert held[0].cron_key == "cron:nightly"
        _state, restored = _restore_line(tmp_path, monkeypatch, "nightly-dispatch", "cron:nightly")
        assert restored._created_by == sc.UNVERIFIED_CREATOR

        # Owner adopts; the witness is written and the restore now keeps the stamp.
        adopted = cron_tab_adoption.adopt_cron_tabs(log, ["nightly-dispatch"])
        assert adopted == ["nightly-dispatch"]
        assert cron_slot_witness.witnessed_cron_creator("nightly-dispatch") == "cron:nightly"
        _state2, restored2 = _restore_line(
            tmp_path, monkeypatch, "nightly-dispatch", "cron:nightly"
        )
        assert restored2._created_by == "cron:nightly"

    def test_the_held_list_leaves_a_non_cron_tab_out(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        _write_transcript(tmp_path, "chat-1-mine", "member-x")
        log = ConversationLog(base_dir=tmp_path)

        assert cron_tab_adoption.held_cron_tabs(log) == []
        assert cron_tab_adoption.adopt_cron_tabs(log) == []

    def test_adopt_all_writes_every_held_witness(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        _write_transcript(tmp_path, "tab-a", "cron:a")
        _write_transcript(tmp_path, "tab-b", "cron:b")
        log = ConversationLog(base_dir=tmp_path)

        adopted = set(cron_tab_adoption.adopt_cron_tabs(log))
        assert adopted == {"tab-a", "tab-b"}
        assert cron_slot_witness.witnessed_cron_creator("tab-a") == "cron:a"
        assert cron_slot_witness.witnessed_cron_creator("tab-b") == "cron:b"


class TestAdoptTabsCliIsHostOnly:
    """`kirocrew cron adopt-tabs` refuses an in-sandbox (non-owner) caller."""

    def test_an_in_sandbox_caller_is_refused(self, tmp_path, monkeypatch):
        import argparse

        from kiro_crew import cli_commands_cron

        monkeypatch.setattr("kiro_crew.cli_commands_cron.config_dir", lambda: tmp_path)
        monkeypatch.setattr(
            "kiro_crew.sandbox_unavailable.agent_confinement_evidence",
            lambda *a, **k: "cgroup:/kirocrew.sandbox",
        )
        _write_transcript(tmp_path, "nightly-dispatch", "cron:nightly")
        args = argparse.Namespace(cron_action="adopt-tabs", slots=["nightly-dispatch"], all=False)
        setattr(args, "list", False)

        with pytest.raises(SystemExit) as exc:
            cli_commands_cron._cron_adopt_tabs(args)

        assert exc.value.code == 1
        # Nothing was adopted: the witness store is untouched.
        assert cron_slot_witness.witnessed_cron_creator("nightly-dispatch") == ""

    def test_the_host_caller_adopts(self, tmp_path, monkeypatch, capsys):
        import argparse

        from kiro_crew import cli_commands_cron

        monkeypatch.setattr("kiro_crew.cli_commands_cron.config_dir", lambda: tmp_path)
        monkeypatch.setattr(
            "kiro_crew.sandbox_unavailable.agent_confinement_evidence", lambda *a, **k: None
        )
        _write_transcript(tmp_path, "nightly-dispatch", "cron:nightly")
        args = argparse.Namespace(cron_action="adopt-tabs", slots=[], all=True)
        setattr(args, "list", False)

        cli_commands_cron._cron_adopt_tabs(args)

        assert cron_slot_witness.witnessed_cron_creator("nightly-dispatch") == "cron:nightly"
        assert "Adopted 1" in capsys.readouterr().out


class TestSessionClaimsUnchanged:
    @pytest.mark.parametrize("recorded", ["", "chat-conductor"], ids=["no-record", "another"])
    def test_a_session_claim_the_crew_log_does_not_record_is_still_fenced(
        self, tmp_path, monkeypatch, recorded
    ):
        monkeypatch.setattr(
            sc, "_creation_parent", lambda key: recorded if key == "chat-1-mine" else ""
        )
        _state, restored = _restore_line(tmp_path, monkeypatch, "chat-1-mine", "member-x")

        assert restored._created_by == sc.UNVERIFIED_CREATOR
