"""``restyle_as_owner``'s record cleanup on each allowed background backend.

KAS registers the delete of the rewrite's native record before the prompt and runs
only while KAS is also the main backend, whose sweep deletes that entry; Claude Code
writes no record. Every text here is synthetic.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_member_restyle import (  # noqa: F401 - the fixtures apply here too
    ANSWER,
    _Client,
    _quiet_sel,
    _run,
    _Sessions,
)
from test_member_restyle_turn import answers  # noqa: F401 - the fixture applies here too

from kiro_crew import member_writing_style as ws
from kiro_crew import member_writing_style_turn as turn

pytestmark = pytest.mark.usefixtures("ample_host_free_memory")


class TestRecordCleanup:
    def test_kas_registers_crash_cleanup_before_the_prompt(self, monkeypatch):
        from kiro_crew import kas_record_retirement

        events: list[tuple[Any, ...]] = []

        def register(session_id: str, *, delay_secs: float) -> bool:
            events.append(("register", session_id, delay_secs))
            return True

        async def stream(client: Any, prompt: str, **_kwargs: Any) -> str:
            events.append(("prompt", client.session_id, prompt))
            return ANSWER

        monkeypatch.setattr(kas_record_retirement, "register_record_retirement", register)
        monkeypatch.setattr("kiro_crew.llm_helpers.stream_and_collect", stream)
        assert _run(_Sessions(_Client("kas"), "kas")) == ANSWER
        assert events[0] == (
            "register",
            "sess-1",
            ws.RESTYLE_BUDGET_SECS + ws.RESTYLE_RESPONSE_MARGIN_SECS,
        )
        assert events[1][0] == "prompt"
        assert events[0][2] > ws.RESTYLE_BUDGET_SECS

    @pytest.mark.parametrize("failure", [False, OSError("disk full")], ids=["false", "raises"])
    def test_kas_refuses_when_crash_cleanup_cannot_be_registered(
        self, monkeypatch, answers, failure  # noqa: F811
    ):
        from kiro_crew import kas_record_retirement

        def register(_session_id: str, *, delay_secs: float) -> bool:
            assert delay_secs > ws.RESTYLE_BUDGET_SECS
            if isinstance(failure, Exception):
                raise failure
            return failure

        monkeypatch.setattr(kas_record_retirement, "register_record_retirement", register)
        client = _Client("kas")
        with pytest.raises(turn.RestyleRefused) as refused:
            _run(_Sessions(client, "kas"))
        assert refused.value.code == "writing_style_unavailable"
        assert client.conversations == {}

    @pytest.mark.parametrize(
        ("configured", "swept", "override"),
        [("claude", "kas", None), ("kas", None, "kas")],
        ids=["kas-session-kept-after-a-switch", "policy-override-before-first-tick"],
    )
    def test_kas_refuses_unless_the_live_config_runs_background_turns_on_kas(
        self, monkeypatch, answers, configured, swept, override  # noqa: F811
    ):
        # Each sweep tick serves the main backend the live config names, so a KAS entry
        # a gateway dying mid-turn leaves would keep the record when that config names
        # another one: nothing is registered or sent. A KAS session kept from before a
        # switch is refused although the last tick served KAS, and a policy that moved
        # background turns onto KAS is refused before the first tick.
        from kiro_crew import kas_record_retirement, released_sessions

        registered: list[str] = []

        def register(session_id: str, *, delay_secs: float) -> bool:
            registered.append(session_id)
            return True

        monkeypatch.setattr(kas_record_retirement, "register_record_retirement", register)
        monkeypatch.setattr(released_sessions, "_swept_backend", swept)
        client = _Client("kas")
        sessions = _Sessions(client, configured)
        sessions._bg_backend_override = lambda: override  # type: ignore[attr-defined]
        with pytest.raises(turn.RestyleRefused) as refused:
            _run(sessions)
        assert refused.value.code == "writing_style_unavailable"
        assert registered == [] and client.conversations == {}

    def test_claude_registers_no_kas_record(self, monkeypatch, answers):  # noqa: F811
        from kiro_crew import kas_record_retirement

        def unexpected(*_args: Any, **_kwargs: Any) -> bool:
            raise AssertionError("Claude Code writes no KAS record")

        monkeypatch.setattr(kas_record_retirement, "register_record_retirement", unexpected)
        assert _run(_Sessions(_Client("claude"), "claude")) == ANSWER

    def test_every_writing_style_backend_has_a_residue_rule(self):
        from kiro_crew.agent_sdk.backends import (
            ACP_BACKEND_CLAUDE,
            ACP_BACKEND_KAS,
            ACP_BACKENDS_WRITING_STYLE,
        )

        residue_rules = {
            ACP_BACKEND_KAS: "register crash cleanup before the prompt",
            ACP_BACKEND_CLAUDE: "persistSession is false, so no record is written",
        }
        assert frozenset(residue_rules) == ACP_BACKENDS_WRITING_STYLE
