"""``restyle_as_owner``'s sharing check, run on the real sharing read.

No stand-in replaces ``crew_is_shared_strict`` here. The route reads the sharing
paths and the author stamp the dashboard writes on the turn's row, so the owner's
turn on a personal Crew gets the rewrite, while a Shared Crew, an identity allowlist
that cannot be read and a turn the owner did not send are refused. Every text here
is synthetic.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_member_restyle import (  # noqa: F401 - the fixtures apply here too
    ADA,
    ANSWER,
    DRAFT,
    STYLE,
    THREAD,
    _quiet_sel,
    _restyle,
    _save,
    _seed,
    _state,
    _thread,
    rewrites,
)

from kiro_crew import member_writing_style_turn as turn

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")


class TestRealSharingRead:
    @pytest.fixture(autouse=True)
    def _isolated_sharing(self, _floor_monkeypatch):
        from kiro_crew.dashboard.kiro_relay import ingress as relay_ingress
        from kiro_crew.shared_crew import access, people

        access._reset_setup_paths_for_tests()
        people.reset_for_tests()
        _floor_monkeypatch.setattr(relay_ingress, "_published_ingress", None)
        yield
        access._reset_setup_paths_for_tests()
        people.reset_for_tests()

    @staticmethod
    def _stamp_turn(slot, principal) -> None:
        from kiro_crew.shared_crew.attribution import author_stamp
        from kiro_crew.shared_crew.contracts import MESSAGE_AUTHOR_META_KEY

        row = {
            "role": "user",
            "content": DRAFT,
            "meta": {MESSAGE_AUTHOR_META_KEY: author_stamp(principal)},
        }
        slot.messages.append(row)
        slot._turn_row = row

    def test_an_owner_turn_on_a_personal_crew_gets_the_rewrite_with_the_real_sharing_read(
        self, rewrites  # noqa: F811
    ):
        from kiro_crew.shared_crew.owner import owner_principal

        _seed(ADA)
        _save()
        state = _state()
        slot = _thread(state)
        self._stamp_turn(slot, owner_principal())
        assert _restyle(state) == (200, {"ok": True, "text": ANSWER})
        assert rewrites == [(STYLE, DRAFT, "email", f"dashboard:{THREAD}")]

    def test_the_prompt_gate_labels_no_one(self, monkeypatch):
        # Labelling the owner can wait on a lock another thread holds across a disk write
        # (``access_set``), so the gate compares the ids each admission read off the loop.
        from kiro_crew.shared_crew import owner

        _seed(ADA)
        _save()
        state = _state()
        slot = _thread(state)
        self._stamp_turn(slot, owner.owner_principal())
        real_name, gating, labels = owner.owner_name, False, []

        def name(**kwargs: Any) -> str:
            if gating:
                labels.append(kwargs)
            return real_name(**kwargs)

        async def rewrite(*_args: Any, admit, prompt_gate, **_kwargs: Any) -> str:
            nonlocal gating
            await admit()
            gating = True
            try:
                prompt_gate()
            finally:
                gating = False
            return ANSWER

        monkeypatch.setattr(owner, "owner_name", name)
        monkeypatch.setattr(turn, "restyle", rewrite)
        assert _restyle(state) == (200, {"ok": True, "text": ANSWER})
        assert labels == []

    def test_a_shared_crew_is_refused_with_the_real_sharing_read(self, rewrites):  # noqa: F811
        from kiro_crew.shared_crew import people
        from kiro_crew.shared_crew.contracts import Provenance
        from kiro_crew.shared_crew.identity import tailnet_principal
        from kiro_crew.shared_crew.owner import owner_principal

        _seed(ADA)
        _save()
        state = _state()
        slot = _thread(state)
        self._stamp_turn(slot, owner_principal())
        people.observe(
            tailnet_principal(
                "bob@example.com", "node-b", Provenance.TAILSCALE_SERVE, display_name="Bob"
            )
        )
        status, body = _restyle(state)
        assert (status, body["code"]) == (409, "writing_style_shared")
        assert rewrites == []

    def test_an_unreadable_identity_allowlist_is_refused_as_shared(self, rewrites):  # noqa: F811
        from kiro_crew.shared_crew import access
        from kiro_crew.shared_crew.owner import owner_principal

        _seed(ADA)
        _save()
        state = _state()
        slot = _thread(state)
        self._stamp_turn(slot, owner_principal())
        access.note_tailnet(enabled=False, host="", identity_config_unreadable=True)
        status, body = _restyle(state)
        assert (status, body["code"]) == (409, "writing_style_shared")
        assert rewrites == []

    @pytest.mark.parametrize(
        ("case", "expected"),
        [
            pytest.param(
                "dashboard token without the owner mark",
                (409, "writing_style_shared"),
                id="dashboard token without the owner mark",
            ),
            ("another dashboard user", (409, "writing_style_shared")),
            ("cron run", (403, "unattended_caller")),
            ("sub-agent turn", (403, "subagent_caller")),
            ("slack !bot thread", (403, "channel_caller")),
        ],
    )
    def test_a_turn_the_owner_did_not_send_is_still_refused(
        self, rewrites, case, expected  # noqa: F811
    ):
        from kiro_crew.shared_crew.contracts import Provenance
        from kiro_crew.shared_crew.identity import tailnet_principal
        from kiro_crew.shared_crew.owner import owner_principal

        _seed(ADA)
        _save()
        state = _state()
        key = "cron-job1" if case == "cron run" else THREAD
        slot = _thread(state, key=key)
        slot._turn_owner_sent = False
        sk = f"dashboard:{key}"
        if case == "dashboard token without the owner mark":
            self._stamp_turn(slot, owner_principal())
        elif case == "another dashboard user":
            self._stamp_turn(
                slot,
                tailnet_principal(
                    "bob@example.com", "node-b", Provenance.TAILSCALE_SERVE, display_name="Bob"
                ),
            )
        elif case == "sub-agent turn":
            sk = "subagent:abc"
        elif case == "slack !bot thread":
            slot._turn_channel_origin = True
        status, body = _restyle(state, sk=sk)
        assert (status, body.get("code")) == expected, case
        assert rewrites == []
