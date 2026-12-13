"""The cron and workflow binders never adopt a slot a script cron opened.

A script cron opens a session under a name it chooses. Found under the key the
gateway mints for a job's tab or a run's fallback tab, such a slot is left as it
is: linked to the job's or run's transcript, it would run its creator's sends,
mode changes and per-slot calls on that session, because each of those fences on
the slot's creator. The app-owned case is ``test_slot_ownership_checkpoint.py``'s.
"""

from __future__ import annotations

import pytest
from aiohttp import web
from slot_ownership_checkpoint_helpers import (  # noqa: F401 -- fixtures are requested by name
    sel_spy_fixture,
    state_fixture,
)

from kiro_crew.dashboard.session_control import UNVERIFIED_CREATOR

#: The creator stamp of a slot another job's script opened.
OTHER_JOB = "cron:other-job"


def _script_cron_slot(state, key: str):
    """A slot a script cron opened under *key*, as ``POST /api/chat/slots`` stamps one."""
    slot = state.get_or_create_slot(key)
    slot._created_by = OTHER_JOB
    return slot


class TestBindersDoNotAdoptAScriptCronsSlot:
    def test_a_cron_result_is_not_bound_into_another_jobs_slot(self, state, sel_spy) -> None:
        from kiro_crew.cron import CronJob
        from kiro_crew.dashboard.chat_utils import effective_session_key
        from kiro_crew.dashboard.cron_inject import inject_cron_result_to_dashboard

        held = _script_cron_slot(state, "cron-j1")
        job = CronJob(id="j1", name="nightly", message="report", agent_id="kirocrew")
        inject_cron_result_to_dashboard(state, job, "THE PERSON'S CRON RESULT", history=None)
        assert held.linked_session_key == ""
        # The other job's sends and mode changes stay on its own session.
        assert effective_session_key(held) == "dashboard:cron-j1"
        assert not any("CRON RESULT" in str(m.get("content")) for m in held.messages)
        assert [(d["caller"], d["resources"]) for d in sel_spy.denials()] == [
            ("gateway", f"slot=cron-j1 holder={OTHER_JOB}")
        ]

    def test_a_per_run_result_is_not_bound_into_another_jobs_slot(self, state, sel_spy) -> None:
        from kiro_crew.cron import CronJob
        from kiro_crew.dashboard.cron_inject import inject_cron_result_to_dashboard

        held = _script_cron_slot(state, "cron-j1-r1")
        job = CronJob(id="j1", name="nightly", message="report", agent_id="kirocrew")
        inject_cron_result_to_dashboard(
            state, job, "THE PERSON'S CRON RESULT", history=None, session_key="cron:j1:r1"
        )
        assert held.linked_session_key == ""
        assert held.messages == []

    def test_a_workflow_result_is_not_bound_into_a_script_crons_slot(self, state, sel_spy) -> None:
        from kiro_crew.dashboard.workflow_inject import inject_workflow_result

        held = _script_cron_slot(state, "workflow-r1")
        snapshot = {
            "name": "release",
            "run_id": "r1",
            "status": "finished",
            "session_key": "dashboard:gone",
            "result": {"ok": True},
        }
        assert inject_workflow_result(state, "r1", snapshot) is False
        assert held.linked_session_key == ""
        assert held.messages == []
        assert [(d["caller"], d["resources"]) for d in sel_spy.denials()] == [
            ("gateway", f"slot=workflow-r1 holder={OTHER_JOB}")
        ]

    @pytest.mark.asyncio
    async def test_to_chat_answers_unavailable_for_another_jobs_slot(self, state, sel_spy) -> None:
        from aiohttp.test_utils import make_mocked_request

        from kiro_crew.dashboard.handlers.cron import api_cron_to_chat

        held = _script_cron_slot(state, "cron-j1")
        app = web.Application()
        app["state"] = state
        request = make_mocked_request(
            "POST", "/api/crons/j1/to-chat", match_info={"job_id": "j1"}, app=app
        )
        resp = await api_cron_to_chat(request)
        assert resp.status == 409
        assert held.linked_session_key == ""

    def test_a_scheduled_run_reads_nothing_for_another_jobs_slot_under_its_key(
        self, state, sel_spy, monkeypatch
    ) -> None:
        """The run-start pre-create stands down before any transcript read or audit row."""
        import asyncio

        from kiro_crew.cron import CronJob
        from kiro_crew.dashboard.cron_inject import (
            ensure_cron_slot,
            prefetch_cron_dismissed,
            prefetch_cron_history,
        )

        held = _script_cron_slot(state, "cron-j1")
        log = state.conversation_log
        reads: list[str] = []

        def read_messages(key, *a, **kw):
            reads.append(key)
            return []

        def get_metadata_status(key):
            reads.append(key)
            return {}, True

        monkeypatch.setattr(log, "read_messages", read_messages)
        monkeypatch.setattr(log, "get_metadata_status", get_metadata_status)
        job = CronJob(
            id="j1", name="nightly", message="report", agent_id="kirocrew", persistent_session=True
        )

        async def run() -> None:
            for _ in range(3):
                await ensure_cron_slot(state, job)
            assert await prefetch_cron_history(state, "j1") is None
            await prefetch_cron_dismissed(state, "j1")

        asyncio.run(run())
        assert reads == []
        assert sel_spy.denials() == []
        assert held.linked_session_key == ""

    @pytest.mark.parametrize(
        "creator",
        ["", "dashboard:chat-1", UNVERIFIED_CREATOR],
        ids=["gateway-minted", "agent-created", "fenced-claim"],
    )
    def test_a_slot_no_app_or_script_cron_holds_is_still_bound(self, state, creator) -> None:
        """Only an app's and a script cron's slot stand the binder down.

        A restart fences a cron's claim on a job's tab (``_read_created_by``), so
        that tab is one of these and keeps receiving its job's results.
        """
        from kiro_crew.cron import CronJob
        from kiro_crew.dashboard.cron_inject import inject_cron_result_to_dashboard

        slot = state.get_or_create_slot("cron-j2")
        slot._created_by = creator
        job = CronJob(id="j2", name="weekly", message="report", agent_id="kirocrew")
        inject_cron_result_to_dashboard(state, job, "first result", history=None)
        assert slot.linked_session_key == "cron:j2"
        assert any("first result" in str(m.get("content")) for m in slot.messages)
