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

    def test_reconcile_records_a_cron_creator(self):
        cron_slot_witness.reconcile_slot_witness("mytab", "cron:nightly")
        assert cron_slot_witness.witnessed_cron_creator("mytab") == "cron:nightly"

    def test_reconcile_drops_the_witness_for_a_non_cron_creator(self):
        # A key a cron once used, reminted by a person: the stale witness is dropped.
        cron_slot_witness.record_cron_slot_creator("mytab", "cron:nightly")
        cron_slot_witness.reconcile_slot_witness("mytab", "")
        assert cron_slot_witness.witnessed_cron_creator("mytab") == ""
        cron_slot_witness.record_cron_slot_creator("mytab", "cron:nightly")
        cron_slot_witness.reconcile_slot_witness("mytab", "member-x")
        assert cron_slot_witness.witnessed_cron_creator("mytab") == ""

    def test_reconcile_neutralizes_the_witness_when_the_unlink_is_refused(self, monkeypatch):
        # Fail CLOSED: if the stale witness cannot be unlinked, it is overwritten with
        # a value that names no cron, so a reused key cannot keep a matchable stamp.
        cron_slot_witness.record_cron_slot_creator("mytab", "cron:nightly")

        from pathlib import Path

        real_unlink = Path.unlink

        def _refuse(self, *a, **k):
            if self.name.endswith(".json"):
                raise OSError("refused")
            return real_unlink(self, *a, **k)

        monkeypatch.setattr(Path, "unlink", _refuse)
        cron_slot_witness.reconcile_slot_witness("mytab", "member-x")
        # The stored value names no cron, so no cron caller can match it.
        assert cron_slot_witness.witnessed_cron_creator("mytab") != "cron:nightly"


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


class TestRestoreDefersToCronAdmission:
    def test_restore_holds_a_cron_stamp_and_keeps_the_claim_for_admission(
        self, tmp_path, monkeypatch
    ):
        # The codec does NO witness file read on the restore loop. A cron stamp (even
        # a witnessed one) comes back UNVERIFIED with the claim kept; the cron's next
        # action confirms it against the witness off the loop (admission). This holds
        # whether or not a witness exists, so restore never reads the witness store.
        cron_slot_witness.record_cron_slot_creator("nightly-dispatch", "cron:nightly")
        _state, restored = _restore_line(tmp_path, monkeypatch, "nightly-dispatch", "cron:nightly")

        assert restored._created_by == sc.UNVERIFIED_CREATOR
        assert restored._unconfirmed_creator == "cron:nightly"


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

    @pytest.mark.asyncio
    async def test_adopting_a_live_held_tab_is_honored_without_a_restart(
        self, tmp_path, monkeypatch
    ):
        # A held tab that was LIVE when the owner adopted it: restore left it
        # UNVERIFIED_CREATOR. Once the witness names the cron, admission repairs the
        # live attribution at once, so the job acts without waiting for a restart.
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        from kiro_crew.dashboard.handlers import _shared_route_guards as guards

        state = self._persist(tmp_path, monkeypatch, "nightly-dispatch", "cron:nightly")
        live = SimpleNamespace(
            _created_by=sc.UNVERIFIED_CREATOR, _unconfirmed_creator="cron:nightly"
        )
        state._slots["nightly-dispatch"] = live
        monkeypatch.setattr(guards, "_audit_cron_chat_denial", AsyncMock())

        # Before adoption: the live held slot is refused.
        refusal, _p, _m = await guards.cron_creator_admission(
            MagicMock(), state, "nightly-dispatch", "cron:nightly"
        )
        assert refusal is not None and refusal.status == 403

        # Owner adopts (writes the witness); admission now repairs and admits.
        cron_slot_witness.record_cron_slot_creator("nightly-dispatch", "cron:nightly")
        refusal2, _p2, _m2 = await guards.cron_creator_admission(
            MagicMock(), state, "nightly-dispatch", "cron:nightly"
        )
        assert refusal2 is None
        assert live._created_by == "cron:nightly"


class TestHeldPreUpgradeTabs:
    """A pre-upgrade cron tab is held until the owner adopts it; then the cron is admitted."""

    def test_a_pre_upgrade_cron_tab_is_held_then_the_witness_is_written_on_adoption(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        _write_transcript(tmp_path, "nightly-dispatch", "cron:nightly", title="Nightly")
        log = ConversationLog(base_dir=tmp_path)

        # Held: listed, and fenced on restore before adoption (no witness).
        held = cron_tab_adoption.held_cron_tabs(log)
        assert [t.slot_key for t in held] == ["nightly-dispatch"]
        assert held[0].cron_key == "cron:nightly"
        _state, restored = _restore_line(tmp_path, monkeypatch, "nightly-dispatch", "cron:nightly")
        assert restored._created_by == sc.UNVERIFIED_CREATOR

        # Owner adopts; the witness is written, so the cron's next action is admitted
        # (TestClosedTabAdmission covers admission against the witness). Restore itself
        # still returns UNVERIFIED -- it never reads the witness -- until the cron acts.
        adopted = cron_tab_adoption.adopt_cron_tabs(log, ["nightly-dispatch"])
        assert adopted == ["nightly-dispatch"]
        assert cron_slot_witness.witnessed_cron_creator("nightly-dispatch") == "cron:nightly"
        _state2, restored2 = _restore_line(
            tmp_path, monkeypatch, "nightly-dispatch", "cron:nightly"
        )
        assert restored2._created_by == sc.UNVERIFIED_CREATOR
        assert not cron_tab_adoption.held_cron_tabs(log)  # a witnessed tab is not held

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
    """`kirocrew cron adopt-tabs` refuses an in-sandbox (non-owner) caller.

    The CLI reads the DEFAULT sessions directory (``ConversationLog()``), as it does
    in production; the transcript is written there, not into an ad-hoc base dir.
    """

    @staticmethod
    def _args(slots, adopt_all):
        import argparse

        args = argparse.Namespace(cron_action="adopt-tabs", slots=slots, all=adopt_all)
        setattr(args, "list", False)
        return args

    def test_an_in_sandbox_caller_is_refused(self, monkeypatch):
        from kiro_crew import cli_commands_cron

        monkeypatch.setattr(
            "kiro_crew.sandbox_unavailable.agent_confinement_evidence",
            lambda *a, **k: "cgroup:/kirocrew.sandbox",
        )
        sessions = ConversationLog()._dir
        sessions.mkdir(parents=True, exist_ok=True)
        _write_transcript(sessions, "nightly-dispatch", "cron:nightly")

        with pytest.raises(SystemExit) as exc:
            cli_commands_cron._cron_adopt_tabs(self._args(["nightly-dispatch"], False))

        assert exc.value.code == 1
        assert cron_slot_witness.witnessed_cron_creator("nightly-dispatch") == ""

    def test_the_host_caller_adopts(self, monkeypatch, capsys):
        from kiro_crew import cli_commands_cron

        monkeypatch.setattr(
            "kiro_crew.sandbox_unavailable.agent_confinement_evidence", lambda *a, **k: None
        )
        sessions = ConversationLog()._dir
        sessions.mkdir(parents=True, exist_ok=True)
        _write_transcript(sessions, "nightly-dispatch", "cron:nightly")

        cli_commands_cron._cron_adopt_tabs(self._args([], True))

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
