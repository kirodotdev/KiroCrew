"""A start on a shared kiro-cli runtime for an agent created after that runtime's
skill views were prepared reaches ``session/set_mode`` on the agent's fresh view.

The runtime frames every inbound ``availableModes`` through the projection it
adopted last, and that framing hides every agent the projection has no view for.
An agent whose spec was written after that preparation (a new agent a person or a
Bot created, then handed work to) is hidden that way although kiro-cli lists it.
Guard (A) in ``_finish_create_session`` reads that framed answer, so without one
fresh preparation the start is refused as "not available" and every later start
of the same agent sees the same stale framing.

Every row drives the real ``create_session`` with the reader's framing applied to
the fake host's answer, and counts the preparations and the ``set_mode`` requests.
What must not change: an advertised agent gains no preparation; a missing agent,
a host built-in and an agent whose view was refused keep today's refusal; a fresh
alias the host has not loaded is still refused by the bracket's own check.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _make_runtime

from kiro_crew.acp import runtime as runtime_mod
from kiro_crew.acp.runtime import AcpRuntimeError, AcpSessionHandle
from kiro_crew.acp.session_handle import AcpModeNotFound
from kiro_crew.acp.skill_projection import NativeSkillProjection
from kiro_crew.acp.types import METHOD_SESSION_NEW, METHOD_SESSION_TERMINATE, METHOD_SET_MODE

LAUNCH = "crew-lead"
NEW_AGENT = "researcher"
LAUNCH_ALIAS = "kirocrew-skill-view-" + "a" * 24
NEW_AGENT_ALIAS = "kirocrew-skill-view-" + "b" * 24


@pytest.fixture
def agents_dir(tmp_path, monkeypatch):
    """The agents directory, with the new agent's valid spec written after the spawn."""
    from kiro_crew import agent as agent_mod

    monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", tmp_path)
    (tmp_path / f"{NEW_AGENT}.json").write_text(
        json.dumps({"name": NEW_AGENT, "description": "r", "tools": ["fs_read"]}),
        encoding="utf-8",
    )
    return tmp_path


class _Rig:
    """A shared runtime spawned as ``LAUNCH``, before ``researcher.json`` existed."""

    def __init__(self, *, fresh: dict[str, str], unloaded: frozenset[str] = frozenset()):
        self.rt, _, _ = _make_runtime()
        self.rt._agent = LAUNCH
        self.rt._finish_session_init = MagicMock(return_value=[])  # type: ignore[method-assign]
        spawn = NativeSkillProjection({LAUNCH: LAUNCH_ALIAS})
        self.rt._spawn_skill_projection = spawn
        self.rt._native_skill_projection = spawn
        self.fresh = fresh
        self.unloaded = unloaded
        self.sent: list[tuple[str, dict]] = []
        self.preparations = 0
        self.lists_new_agent = True
        # Runs after the answer is framed and before Guard (A) reads it: what
        # another start on the same runtime does in that window.
        self.after_new: Callable[[], None] | None = None
        self.rt._send_and_await = self._host  # type: ignore[method-assign]

    async def _host(self, method, params, timeout=None, **_kw):
        self.sent.append((method, params))
        if method == METHOD_SESSION_NEW:
            # kiro-cli rescanned its agents directory after the new spec was
            # written, so it lists the agent under its authored id. The reader
            # frames the answer through the projection adopted at this moment.
            modes = [{"id": LAUNCH_ALIAS}]
            if self.lists_new_agent:
                modes.append({"id": NEW_AGENT})
            raw = {
                "sessionId": f"s{len(self.sent)}",
                "modes": {"currentModeId": LAUNCH_ALIAS, "availableModes": modes},
            }
            projection = self.rt._native_skill_projection
            framed = projection.frame(raw) if projection is not None else raw
            if self.after_new is not None:
                self.after_new()
            return framed
        if method == METHOD_SET_MODE and params["modeId"] in self.unloaded:
            mode = params["modeId"]
            raise AcpModeNotFound(f"Mode '{mode}' not found", mode)
        return {}

    def _prepare(self, *_a, **_kw) -> NativeSkillProjection:
        self.preparations += 1
        return NativeSkillProjection(dict(self.fresh))

    def set_modes(self) -> list[str]:
        return [p["modeId"] for m, p in self.sent if m == METHOD_SET_MODE]

    def terminates(self) -> list[str]:
        return [p["sessionId"] for m, p in self.sent if m == METHOD_SESSION_TERMINATE]

    def adopt(self, views: dict[str, str]) -> None:
        """Adopt *views* the way another start's preparation would."""
        generation = self.rt._issue_skill_projection_generation()
        assert self.rt._adopt_skill_projection(NativeSkillProjection(dict(views)), generation)

    async def start(self, agent: str) -> str:
        with (
            patch(
                "kiro_crew.acp.skill_projection.prepare_native_skill_projection",
                side_effect=self._prepare,
            ),
            patch("kiro_crew.agent.require_unchanged_derived_spec", return_value=None),
            patch("kiro_crew.agent.require_fresh_derived_spec", return_value=None),
            patch("kiro_crew.agent.require_shared_template_within_ceiling", return_value=None),
            patch.object(AcpSessionHandle, "drain_init", AsyncMock()),
        ):
            try:
                await self.rt.create_session(agent=agent, mcp_servers=[])
            except AcpRuntimeError as exc:
                return str(exc)
        return "started"


_WITH_NEW_AGENT = {LAUNCH: LAUNCH_ALIAS, NEW_AGENT: NEW_AGENT_ALIAS}


@pytest.mark.asyncio
@pytest.mark.parametrize("starts", [1, 3, 5])
async def test_an_agent_created_after_the_views_were_prepared_is_activated(agents_dir, starts):
    rig = _Rig(fresh=_WITH_NEW_AGENT)
    outcomes = [await rig.start(NEW_AGENT) for _ in range(starts)]
    # Every start runs the new agent on its fresh view; none is refused.
    assert outcomes == ["started"] * starts, outcomes[:1]
    assert rig.set_modes() == [NEW_AGENT_ALIAS] * starts
    assert rig.terminates() == []
    # One preparation on the refusal branch for the first start, then the
    # bracket's own one per start.
    assert rig.preparations == 1 + starts


@pytest.mark.asyncio
async def test_an_agent_the_adopted_views_already_show_gains_no_preparation(agents_dir):
    rig = _Rig(fresh=_WITH_NEW_AGENT)
    rig.adopt(_WITH_NEW_AGENT)
    assert await rig.start(NEW_AGENT) == "started"
    assert rig.set_modes() == [NEW_AGENT_ALIAS]
    assert rig.preparations == 1  # the bracket's own; none on the refusal branch


@pytest.mark.asyncio
async def test_a_view_another_start_adopted_while_this_one_waited_counts(agents_dir):
    # Another start of the new agent holds the projection lock and adopts views
    # that hold it; this start, refused on the stale framing, waits for the lock.
    rig = _Rig(fresh=_WITH_NEW_AGENT)
    real_lock = rig.rt._skill_projection_lock
    entries = 0

    @contextlib.asynccontextmanager
    async def lock_another_start_held():
        nonlocal entries
        entries += 1
        async with real_lock():
            if entries == 1:
                rig.adopt(_WITH_NEW_AGENT)
            yield

    rig.rt._skill_projection_lock = lock_another_start_held  # type: ignore[method-assign]
    assert await rig.start(NEW_AGENT) == "started"
    assert rig.set_modes() == [NEW_AGENT_ALIAS]
    assert rig.preparations == 1  # the bracket's own; the adopted view is reused


@pytest.mark.asyncio
async def test_the_launch_agent_starts_as_before(agents_dir):
    rig = _Rig(fresh=_WITH_NEW_AGENT)
    assert await rig.start(LAUNCH) == "started"
    assert rig.set_modes() == [LAUNCH_ALIAS]
    assert rig.preparations == 1  # the bracket's own; none on the refusal branch


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", ["ghost", "kiro_default"])
async def test_an_agent_no_fresh_view_holds_is_refused_as_before(agents_dir, agent):
    # ``ghost`` has no spec anywhere; ``kiro_default`` is the host's own agent.
    rig = _Rig(fresh={LAUNCH: LAUNCH_ALIAS})
    message = await rig.start(agent)
    assert message.startswith(f"Agent mode {agent!r} is not available on this session")
    assert "likely missing" in message
    assert rig.set_modes() == []
    assert rig.preparations == 1
    assert rig.terminates() == ["s1"]  # the refused session is closed once


@pytest.mark.asyncio
async def test_an_agent_whose_view_was_refused_is_refused_without_preparing(agents_dir):
    rig = _Rig(fresh=_WITH_NEW_AGENT)
    rig.rt._native_skill_projection.errors[NEW_AGENT] = "skill_search is explicitly excluded"
    message = await rig.start(NEW_AGENT)
    assert "skill view refused it" in message
    assert rig.set_modes() == []
    assert rig.preparations == 0
    assert rig.terminates() == ["s1"]


@pytest.mark.asyncio
async def test_a_fresh_view_the_host_has_not_loaded_is_still_refused(agents_dir, monkeypatch):
    from kiro_crew.acp import skill_projection

    monkeypatch.setattr(skill_projection, "announce_alias", lambda _alias: None)
    # No retry: the first "not found" answer is the last, so no backoff runs.
    monkeypatch.setattr(  # flake-ok: removes the product's retry backoff; nothing waits on it
        runtime_mod, "_PROJECTED_MODE_RETRY_DELAYS_SECS", ()
    )
    rig = _Rig(fresh=_WITH_NEW_AGENT, unloaded=frozenset({NEW_AGENT_ALIAS}))
    message = await rig.start(NEW_AGENT)
    # The bracket's own check: no other copy of the agent is activated in its place.
    assert "has not loaded its new skill view" in message
    assert rig.set_modes() == [NEW_AGENT_ALIAS]
    assert rig.terminates() == ["s1"]


@pytest.mark.asyncio
async def test_a_preparation_that_fails_keeps_todays_refusal(agents_dir):
    # A spec read that raises on the refusal branch is not the start's answer:
    # the start is refused with today's wording and its session closed once.
    rig = _Rig(fresh=_WITH_NEW_AGENT)

    def unreadable(*_a, **_kw):
        rig.preparations += 1
        raise OSError("agents directory unreadable")

    rig._prepare = unreadable  # type: ignore[method-assign]
    message = await rig.start(NEW_AGENT)
    assert message.startswith(f"Agent mode {NEW_AGENT!r} is not available on this session")
    assert rig.set_modes() == []
    assert rig.preparations == 1
    assert rig.terminates() == ["s1"]


@pytest.mark.asyncio
async def test_a_view_another_start_adopted_after_this_answer_was_framed_counts(agents_dir):
    # Another start of the new agent adopts views that hold it after this
    # start's answer was framed through the stale ones and before Guard (A)
    # reads it: the adopted view is the evidence, so this start runs the agent.
    rig = _Rig(fresh=_WITH_NEW_AGENT)
    rig.after_new = lambda: rig.adopt(_WITH_NEW_AGENT)
    assert await rig.start(NEW_AGENT) == "started"
    assert rig.set_modes() == [NEW_AGENT_ALIAS]
    assert rig.terminates() == []
    assert rig.preparations == 1  # the bracket's own; the adopted view is reused


@pytest.mark.asyncio
async def test_an_adopted_view_the_host_has_not_loaded_still_closes_the_session(
    agents_dir, monkeypatch
):
    # The same race, but the bracket's own set_mode on the fresh alias fails:
    # the start is refused and its session closed once, so Guard (A) stays
    # fail-closed after the adopted view let the start through.
    from kiro_crew.acp import skill_projection

    monkeypatch.setattr(skill_projection, "announce_alias", lambda _alias: None)
    monkeypatch.setattr(  # flake-ok: removes the product's retry backoff; nothing waits on it
        runtime_mod, "_PROJECTED_MODE_RETRY_DELAYS_SECS", ()
    )
    rig = _Rig(fresh=_WITH_NEW_AGENT, unloaded=frozenset({NEW_AGENT_ALIAS}))
    rig.after_new = lambda: rig.adopt(_WITH_NEW_AGENT)
    message = await rig.start(NEW_AGENT)
    assert "has not loaded its new skill view" in message
    assert rig.set_modes() == [NEW_AGENT_ALIAS]
    assert rig.terminates() == ["s1"]


@pytest.mark.asyncio
async def test_a_view_refusal_adopted_after_this_answer_was_framed_is_refused(agents_dir):
    rig = _Rig(fresh=_WITH_NEW_AGENT)

    def adopt_a_refusal() -> None:
        rig.adopt({LAUNCH: LAUNCH_ALIAS})
        rig.rt._native_skill_projection.errors[NEW_AGENT] = "skill_search is explicitly excluded"

    rig.after_new = adopt_a_refusal
    message = await rig.start(NEW_AGENT)
    assert "skill view refused it" in message
    assert rig.set_modes() == []
    assert rig.preparations == 0
    assert rig.terminates() == ["s1"]


@pytest.mark.asyncio
async def test_a_runtime_with_no_skill_views_is_refused_without_preparing(agents_dir):
    rig = _Rig(fresh=_WITH_NEW_AGENT)
    rig.rt._native_skill_projection = None
    rig.lists_new_agent = False
    message = await rig.start(NEW_AGENT)
    assert message.startswith(f"Agent mode {NEW_AGENT!r} is not available on this session")
    assert rig.set_modes() == []
    assert rig.preparations == 0
    assert rig.terminates() == ["s1"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("spec", "cause"),
    [
        (
            {"name": NEW_AGENT, "includeMcpJson": True, "useLegacyMcpJson": True},
            "kiro-cli rejected it: it sets both 'includeMcpJson' and 'useLegacyMcpJson'",
        ),
        ({"name": NEW_AGENT, "permissions": {}}, "(v3 format)"),
    ],
    ids=["aliased-keys", "v3-format"],
)
@pytest.mark.parametrize("readopted", [False, True], ids=["quiet", "readopted"])
async def test_a_spec_kiro_cli_refused_under_an_adopted_view_is_refused_at_once(
    agents_dir, monkeypatch, spec, cause, readopted
):
    # The views were adopted before this start asked the host, and they hold the
    # agent: the host was asked with that view and lists no such mode, so
    # kiro-cli refused the spec. The start is refused with that cause at once,
    # with no activation and no retry, also when another start re-adopts the
    # same views (as every start's own preparation does) while this one waits.
    from kiro_crew.acp import skill_projection

    (agents_dir / f"{NEW_AGENT}.json").write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.setattr(skill_projection, "announce_alias", lambda _alias: None)
    rig = _Rig(fresh=_WITH_NEW_AGENT, unloaded=frozenset({NEW_AGENT_ALIAS}))
    rig.adopt(_WITH_NEW_AGENT)
    rig.lists_new_agent = False
    if readopted:
        rig.after_new = lambda: rig.adopt(_WITH_NEW_AGENT)
    message = await rig.start(NEW_AGENT)
    assert message.startswith(f"Agent mode {NEW_AGENT!r} is not available on this session")
    assert cause in message
    assert rig.set_modes() == []
    assert rig.preparations == 0
    assert rig.terminates() == ["s1"]


@pytest.mark.asyncio
async def test_a_view_replaced_while_the_request_was_out_counts(agents_dir):
    # The agent had a view when this start asked the host, and another start
    # adopted a different one (its spec was edited) before Guard (A) read the
    # answer: the new view is one the host was not asked with, so this start
    # goes on to the bracket and runs the agent on it.
    edited = "kirocrew-skill-view-" + "c" * 24
    rig = _Rig(fresh={LAUNCH: LAUNCH_ALIAS, NEW_AGENT: edited})
    rig.adopt(_WITH_NEW_AGENT)
    rig.lists_new_agent = False
    rig.after_new = lambda: rig.adopt({LAUNCH: LAUNCH_ALIAS, NEW_AGENT: edited})
    assert await rig.start(NEW_AGENT) == "started"
    assert rig.set_modes() == [edited]
    assert rig.terminates() == []
    assert rig.preparations == 1  # the bracket's own; the adopted view is reused
