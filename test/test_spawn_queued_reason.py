"""``spawn_run`` tells the caller when a spawn WAITS instead of claiming it started.

The gateway defers a spawn the memory guard (or a paused adaptive cap) will not
admit yet: the row stays queued and is re-checked every admit wait, possibly for
hours on a host that never clears the floor. ``POST /api/spawn`` answers such a
row with ``status: "queued"`` plus the gate's own reason, and the tool relays it
as ``Queued …`` -- the agent that read ``Spawned 1 subagent(s)`` waited for a
completion event that was never coming.

An answer without ``status`` (an older gateway) or with ``status: "spawned"`` (a
row waiting only for a stagger tick behind the cap) keeps the existing text.
"""

from __future__ import annotations

import json
import urllib.error
from types import SimpleNamespace
from unittest.mock import patch

from kiro_crew import mcp_shared
from kiro_crew.mcp_tools import spawn as spawn_tools

_DETAIL = "low memory: 2.2 GB available, need 2.5 GB (0.50 GB for this start)"


def _settle(result: "str | mcp_shared.DeferredTool") -> str:
    """The handler's text: a deferred wait is driven inline, as kiro-cli sees it."""
    if isinstance(result, mcp_shared.DeferredTool):
        return mcp_shared.drive_deferred(result, clock=spawn_tools.mcp_core.time)
    return result


def _run(answers: list[dict]) -> str:
    calls = iter(answers)

    def _post(path: str, body: dict, **_kwargs: object) -> dict:
        if path == "/api/spawn":
            return next(calls)
        return {}

    with (
        patch.object(spawn_tools.mcp_core, "_post", side_effect=_post),
        patch.object(spawn_tools.mcp_core, "_resolve_session_key", return_value="chat-1"),
    ):
        return _settle(
            spawn_tools.spawn_run(
                "spawn_run",
                {
                    "tasks": [f"task {i}" for i in range(len(answers))],
                    # A one-task call is roster-checked before it is posted; the
                    # reason lets it through so the gateway's answer is what is tested.
                    "solo_reason": "bulk_data",
                    "solo_details": "a large log only the summary of which is needed",
                },
            )
        )


class TestDeferredSpawnIsReportedAsQueued:
    def test_a_deferred_spawn_says_queued_and_why(self) -> None:
        out = _run(
            [{"id": "q1", "status": "queued", "reason": "low_memory", "reason_detail": _DETAIL}]
        )
        first = out.splitlines()[0]
        # Same ``N subagent(s).`` marker as the Spawned header, so the
        # dashboard run card still recognises the launch and reads the id
        # lines below it (a queued-only wave otherwise rendered no card).
        assert first.startswith("Queued 1 subagent(s). Not started yet: ")
        assert _DETAIL in first
        assert "  q1: task 0" in out.splitlines()[1]
        assert "Spawned" not in out
        # The id still travels: the run card and the wave reconcile key on it.
        assert "q1" in out
        # A queued spawn is not a failure.
        assert not out.startswith("Error")
        assert "failed to start" not in out

    def test_a_mixed_wave_reports_both_groups(self) -> None:
        out = _run(
            [
                {"id": "s1"},
                {"id": "q1", "status": "queued", "reason": "low_memory", "reason_detail": _DETAIL},
            ]
        )
        assert "Spawned 1 subagent(s)" in out
        assert "Queued 1 subagent(s)" in out
        spawned_at, queued_at = out.index("Spawned 1"), out.index("Queued 1")
        assert out.index("s1") > spawned_at and out.index("s1") < queued_at
        assert out.index("q1") > queued_at

    def test_an_old_gateway_answer_still_reads_spawned(self) -> None:
        """No ``status`` at all: the pre-existing text, byte for byte."""
        out = _run([{"id": "s1"}, {"id": "s2"}])
        assert out.startswith("Spawned 2 subagent(s). Results will arrive as completion events:")
        assert "Queued" not in out

    def test_a_capacity_queued_answer_still_reads_spawned(self) -> None:
        out = _run([{"id": "s1", "status": "spawned"}])
        assert out.startswith("Spawned 1 subagent(s)")
        assert "Queued" not in out

    def test_a_queued_answer_without_detail_falls_back_to_the_reason_kind(self) -> None:
        out = _run([{"id": "q1", "status": "queued", "reason": "some_future_kind"}])
        assert out.splitlines()[0].startswith(
            "Queued 1 subagent(s). Not started yet: some_future_kind"
        )


class TestSpawnSubAgentsNamesTheDeferral:
    """The blocking sibling polls each id until it settles. A deferred row has
    no run yet and answers ``queued: true``: the member is reported ONCE, under
    the ``queued`` record with its reason, and never as an error too -- seeing
    both, a model trusted the error and dispatched the same work again."""

    @staticmethod
    def _call(monkeypatch, status: dict) -> list[dict]:
        import json

        clock = {"now": 0.0}

        class _Time:
            @staticmethod
            def monotonic() -> float:
                clock["now"] += 30.0  # each read burns the whole wait
                return clock["now"]

            @staticmethod
            def sleep(_s: float) -> None:
                pass

        def _post(path: str, body: dict, **_kw: object) -> dict:
            if path == "/api/spawn":
                return {
                    "id": "q1",
                    "status": "queued",
                    "reason": "low_memory",
                    "reason_detail": _DETAIL,
                }
            return {}

        def _get(path: str, **_kw: object) -> dict:
            return dict(status)

        monkeypatch.setenv("KIROCREW_SPAWN_SUB_AGENTS_MAX_WAIT", "60")
        with (
            patch.object(spawn_tools.mcp_core, "_post", side_effect=_post) as post,
            patch.object(spawn_tools.mcp_core, "_get", side_effect=_get),
            patch.object(spawn_tools.mcp_core, "time", _Time),
            patch.object(spawn_tools.mcp_core, "_resolve_session_key", return_value="chat-1"),
            patch.object(spawn_tools._ResumeHold, "probe", return_value=(True, None)),
        ):
            out = _settle(
                spawn_tools.spawn_sub_agents(
                    "spawn_sub_agents",
                    {
                        "agents": [{"prompt": "summarize the log"}],
                        "solo_reason": "bulk_data",
                        "solo_details": "a large log only the summary of which is needed",
                    },
                )
            )
        # Never marked collected: it has not run, so its completion must inject.
        assert not [c for c in post.call_args_list if c.args[0] == "/api/spawn/mark-collected"]
        return [json.loads(chunk) for chunk in out.split("\n\n")]

    def test_a_not_found_answer_is_unread_never_a_queued_member(self, monkeypatch) -> None:
        """ "Held" is read off ``queued: true`` only, never off a 404's prose: a
        gone row or a refused lookup is not "queued, nothing was cancelled"."""
        records = self._call(monkeypatch, {"error": "not found"})
        assert not [r for r in records if r.get("status") in ("queued", "error")]
        still = [r for r in records if r.get("status") == "still_running"]
        assert still and still[0]["states"] == {"q1": "unread"}

    def test_a_capacity_wait_does_not_repeat_the_accept_time_sentence(self, monkeypatch) -> None:
        """Deferred for memory at accept, now waiting behind the concurrency cap
        with no sentence of its own: the record names the CURRENT wait."""
        records = self._call(
            monkeypatch,
            {"id": "q1", "done": False, "queued": True, "reason": "concurrency_limit"},
        )
        queued = [r for r in records if r.get("status") == "queued"]
        assert queued and queued[0]["agents"] == {
            "q1": "waiting for a free slot behind the concurrency limit"
        }
        assert _DETAIL not in json.dumps(records)

    def test_a_run_waiting_to_resume_is_running_work_not_unstarted(self, monkeypatch) -> None:
        records = self._call(
            monkeypatch,
            {
                "id": "q1",
                "done": False,
                "queued": True,
                "resuming": True,
                "resuming_reason": "gateway_restart",
            },
        )
        assert not [r for r in records if r.get("status") == "queued"]
        still = [r for r in records if r.get("status") == "still_running"]
        assert still and still[0]["states"] == {"q1": "waiting_to_resume"}

    def test_a_queued_answer_is_reported_once_with_the_latest_reason(self, monkeypatch) -> None:
        later = "low memory: 1.1 GB available, need 4 GB"
        records = self._call(
            monkeypatch,
            {"id": "q1", "done": False, "queued": True, "reason_detail": later},
        )
        assert [r["agents"] for r in records if r.get("status") == "queued"] == [{"q1": later}]
        assert not [r for r in records if r.get("status") == "error"]
        assert not [r for r in records if r.get("status") == "still_running"]

    def test_a_deferred_member_that_started_is_running_not_queued(self, monkeypatch) -> None:
        """Started after its deferral and still going when the wait ended: it is
        a running child, so the never-started record must not name it."""
        records = self._call(monkeypatch, {"id": "q1", "done": False, "turns": 3})
        still = [r for r in records if r.get("status") == "still_running"]
        assert still and still[0]["states"] == {"q1": "running"}
        assert not [r for r in records if r.get("status") == "queued"]

    def test_a_transport_failure_is_unread_not_an_error(self, monkeypatch) -> None:
        """An unreachable gateway says nothing about the row: the member was
        accepted at spawn time, so it is listed as unread, never as failed."""
        records = self._call(monkeypatch, {"error": "connection refused"})
        assert not [r for r in records if r.get("status") in ("queued", "error")]
        still = [r for r in records if r.get("status") == "still_running"]
        assert still and still[0]["states"] == {"q1": "unread"}


class TestSpawnSubAgentsListsEveryUnreadChild:
    """A child that STARTED (not gate-deferred) and whose final read is the
    gateway not answering is listed as still running, with its id, so the caller
    waits for it; a child that finished with an error gets its text."""

    @staticmethod
    def _call(monkeypatch, status: dict) -> list[dict]:
        clock = {"now": 0.0}

        class _Time:
            @staticmethod
            def monotonic() -> float:
                clock["now"] += 30.0
                return clock["now"]

            @staticmethod
            def sleep(_s: float) -> None:
                pass

        def _post(path: str, body: dict, **_kw: object) -> dict:
            if path == "/api/spawn":
                return {"id": "s1", "status": "spawned"}
            return {}

        def _get(path: str, **_kw: object) -> dict:
            return dict(status)

        monkeypatch.setenv("KIROCREW_SPAWN_SUB_AGENTS_MAX_WAIT", "60")
        with (
            patch.object(spawn_tools.mcp_core, "_post", side_effect=_post),
            patch.object(spawn_tools.mcp_core, "_get", side_effect=_get),
            patch.object(spawn_tools.mcp_core, "time", _Time),
            patch.object(spawn_tools.mcp_core, "_resolve_session_key", return_value="chat-1"),
            patch.object(spawn_tools._ResumeHold, "probe", return_value=(True, None)),
        ):
            out = _settle(
                spawn_tools.spawn_sub_agents(
                    "spawn_sub_agents",
                    {
                        "agents": [{"prompt": "summarize the log"}],
                        "solo_reason": "bulk_data",
                        "solo_details": "a large log only the summary of which is needed",
                    },
                )
            )
        return [json.loads(chunk) for chunk in out.split("\n\n")]

    def test_a_started_child_the_gateway_did_not_answer_for_is_still_running(
        self, monkeypatch
    ) -> None:
        records = self._call(
            monkeypatch, {"error": "<urlopen error [Errno 111] Connection refused>"}
        )
        assert not [r for r in records if r.get("status") == "error"]
        still = [r for r in records if r.get("status") == "still_running"]
        assert len(still) == 1
        assert still[0]["task_ids"] == ["s1"] and still[0]["states"] == {"s1": "unread"}

    def test_a_child_that_finished_with_an_error_gets_its_text_and_no_hint(
        self, monkeypatch
    ) -> None:
        records = self._call(
            monkeypatch,
            {"agent": "worker", "done": True, "error": "run failed", "result": "partial"},
        )
        errors = [r for r in records if r.get("status") == "error"]
        assert len(errors) == 1 and errors[0]["error"] == "run failed"
        assert "text" in errors[0] and "hint" not in errors[0]


class TestSpawnSubAgentsWaitsOnlyForStartedWork:
    """A member still queued and not started settles the WAIT: the call returns
    once every member is done, errored or queued, and only members not yet
    settled are polled again."""

    def test_a_queued_member_does_not_hold_the_call(self, monkeypatch) -> None:
        import json

        class _Time:
            now = 0.0

            @classmethod
            def monotonic(cls) -> float:
                cls.now += 0.001  # a deadline the loop could spin against for hours
                return cls.now

            @staticmethod
            def sleep(_s: float) -> None:
                pass

        ids = iter(["a1", "b1", "q1"])
        gets: dict[str, int] = {}
        polls_of_b = {"n": 0}

        def _post(path: str, body: dict, **_kw: object) -> dict:
            if path == "/api/spawn":
                aid = next(ids)
                return {
                    "id": aid,
                    **({"status": "queued", "reason": "low_memory"} if aid == "q1" else {}),
                }
            return {}

        def _get(path: str, **_kw: object) -> dict:
            aid = path.partition("?")[0].rsplit("/", 1)[-1]
            gets[aid] = gets.get(aid, 0) + 1
            if aid == "a1":
                return {"id": "a1", "done": True, "result": "A"}
            if aid == "b1":
                polls_of_b["n"] += 1
                done = polls_of_b["n"] >= 3
                return {"id": "b1", "done": done, **({"result": "B"} if done else {})}
            return {
                "id": "q1",
                "done": False,
                "queued": True,
                "reason": "low_memory",
                "reason_detail": "low memory: 1.1 GB available, need 4 GB",
            }

        monkeypatch.setenv("KIROCREW_SPAWN_SUB_AGENTS_MAX_WAIT", "7200")
        with (
            patch.object(spawn_tools.mcp_core, "_post", side_effect=_post),
            patch.object(spawn_tools.mcp_core, "_get", side_effect=_get),
            patch.object(spawn_tools.mcp_core, "time", _Time),
            patch.object(spawn_tools.mcp_core, "_resolve_session_key", return_value="chat-1"),
            patch.object(spawn_tools._ResumeHold, "probe", return_value=(True, None)),
        ):
            out = _settle(
                spawn_tools.spawn_sub_agents(
                    "spawn_sub_agents",
                    {
                        "agents": [{"prompt": "a"}, {"prompt": "b"}, {"prompt": "q"}],
                        "solo_reason": "bulk_data",
                        "solo_details": "three independent summaries",
                    },
                )
            )
        records = [json.loads(chunk) for chunk in out.split("\n\n")]
        assert [r["status"] for r in records if r.get("agent")] == ["completed", "completed"]
        assert [r["agents"] for r in records if r.get("status") == "queued"] == [
            {"q1": "low memory: 1.1 GB available, need 4 GB"}
        ]
        # a1 settled on the first pass and was not polled again (+1 final read).
        assert gets["a1"] == 2
        # q1 was read once it was reached in the wait, then once in the result.
        assert gets["q1"] == 2


class TestSpawnSubAgentsWaitsOutACapacityQueue:
    def test_a_member_queued_behind_the_cap_is_waited_for(self, monkeypatch) -> None:
        """A wave larger than the cap: the tail answers ``queued`` with
        ``concurrency_limit`` and drains with the wave, so the call keeps
        polling it and returns its result rather than a queued record."""
        import json

        class _Time:
            now = 0.0

            @classmethod
            def monotonic(cls) -> float:
                cls.now += 0.001
                return cls.now

            @staticmethod
            def sleep(_s: float) -> None:
                pass

        polls = {"n": 0}

        def _post(path: str, body: dict, **_kw: object) -> dict:
            return {"id": "c1", "status": "spawned"} if path == "/api/spawn" else {}

        def _get(path: str, **_kw: object) -> dict:
            polls["n"] += 1
            if polls["n"] < 4:
                return {"id": "c1", "done": False, "queued": True, "reason": "concurrency_limit"}
            return {"id": "c1", "done": True, "result": "C"}

        monkeypatch.setenv("KIROCREW_SPAWN_SUB_AGENTS_MAX_WAIT", "7200")
        with (
            patch.object(spawn_tools.mcp_core, "_post", side_effect=_post),
            patch.object(spawn_tools.mcp_core, "_get", side_effect=_get),
            patch.object(spawn_tools.mcp_core, "time", _Time),
            patch.object(spawn_tools.mcp_core, "_resolve_session_key", return_value="chat-1"),
            patch.object(spawn_tools._ResumeHold, "probe", return_value=(True, None)),
        ):
            out = _settle(
                spawn_tools.spawn_sub_agents(
                    "spawn_sub_agents",
                    {
                        "agents": [{"prompt": "c"}],
                        "solo_reason": "bulk_data",
                        "solo_details": "one summary",
                    },
                )
            )
        records = [json.loads(chunk) for chunk in out.split("\n\n")]
        assert [r["status"] for r in records if r.get("agent")] == ["completed"]
        assert not [r for r in records if r.get("status") == "queued"]


class TestSpawnStatusAndListShowAQueuedRun:
    """``spawn_status`` / ``spawn_list`` render a spawn that has no run yet as
    queued, with its reason, rather than "not found" / "No subagents running."."""

    def test_spawn_status_says_queued_and_why(self) -> None:
        answer = {
            "id": "q1",
            "task": "summarize",
            "done": False,
            "queued": True,
            "elapsed": 12,
            "reason": "low_memory",
            "reason_detail": _DETAIL,
        }
        with patch.object(spawn_tools.mcp_core, "_get", return_value=answer):
            out = spawn_tools.spawn_status("spawn_status", {"agent_id": "q1"})
        assert out.splitlines()[0] == "[QUEUED · 12s]"
        assert _DETAIL in out
        assert "do not spawn it again" in out
        assert "RUNNING" not in out and "Error" not in out

    def test_spawn_status_names_the_kind_without_a_sentence(self) -> None:
        answer = {"id": "q1", "done": False, "queued": True, "reason": "concurrency_limit"}
        with patch.object(spawn_tools.mcp_core, "_get", return_value=answer):
            out = spawn_tools.spawn_status("spawn_status", {"agent_id": "q1"})
        assert out.startswith("[QUEUED]")
        assert "concurrency limit" in out

    def test_spawn_list_lists_queued_rows_apart_from_runs(self) -> None:
        answer = {
            "agents": [],
            "queued": [
                {"id": "q1", "task": "summarize the log", "reason_detail": _DETAIL},
                {"id": "q2", "task": "second", "reason": "concurrency_limit"},
            ],
        }
        with (
            patch.object(spawn_tools.mcp_core, "_get", return_value=answer),
            patch.object(spawn_tools.mcp_core, "list_agents", return_value=[]),
        ):
            out = spawn_tools.spawn_list("spawn_list", {})
        assert "No subagents running." not in out
        assert f"q1  [queued] (not started: {_DETAIL})  summarize the log" in out
        assert "q2  [queued] (not started: waiting for a free slot behind the concurrency" in out

    def test_spawn_list_says_when_the_queued_list_is_partial(self) -> None:
        answer = {
            "agents": [],
            "queued": [{"id": "q1", "task": "oldest", "reason": "low_memory"}],
            "queued_truncated": True,
        }
        with (
            patch.object(spawn_tools.mcp_core, "_get", return_value=answer),
            patch.object(spawn_tools.mcp_core, "list_agents", return_value=[]),
        ):
            out = spawn_tools.spawn_list("spawn_list", {})
        assert "the queued list is partial" in out
        assert "do not spawn them again" in out

    def test_spawn_list_with_nothing_running_or_queued_is_unchanged(self) -> None:
        with (
            patch.object(spawn_tools.mcp_core, "_get", return_value={"agents": []}),
            patch.object(spawn_tools.mcp_core, "list_agents", return_value=[]),
        ):
            out = spawn_tools.spawn_list("spawn_list", {})
        assert out.splitlines()[0] == "No subagents running."

    def test_spawn_list_reports_a_failed_gateway_read(self) -> None:
        """A read that failed is not an empty list: the caller must not be told
        its runs do not exist, so the error is reported as ``spawn_status`` does.
        The roster is read from disk, not the gateway, so it is still listed."""
        with (
            patch.object(spawn_tools.mcp_core, "_get", return_value={"error": "timed out"}),
            patch.object(
                spawn_tools.mcp_core, "list_agents", return_value=[SimpleNamespace(name="scout")]
            ),
        ):
            out = spawn_tools.spawn_list("spawn_list", {})
        assert out.splitlines() == ["Error: timed out", "", "Available agents: scout"]


class TestSpawnSubAgentsReleasesDeferredMembers:
    """A member settled because a gate deferral holds it is named to the gateway
    once, before the resume hold, so the parent's wait stops awaiting it. Only a
    nested parent (``subagent:``) has a wait to release; a chat turn sends none."""

    @staticmethod
    def _wave(monkeypatch, parent: str, *, release_answers: list[dict] | None = None):
        class _Time:
            now = 0.0

            @classmethod
            def monotonic(cls) -> float:
                cls.now += 0.001
                return cls.now

            @staticmethod
            def sleep(_s: float) -> None:
                pass

        ids = iter(["a1", "q1"])
        calls: list[tuple[str, str, object]] = []
        polls_of_a = {"n": 0}
        resume = iter([{"known": True, "granted": False}, {"known": True, "granted": True}])
        releases = iter(release_answers or [])

        def _post(path: str, body: dict, **kw: object) -> dict:
            calls.append(("POST", path, body))
            if path == "/api/spawn":
                aid = next(ids)
                return {
                    "id": aid,
                    **({"status": "queued", "reason": "low_memory"} if aid == "q1" else {}),
                }
            if path.endswith("/release-deferred"):
                assert kw.get("session_key") == parent
                return next(releases, {"released": body["ids"], "resumed": False})
            return {}

        def _get(path: str, **_kw: object) -> dict:
            if "/resume" in path:
                calls.append(("GET", path, None))
                return next(resume)
            # A status read, less the hold the wait asks the gateway for.
            path = path.partition("?")[0]
            calls.append(("GET", path, None))
            aid = path.rsplit("/", 1)[-1]
            if aid == "a1":
                polls_of_a["n"] += 1
                done = polls_of_a["n"] >= 3
                return {"id": "a1", "done": done, **({"result": "A"} if done else {})}
            return {
                "id": "q1",
                "done": False,
                "queued": True,
                "reason": "low_memory",
                "reason_detail": _DETAIL,
            }

        monkeypatch.setenv("KIROCREW_SPAWN_SUB_AGENTS_MAX_WAIT", "7200")
        with (
            patch.object(spawn_tools.mcp_core, "_post", side_effect=_post),
            patch.object(spawn_tools.mcp_core, "_get", side_effect=_get),
            patch.object(spawn_tools.mcp_core, "time", _Time),
            patch.object(spawn_tools.mcp_core, "_resolve_session_key", return_value=parent),
            patch("kiro_crew.mcp_core.sel"),
        ):
            out = _settle(
                spawn_tools.spawn_sub_agents(
                    "spawn_sub_agents",
                    {"agents": [{"prompt": "a"}, {"prompt": "q"}]},
                )
            )
        return out, calls

    def test_a_deferred_member_is_settled_once_and_released_once(self, monkeypatch) -> None:
        out, calls = self._wave(monkeypatch, "subagent:p7")
        releases = [c for c in calls if c[1].endswith("/release-deferred")]
        assert releases == [("POST", "/api/spawn/p7/release-deferred", {"ids": ["q1"]})]
        holds = [i for i, c in enumerate(calls) if "/resume" in c[1]]
        assert len(holds) == 2, "the call returns once the second probe grants"
        assert calls.index(releases[0]) < holds[0], "released before the first probe"
        # q1 was read once in the wait (then settled) and once more in the result.
        assert [c for c in calls if c[1] == "/api/spawn/q1"] == [("GET", "/api/spawn/q1", None)] * 2
        records = [json.loads(chunk) for chunk in out.split("\n\n")]
        assert [r["status"] for r in records if r.get("agent")] == ["completed"]
        assert [r["agents"] for r in records if r.get("status") == "queued"] == [{"q1": _DETAIL}]

    def test_a_release_that_failed_in_transport_is_sent_again(self, monkeypatch) -> None:
        _out, calls = self._wave(
            monkeypatch, "subagent:p7", release_answers=[{"transport_error": True}]
        )
        releases = [c for c in calls if c[1].endswith("/release-deferred")]
        assert len(releases) == 2, "re-sent on the next probe, then not again"

    def test_a_release_that_was_never_sent_is_sent_again(self, monkeypatch) -> None:
        never_sent = spawn_tools.mcp_core._transport_failure(
            urllib.error.URLError(FileNotFoundError(2, "no agent socket")), True
        )
        _out, calls = self._wave(monkeypatch, "subagent:p7", release_answers=[never_sent])
        releases = [c for c in calls if c[1].endswith("/release-deferred")]
        assert len(releases) == 2, "nothing reached the gateway, so it is sent on the next probe"

    def test_a_release_that_got_a_store_outage_is_sent_again(self, monkeypatch) -> None:
        _out, calls = self._wave(
            monkeypatch,
            "subagent:p7",
            release_answers=[
                {
                    "error": "task store unavailable; retry later",
                    "code": "task_store_unavailable",
                    "retry": True,
                }
            ],
        )
        releases = [c for c in calls if c[1].endswith("/release-deferred")]
        assert len(releases) == 2, "re-sent after the 503 answer, then not again"

    def test_a_release_that_fails_twice_survives_failed_probes(self) -> None:
        """Release fails, the next probe fails too, and the hold must stay open.

        Ending the hold on a failed probe would advance to collection and the
        release would never be sent again, so the gateway would keep counting
        the deferred member among those the parent awaits. The release is
        resent on each following step until a final answer lands.
        """
        import time

        posts: list[dict] = []
        answers = iter(
            [
                {"error": "connect failed", "transport_error": True},
                {"error": "connection refused", "refused": True},
                {"released": ["q1"], "resumed": False},
            ]
        )
        probes = iter(
            [
                {"error": "gateway unreachable"},
                {"error": "gateway unreachable"},
                {"known": True, "granted": True},
            ]
        )

        def _post(path: str, body: dict, **_kw: object) -> dict:
            posts.append(body)
            return next(answers)

        hold = spawn_tools._ResumeHold("subagent:p7", time.monotonic() + 60)
        with (
            patch.object(spawn_tools.mcp_core, "_post", side_effect=_post),
            patch.object(spawn_tools.mcp_core, "_get", side_effect=lambda *_a, **_k: next(probes)),
        ):
            for step in range(3):
                hold.release_deferred({"q1"})
                done, _note = hold.probe()
                assert done is (step == 2), f"step {step}: hold ended while release owed"
        assert posts == [{"ids": ["q1"]}] * 3, "release resent until its final answer"
        assert hold.released and not hold.release_pending

    def test_a_chat_turn_parent_sends_no_release(self, monkeypatch) -> None:
        out, calls = self._wave(monkeypatch, "chat-1")
        assert not [c for c in calls if c[1].endswith("/release-deferred")]
        assert not [c for c in calls if "/resume" in c[1]]
        assert '"completed"' in out
