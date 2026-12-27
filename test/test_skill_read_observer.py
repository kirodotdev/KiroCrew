"""Skill-read observation at the ACP layer.

The ACP layer is the only place that sees every surface's tool calls, so the
observer lives there rather than in each surface's event handler -- in one
``SkillReadTracker`` that both transports (``AcpClient`` and the shared
runtime's ``AcpSessionHandle``) own and feed. These tests
pin the properties that make it safe: the cheap gate that keeps unrelated tool
calls off the filesystem, the dedup that stops one read being credited twice
when both the initial ``tool_call`` and its refinement carry arguments, and the
two-phase split that withholds the credit until the tool reports completion.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.skill_usage import (
    get_global_skill_read_observer,
    names_skill_file,
    register_skill_read_observer,
    set_global_skill_read_observer,
)


class TestMentionsSkillFile:
    def test_shell_command_naming_a_skill(self):
        assert names_skill_file(None, "cat /x/skills/a/SKILL.md") is True

    def test_read_tool_path(self):
        assert names_skill_file({"path": "/x/skills/a/SKILL.md"}, None) is True

    def test_list_valued_paths(self):
        assert names_skill_file({"paths": ["/a/SKILL.md"]}, None) is True

    def test_kiro_read_tool_batches_its_targets(self):
        # kiro-cli's `read` nests every target inside `operations`, so a scan
        # of top-level values alone sees none of its paths.
        params = {"operations": [{"mode": "Line", "path": "/x/skills/a/SKILL.md"}]}
        assert names_skill_file(params, None) is True
        assert (
            names_skill_file({"operations": [{"mode": "Line", "path": "/etc/hosts"}]}, None)
            is False
        )

    def test_odd_shapes_inside_a_sequence_are_tolerated(self):
        assert names_skill_file({"operations": [None, 1, {"path": 42}]}, None) is False

    def test_unrelated_call_is_gated_out(self):
        assert names_skill_file({"path": "/etc/hosts"}, None) is False
        assert names_skill_file(None, "ls -la") is False
        assert names_skill_file(None, None) is False

    def test_non_dict_and_odd_values_are_tolerated(self):
        # Tool arguments are model-authored and may hold any shape.
        assert names_skill_file("nope", None) is False  # type: ignore[arg-type]
        assert names_skill_file({"path": 42, "x": [None, 1]}, None) is False

    def test_any_argument_name_counts(self):
        # The gate is deliberately name-agnostic: it decides only whether the
        # offloaded resolver is worth calling, and the resolver applies the
        # read-intent rules. Narrowing it here would let a differently-named
        # argument slip past observation entirely.
        assert names_skill_file({"whatever": "/a/SKILL.md"}, None) is True


class _Observer:
    """Records both phases so a test can tell resolution from crediting."""

    def __init__(self, keys=("alpha",), fail_resolve=False, fail_credit=False, openings=None):
        self._keys = list(keys)
        self._openings = openings
        self._fail_resolve = fail_resolve
        self._fail_credit = fail_credit
        self.resolved: list[tuple[str, dict | None, str | None]] = []
        self.credited: list[list[str]] = []

    def resolve_tool_read_openings(self, tool_name="", raw_params=None, command=None):
        if self._fail_resolve:
            raise RuntimeError("resolve exploded")
        self.resolved.append((tool_name, raw_params, command))
        if self._openings is not None:
            return dict(self._openings)
        return {key: f"---\nname: {key}\n" for key in self._keys}

    def credit_skill_reads(self, keys):
        if self._fail_credit:
            raise RuntimeError("credit exploded")
        self.credited.append(list(keys))


class _FakeClient:
    """One session's share of the observation: the tracker both transports own.

    Exercises production logic without booting a harness subprocess. The
    wiring of each transport's dispatch loop to this tracker is pinned
    elsewhere (``test_acp_session_handle_skill_reads``, the client coverage).
    """

    def __init__(self):
        from kiro_crew.acp.skill_reads import SkillReadTracker

        self._tracker = SkillReadTracker()

    async def call(self, event):
        await self._tracker.note(event)

    def result(self, event):
        self._tracker.credit(event)


def _call_event(tool_call_id="t1", raw=None, command=None, tool_name="fs_read"):
    return SimpleNamespace(
        tool_call_id=tool_call_id,
        raw_tool_params=raw,
        shell_command=command,
        tool_name=tool_name,
    )


def _result_event(tool_call_id="t1", final=True, status=None, output=""):
    return SimpleNamespace(
        tool_call_id=tool_call_id,
        tool_final=final,
        tool_status=status or ("completed" if final else "in_progress"),
        tool_output=output,
    )


SKILL_ARGS = {"path": "/x/a/SKILL.md"}


class TestRegistrationIsNotRouteDependent:
    """Every runtime that owns a ContextBuilder must register the observer.

    Route-dependent crediting is the bias this feature exists to remove, so a
    runtime that records nothing would ship a smaller version of the same
    defect. The entry-point assertions read each module's SOURCE, because
    booting three runtimes in a unit test would prove less and cost more.
    """

    def setup_method(self):
        self._prior = get_global_skill_read_observer()

    def teardown_method(self):
        set_global_skill_read_observer(self._prior)

    def test_the_first_candidate_with_a_loader_wins(self):
        class _Ctx:
            skills = "loader-sentinel"

        assert register_skill_read_observer(_Ctx()) is True
        assert get_global_skill_read_observer() == "loader-sentinel"

    def test_a_later_candidate_is_used_when_the_first_has_none(self):
        # The API-server path builds its state without a context_builder and
        # reaches the loader through the task runner; registering only the first
        # candidate would leave that whole route crediting nothing.
        class _Runner:
            skills = "runner-loader"

        set_global_skill_read_observer(None)
        assert register_skill_read_observer(None, _Runner()) is True
        assert get_global_skill_read_observer() == "runner-loader"

    def test_no_candidate_reports_a_miss_rather_than_installing(self):
        set_global_skill_read_observer(None)
        assert register_skill_read_observer(None, object()) is False
        assert get_global_skill_read_observer() is None

    def test_both_server_entry_points_register(self):
        from pathlib import Path

        import kiro_crew.dashboard.server as mod

        src = "".join(
            path.read_text(encoding="utf-8")
            for path in (
                Path(mod.__file__),
                Path(mod.__file__).parent / "server_runtime" / "api_entrypoint.py",
            )
        )
        for entry in ("async def start_dashboard(", "async def start_api_server("):
            assert entry in src
        assert src.count("register_skill_read_observer(") == 2

    def test_the_api_server_path_passes_the_task_runner_context(self):
        from pathlib import Path

        import kiro_crew.dashboard.server as mod

        src = (Path(mod.__file__).parent / "server_runtime" / "api_entrypoint.py").read_text(
            encoding="utf-8"
        )
        assert 'getattr(task_runner, "_ctx", None)' in src

    def test_the_cli_entry_point_registers_without_importing_the_dashboard(self):
        import sys
        from pathlib import Path

        import kiro_crew.cli_server as mod

        src = "".join(
            Path(sys.modules[m].__file__).read_text(encoding="utf-8")
            for m in (mod.__name__, *mod._OWNERS)
        )
        assert "register_skill_read_observer(ctx)" in src
        # The helper is homed in a leaf module, so no runtime needs to import
        # another surface just to register.
        assert "from kiro_crew.dashboard.server import register" not in src


class TestObserveSkillRead:
    def setup_method(self):
        self._prior = get_global_skill_read_observer()

    def teardown_method(self):
        set_global_skill_read_observer(self._prior)

    @pytest.mark.asyncio
    async def test_credit_waits_for_the_tool_to_complete(self):
        # A read that is resolved but never completes must leave no delivery --
        # otherwise a denied or failed read persists a false hit.
        obs = _Observer()
        set_global_skill_read_observer(obs)
        client = _FakeClient()
        await client.call(_call_event(raw=SKILL_ARGS))
        assert obs.resolved and obs.credited == []
        client.result(_result_event())
        assert obs.credited == [["alpha"]]

    @pytest.mark.asyncio
    async def test_unfinished_result_does_not_credit(self):
        obs = _Observer()
        set_global_skill_read_observer(obs)
        client = _FakeClient()
        await client.call(_call_event(raw=SKILL_ARGS))
        client.result(_result_event(final=False))
        assert obs.credited == []

    @pytest.mark.asyncio
    async def test_a_failed_result_credits_what_its_output_proves_and_keeps_the_rest(self):
        # `cat a/SKILL.md b/SKILL.md; false` can print a's opening but not b's (b past
        # the output's head, say); b stays noted for a completion under the same id.
        obs = _Observer(keys=("alpha", "beta"))
        set_global_skill_read_observer(obs)
        client = _FakeClient()
        await client.call(_call_event(raw=SKILL_ARGS))
        client.result(_result_event(final=False, status="failed", output="---\nname: alpha\n..."))
        assert obs.credited == [["alpha"]]
        assert list(client._tracker.pending.values()) == [["beta"]]
        assert client._tracker.openings["beta"] == "---\nname: beta\n"
        client.result(_result_event())
        assert obs.credited == [["alpha"], ["beta"]]
        assert client._tracker.pending == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("opening", ["\n", "\n\n", "\r\n\r\n", " \n"])
    async def test_an_opening_of_only_whitespace_proves_nothing(self, opening):
        # KAS reports a rejected call failed, with a refusal that holds line breaks.
        obs = _Observer(openings={"alpha": opening})
        set_global_skill_read_observer(obs)
        client = _FakeClient()
        await client.call(_call_event(raw=SKILL_ARGS))
        refusal = "Output:\nThe user rejected this tool call.\n\nExit Code: -1"
        client.result(_result_event(final=False, status="failed", output=refusal))
        assert obs.credited == []
        assert len(client._tracker.pending) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("alpha", "beta", "credited", "kept"),
        [
            ("---\nname: shared\n", "---\nname: shared\n", [], [["alpha", "beta"]]),
            ("---\nname: shared\nbody\n", "---\nname: shared\n", [["alpha"]], [["beta"]]),
        ],
        ids=["equal", "contained"],
    )
    async def test_a_failed_result_proves_no_skill_whose_opening_another_shares(
        self, alpha, beta, credited, kept
    ):
        # `cat a/SKILL.md; false && cat b/SKILL.md` prints only a's body, which also holds
        # b's opening when the two open alike or b's whole file is a's head; a repeat
        # of the failed frame proves nothing more.
        obs = _Observer(openings={"alpha": alpha, "beta": beta})
        set_global_skill_read_observer(obs)
        client = _FakeClient()
        await client.call(_call_event(raw=SKILL_ARGS))
        client.result(_result_event(final=False, status="failed", output=alpha + "..."))
        client.result(_result_event(final=False, status="failed", output=alpha + "..."))
        assert obs.credited == credited
        assert list(client._tracker.pending.values()) == kept
        client.result(_result_event())
        assert obs.credited == credited + kept
        assert client._tracker.pending == {}

    @pytest.mark.asyncio
    async def test_same_tool_call_resolves_once(self):
        # The arguments arrive on the initial tool_call for some providers and
        # only on the refinement for others; both are observed, so without dedup
        # a single read would be resolved -- and credited -- twice.
        obs = _Observer()
        set_global_skill_read_observer(obs)
        client = _FakeClient()
        ev = _call_event(raw=SKILL_ARGS)
        await client.call(ev)
        await client.call(ev)
        assert len(obs.resolved) == 1
        client.result(_result_event())
        assert obs.credited == [["alpha"]]

    @pytest.mark.asyncio
    async def test_a_second_result_for_the_same_call_does_not_double_credit(self):
        obs = _Observer()
        set_global_skill_read_observer(obs)
        client = _FakeClient()
        await client.call(_call_event(raw=SKILL_ARGS))
        client.result(_result_event())
        client.result(_result_event())
        assert obs.credited == [["alpha"]]

    @pytest.mark.asyncio
    async def test_an_oversized_tool_call_id_is_retained_as_a_fixed_size_key(self):
        # toolCallId is backend-authored with no length bound; the tracker keys
        # its rows by a digest so the count cap bounds memory, and the completion
        # frame still finds the row its call wrote.
        obs = _Observer()
        set_global_skill_read_observer(obs)
        client = _FakeClient()
        huge = "x" * 4096
        await client.call(_call_event(huge, raw=SKILL_ARGS))
        tracker = client._tracker
        assert all(len(k) == 64 for k in tracker.noted)
        assert all(len(k) == 64 for k in tracker.pending)
        client.result(_result_event(huge))
        assert obs.credited == [["alpha"]]
        assert tracker.pending == {}

    @pytest.mark.asyncio
    async def test_a_non_string_tool_call_id_is_tolerated_and_credits_nothing(self):
        # toolCallId is backend-authored and the result event carries it
        # unconverted; an integer must neither abort the dispatch loop nor
        # match a noted call.
        obs = _Observer()
        set_global_skill_read_observer(obs)
        client = _FakeClient()
        await client.call(_call_event(raw=SKILL_ARGS))
        client.result(_result_event(7))  # type: ignore[arg-type]
        await client.call(_call_event(7, raw=SKILL_ARGS))  # type: ignore[arg-type]
        assert obs.credited == []
        client.result(_result_event())
        assert obs.credited == [["alpha"]]

    @pytest.mark.asyncio
    async def test_distinct_tool_calls_are_both_credited(self):
        obs = _Observer()
        set_global_skill_read_observer(obs)
        client = _FakeClient()
        await client.call(_call_event("t1", raw=SKILL_ARGS))
        await client.call(_call_event("t2", raw={"path": "/x/b/SKILL.md"}))
        client.result(_result_event("t1"))
        client.result(_result_event("t2"))
        assert len(obs.credited) == 2

    @pytest.mark.asyncio
    async def test_unrelated_tool_call_never_reaches_the_observer(self):
        obs = _Observer()
        set_global_skill_read_observer(obs)
        await _FakeClient().call(_call_event(raw={"path": "/etc/hosts"}))
        assert obs.resolved == []

    @pytest.mark.asyncio
    async def test_resolver_returning_nothing_credits_nothing(self):
        # A non-read tool naming a skill resolves to no keys; the result must
        # then credit nothing rather than crediting an empty read.
        obs = _Observer(keys=())
        set_global_skill_read_observer(obs)
        client = _FakeClient()
        await client.call(_call_event(raw=SKILL_ARGS, tool_name="fs_write"))
        client.result(_result_event())
        assert obs.credited == []

    @pytest.mark.asyncio
    async def test_no_observer_registered_is_a_noop(self):
        set_global_skill_read_observer(None)
        client = _FakeClient()
        await client.call(_call_event(raw=SKILL_ARGS))
        client.result(_result_event())
        assert client._tracker.noted == set()
        assert client._tracker.pending == {}

    @pytest.mark.asyncio
    async def test_resolver_failure_does_not_propagate(self):
        set_global_skill_read_observer(_Observer(fail_resolve=True))
        client = _FakeClient()
        await client.call(_call_event(raw=SKILL_ARGS))
        assert len(client._tracker.noted) == 1
        assert client._tracker.pending == {}

    @pytest.mark.asyncio
    async def test_credit_failure_does_not_propagate(self):
        # Telemetry must never disturb the tool call it observes.
        obs = _Observer(fail_credit=True)
        set_global_skill_read_observer(obs)
        client = _FakeClient()
        await client.call(_call_event(raw=SKILL_ARGS))
        assert list(client._tracker.pending.values()) == [["alpha"]]
        client.result(_result_event())
        assert client._tracker.pending == {}
        assert obs.credited == []

    @pytest.mark.asyncio
    async def test_resolution_runs_off_the_event_loop(self):
        # A skills-tree walk on the loop stalls every session in the gateway,
        # so the resolver must not execute on the loop's thread.
        import threading

        loop_thread = threading.get_ident()
        seen: list[int] = []

        class _ThreadProbe(_Observer):
            def resolve_tool_read_openings(self, tool_name="", raw_params=None, command=None):
                seen.append(threading.get_ident())
                return {"alpha": ""}

        set_global_skill_read_observer(_ThreadProbe())
        await _FakeClient().call(_call_event(raw=SKILL_ARGS))
        assert seen and seen[0] != loop_thread
