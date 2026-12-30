"""Which chat a run belongs to, reconnects, and boot recovery of this gateway's own runs."""

from __future__ import annotations

import weakref

import pytest
from kas_workflow_helpers import FakeRuntime, name_chat_session

from kiro_crew.kas_workflows import router_base, wire
from kiro_crew.kas_workflows.chat_sessions import ChatSessions, read_chat_sessions
from kiro_crew.kas_workflows.router import KasWorkflowRouter


@pytest.fixture(autouse=True)
def _tmp_path_is_a_recent_project(_floor_monkeypatch, tmp_path):
    """Boot recovery confines every folder it lists; tmp_path sits outside the home root."""
    _floor_monkeypatch.setattr(
        "kiro_crew.kas_workflows.project_root.recent_project_dirs", lambda: [str(tmp_path)]
    )


def _router(
    reader: FakeRuntime | None = None, chats: dict | None = None, **kwargs
) -> KasWorkflowRouter:
    query = reader or FakeRuntime()

    async def factory():
        return query

    return KasWorkflowRouter(
        factory,
        screen=lambda _c: None,
        chat_sessions=lambda: ChatSessions(chats or {}),
        clock=lambda: 1000.0,
        **kwargs,
    )


def _summary(wid: str, status: str, parent: str, created: str = "2026-11-01T00:00:00Z") -> dict:
    return {
        "workflowId": wid,
        "status": status,
        "name": wid,
        "parentSessionId": parent,
        "createdAt": created,
    }


def _held(router: KasWorkflowRouter, wid: str, status: str, parent: str) -> None:
    router.mirror.apply_summaries(wire.parse_run_list({"runs": [_summary(wid, status, parent)]}))


# ── Which chat a run belongs to ──


@pytest.mark.asyncio
async def test_a_run_belongs_to_the_chat_its_parent_session_is_or_was_of():
    router = _router(chats={"chat-2": (("s2-now", "s2-before-rewind"), "/p")})
    name_chat_session(router, "chat-1", "s1")
    await router._ensure_chat_sessions()
    for wid, parent in (("w1", "s1"), ("w2", "s2-before-rewind"), ("w3", "s-ide")):
        _held(router, wid, "running", parent)
    assert [router.slot_of(w) for w in ("w1", "w2", "w3", "unknown")] == [
        "chat-1",
        "chat-2",
        None,
        None,
    ]


@pytest.mark.asyncio
async def test_a_runs_chat_after_a_restart_is_read_from_the_saved_session_map():
    router = _router(chats={"chat-1": (("s1",), "/p")})
    _held(router, "w1", "paused", "s1")
    assert await router.chat_of_run("w1") == "chat-1"
    assert await router.chat_of_run("unknown") is None


@pytest.mark.asyncio
async def test_a_turn_names_the_chat_before_the_session_map_does():
    router = _router(chats={"chat-old": (("s1",), "")})
    await router._ensure_chat_sessions()
    name_chat_session(router, "chat-new", "s1")
    _held(router, "w1", "running", "s1")
    assert router.slot_of("w1") == "chat-new"


@pytest.mark.asyncio
async def test_the_session_map_is_copied_once_and_read_again_after_a_failure():
    reads: list[int] = []

    def chats() -> ChatSessions:
        reads.append(1)
        if len(reads) == 1:
            raise OSError("map busy")
        return ChatSessions({"chat-1": (("s1",), "")})

    router = KasWorkflowRouter(FakeRuntime, chat_sessions=chats)
    await router._ensure_chat_sessions()
    assert router._chat_of_session("s1") is None
    revision = router.revision
    await router._ensure_chat_sessions()
    await router._ensure_chat_sessions()
    assert len(reads) == 2
    assert router._chat_of_session("s1") == "chat-1"
    assert router.revision == revision + 1, "rows re-render with their chats"


def test_a_session_two_chats_list_belongs_to_the_chat_it_is_the_newest_of():
    chats = ChatSessions({"chat-a": (("s-a", "s-shared"), "/a"), "chat-b": (("s-shared",), "/a")})
    assert chats.chat_of("s-shared") == "chat-b"
    assert chats.chat_of("s-a") == "chat-a"
    assert chats.folders() == ["/a"]
    assert chats.sessions_of("chat-a") == ("s-a", "s-shared")
    assert chats.sessions_of("chat-unknown") == ()


def test_the_copy_keeps_dashboard_chats_with_their_earlier_sessions_and_folder(
    tmp_path, monkeypatch
):
    from kiro_crew.session_map import SessionMap

    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    session_map = SessionMap()
    session_map.set("dashboard:chat-1", "s-before", provider="kas", cwd="/proj")
    session_map.set("dashboard:chat-1", "s-after", provider="kas", cwd="/proj")
    session_map.set("telegram:kirocrew:direct:42", "s-channel")
    session_map.flush()
    chats = read_chat_sessions()
    assert chats.sessions_of("chat-1") == ("s-after", "s-before")
    assert chats.chat_of("s-before") == "chat-1"
    assert chats.chat_of("s-channel") is None, "only dashboard chats run workflows"
    assert chats.folders() == ["/proj"]


# ── Reconnects ──


def test_automatic_reconnects_stop_after_their_tries():
    now = [1000.0]
    router = _router()
    router._clock = lambda: now[0]
    name_chat_session(router, "chat-1", "s1")
    _held(router, "w1", "paused", "s1")
    assert router.due_reconnects() == ["chat-1"]
    assert router.due_reconnects() == [], "not again within the interval"
    for _ in range(router_base.RECONNECT_MAX_TRIES):
        now[0] += router_base.RECONNECT_INTERVAL_SECS
        router.due_reconnects()
    now[0] += router_base.RECONNECT_INTERVAL_SECS
    assert router.due_reconnects() == [], "tries spent"
    router.reset_reconnect_tries("chat-1")
    assert router.due_reconnects() == ["chat-1"]


def test_a_limited_reconnect_names_and_marks_only_its_chats():
    router = _router()
    name_chat_session(router, "chat-1", "s1")
    name_chat_session(router, "chat-2", "s2")
    _held(router, "w1", "paused", "s1")
    _held(router, "w2", "paused", "s2")
    assert router.due_reconnects(only={"chat-1"}) == ["chat-1"]
    assert "chat-2" not in router._reconnect_tries
    assert router.due_reconnects() == ["chat-2"], "chat-2 kept its try"


def test_finished_runs_and_runs_of_no_chat_are_never_reconnected():
    router = _router()
    name_chat_session(router, "chat-1", "s1")
    _held(router, "done", "completed", "s1")
    _held(router, "ide", "paused", "s-ide")
    assert router.due_reconnects() == []
    assert router._undriven_live() == []


def test_a_dead_process_names_the_chats_of_its_unfinished_runs():
    router = _router()
    process, other = FakeRuntime(), FakeRuntime()
    for n, status in ((1, "running"), (2, "completed"), (3, "running")):
        name_chat_session(router, f"chat-{n}", f"s{n}")
        _held(router, f"w{n}", status, f"s{n}")
    router._route_run("w1", weakref.ref(process))
    router._route_run("w2", weakref.ref(process))
    router._route_run("w3", weakref.ref(other))
    process.alive = False
    assert router.slots_driven_by(process) == frozenset({"chat-1"})


@pytest.mark.asyncio
async def test_a_step_session_loads_in_its_runs_project():
    runtime = FakeRuntime()
    runtime._work_dir = "/process"
    runtime.answers[wire.METHOD_INSPECT] = {"workflowId": "w1", "state": {"workspacePath": "/w"}}
    router = _router()
    assert await router._run_project("w1", runtime) == "/w"
    runtime.answers[wire.METHOD_INSPECT] = RuntimeError("no such run")
    assert await router._run_project("w1", runtime) == "/process"


# ── Boot recovery ──


@pytest.mark.asyncio
async def test_boot_recovery_reconnects_each_ownerless_chat_once(tmp_path):
    project, other = tmp_path / "project", tmp_path / "other"
    project.mkdir()
    other.mkdir()
    runs = {
        str(project): [
            _summary("a1", "paused", "s-a"),
            _summary("a2", "paused", "s-a-before-rewind"),
            _summary("live", "running", "s-b"),
            _summary("done", "completed", "s-b"),
            _summary("ide", "paused", "s-ide"),
            _summary("gone", "paused", "s-gone"),
            _summary("driven", "paused", "s-b"),
        ],
        str(other): [_summary("a1", "paused", "s-a"), _summary("fails", "paused", "s-f")],
        str(tmp_path): [],
    }
    reader = FakeRuntime()
    reader.answers[wire.METHOD_LIST] = lambda params: {"runs": runs[params["workspacePaths"][0]]}
    router = _router(
        reader,
        chats={
            "chat-a": (("s-a", "s-a-before-rewind"), str(project)),
            "chat-b": (("s-b",), str(other)),
            "chat-gone": (("s-gone",), ""),
            "chat-f": (("s-f",), ""),
        },
    )
    driver = FakeRuntime()  # a process of this gateway that drives one of the runs
    router._route_run("driven", weakref.ref(driver))
    reconnected: list[str] = []

    async def reconnect(slot_key: str) -> bool:
        reconnected.append(slot_key)
        if slot_key == "chat-f":
            raise RuntimeError("chat busy")
        return True

    outcomes = dict(
        (wid, outcome)
        for wid, _slot, outcome in await router.recover_on_boot(
            lambda slot_key: slot_key != "chat-gone", reconnect, folders=[str(project)]
        )
    )
    assert sorted(reconnected) == ["chat-a", "chat-f"]
    assert outcomes == {
        "a1": "reattached",
        "a2": "reattached",
        "live": "skipped: a live owner still holds it",
        "gone": "skipped: its chat no longer exists",
        "fails": "skipped: its chat could not take the turn",
    }
    # One list per folder (the open chat's, the recent project, the mapped ones),
    # and nothing loaded: a run's owner is read off its list row.
    assert {m for m, _p in reader.calls} == {wire.METHOD_LIST}
    assert sorted(p["workspacePaths"][0] for _m, p in reader.calls) == sorted(
        [str(project), str(tmp_path), str(other)]
    )
    # The boot reconnect counts as each chat's first automatic try.
    assert router._reconnect_tries["chat-a"] == (1, 1000.0)
    # The chats' reconnects find the runs in the mirror.
    assert sorted(router._undriven_live("chat-a")) == ["a1", "a2"]


@pytest.mark.asyncio
async def test_a_channel_born_chats_run_is_reattached_through_its_tab(tmp_path, monkeypatch):
    """Its runs are parented by the channel's session, which the session map lists
    under the channel key, not under any dashboard chat."""
    from kiro_crew.session_map import SessionMap

    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    session_map = SessionMap()
    session_map.set("slack:1785370133.085469", "s-thread", provider="kas", cwd=str(tmp_path))
    session_map.flush()
    reader = FakeRuntime()
    reader.answers[wire.METHOD_LIST] = {"runs": [_summary("w1", "paused", "s-thread")]}
    router = _router(reader)
    reconnected: list[str] = []

    async def reconnect(slot_key: str) -> bool:
        reconnected.append(slot_key)
        return True

    outcomes = await router.recover_on_boot(
        lambda _s: True,
        reconnect,
        channel_tabs={"slack:1785370133.085469": "slack_1785370133.085469"},
    )
    assert outcomes == [("w1", "slack_1785370133.085469", "reattached")]
    assert reconnected == ["slack_1785370133.085469"]


@pytest.mark.asyncio
async def test_binding_a_channel_tab_advances_the_revision(tmp_path, monkeypatch):
    """With no unfinished run the mirror does not change; the new binding still does."""
    from kiro_crew.session_map import SessionMap

    monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
    session_map = SessionMap()
    session_map.set("slack:1785370133.085469", "s-thread", provider="kas", cwd=str(tmp_path))
    session_map.flush()
    reader = FakeRuntime()
    reader.answers[wire.METHOD_LIST] = {"runs": []}
    router = _router(reader)
    # The session map's first read advances the revision on its own; count after it.
    await router._ensure_chat_sessions()
    before = router.revision

    async def reconnect(_slot_key: str) -> bool:
        return True

    await router.recover_on_boot(
        lambda _s: True,
        reconnect,
        channel_tabs={"slack:1785370133.085469": "slack_1785370133.085469"},
    )
    assert router.revision == before + 1


def test_a_tab_listed_twice_keeps_both_sessions():
    """The dashboard ids and folder keep their place; the channel ones come after."""
    chats = ChatSessions({"tab": (("s-dash",), "/a"), "other": (("s-o",), "/c")}).with_chats(
        {"tab": (("s-thread",), "/b")}
    )
    assert chats.sessions_of("tab") == ("s-dash", "s-thread")
    assert chats.chat_of("s-dash") == "tab" and chats.chat_of("s-thread") == "tab"
    assert chats.folders() == ["/a", "/c", "/b"]


def test_a_merged_tab_s_dashboard_sessions_fill_the_capped_list_first():
    """Channel ids never push a dashboard id out of the capped run list."""
    dash = tuple(f"s-dash-{i}" for i in range(router_base.MAX_CHAT_SESSIONS_LISTED))
    thread = tuple(f"s-thread-{i}" for i in range(router_base.MAX_CHAT_SESSIONS_LISTED))
    chats = ChatSessions({"tab": (dash, "/a")}).with_chats({"tab": (thread, "/a")})
    assert chats.sessions_of("tab")[: router_base.MAX_CHAT_SESSIONS_LISTED] == dash


def test_a_merged_tab_keeps_its_own_newest_session():
    """Another chat listing the tab's newest dashboard id as an older one does not take it."""
    chats = ChatSessions(
        {"fork": (("s-fork", "s-dash"), "/a"), "tab": (("s-dash",), "/a")}
    ).with_chats({"tab": (("s-thread",), "/a")})
    assert chats.chat_of("s-dash") == "tab"
    assert chats.chat_of("s-thread") == "tab"


def test_a_later_chat_that_lists_a_channel_id_keeps_it_as_on_main():
    """A dashboard chat after the tab in the map that lists the channel session's id
    (a fork of the thread's session) keeps it; the merge never takes a mapped id, and
    the tab does not list it, so only the chat recovery reattaches it shows the run."""
    chats = ChatSessions(
        {"tab": (("s-dash",), "/a"), "fork": (("s-fork", "s-thread"), "/a")}
    ).with_chats({"tab": (("s-thread",), "/a")})
    assert chats.chat_of("s-thread") == "fork"
    assert chats.sessions_of("tab") == ("s-dash",)
    assert chats.sessions_of("fork") == ("s-fork", "s-thread")


@pytest.mark.asyncio
async def test_a_folder_kiro_agent_cannot_list_leaves_the_others(tmp_path):
    good, bad = tmp_path / "good", tmp_path / "bad"
    good.mkdir()
    bad.mkdir()
    reader = FakeRuntime()

    def answer(params):
        if params["workspacePaths"] == [str(bad)]:
            raise RuntimeError("scan failed")
        if params["workspacePaths"] == [str(good)]:
            return {"runs": [_summary("w1", "paused", "s1")]}
        return {"runs": []}

    reader.answers[wire.METHOD_LIST] = answer
    router = _router(reader, chats={"chat-1": (("s1",), "")})

    async def reconnect(_slot_key: str) -> bool:
        return True

    outcomes = await router.recover_on_boot(
        lambda _s: True, reconnect, folders=[str(bad), str(good)]
    )
    assert outcomes == [("w1", "chat-1", "reattached")]


@pytest.mark.asyncio
async def test_boot_recovery_lists_only_confined_folders_up_to_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.kas_workflows.router_recovery.BOOT_RECOVERY_MAX_ROOTS", 2)
    folders = []
    for name in ("one", "two", "three"):
        (tmp_path / name).mkdir()
        folders.append(str(tmp_path / name))
    reader = FakeRuntime()
    reader.answers[wire.METHOD_LIST] = {"runs": []}
    router = _router(reader)

    async def reconnect(_slot_key: str) -> bool:
        return True

    await router.recover_on_boot(
        lambda _s: True, reconnect, folders=["relative/dir", "/nonexistent-root", *folders]
    )
    assert sorted(p["workspacePaths"][0] for _m, p in reader.calls) == folders[:2]


@pytest.mark.asyncio
async def test_boot_recovery_reconnects_at_most_the_cap_newest_first(tmp_path):
    reader = FakeRuntime()
    reader.answers[wire.METHOD_LIST] = {
        "runs": [
            _summary(f"w{n}", "paused", f"s{n}", created=f"2026-11-0{n + 1}T00:00:00Z")
            for n in range(3)
        ]
    }
    router = _router(reader, chats={f"chat-{n}": ((f"s{n}",), "") for n in range(3)})
    reconnected: list[str] = []

    async def reconnect(slot_key: str) -> bool:
        reconnected.append(slot_key)
        return True

    outcomes = await router.recover_on_boot(lambda _s: True, reconnect, max_chats=2)
    assert sorted(reconnected) == ["chat-1", "chat-2"]
    assert ("w0", "chat-0", "skipped: over the 2-chat boot cap") in outcomes


# ── A chat's runs after a gateway restart ──


@pytest.mark.asyncio
async def test_a_chats_runs_come_back_from_kiro_agents_lists():
    wid, older = "wf_4d59ddebfbc27732", "wf_2222222222222222"
    reader = FakeRuntime()
    by_session = {
        "s6": [
            _summary(wid, "completed", "s6", created="2026-11-02T00:00:00Z"),
            _summary("wf_1111111111111111", "running", "s-other-chat"),
        ],
        "s6-before-rewind": [_summary(older, "completed", "s6-before-rewind")],
    }

    def listing(params):
        if params["sessionId"] not in by_session:
            raise RuntimeError("session unknown")
        return {"runs": by_session[params["sessionId"]]}

    reader.answers[wire.METHOD_LIST] = listing
    reader.answers[wire.METHOD_INSPECT] = lambda p: {
        "workflowId": p["workflowId"],
        "state": {"status": "completed", "workflowName": "investigate"},
        "nodePlan": [{"id": "investigate", "type": "step", "label": "Investigate"}],
    }
    router = _router(reader, chats={"chat-6": (("s6", "s6-before-rewind", "s6-gone"), "")})
    rows = await router.chat_runs("chat-6")
    assert [r["workflowId"] for r in rows] == [wid, older]
    assert {r["slotKey"] for r in rows} == {"chat-6"}
    listed = [p["sessionId"] for m, p in reader.calls if m == wire.METHOD_LIST]
    assert sorted(listed) == ["s6", "s6-before-rewind", "s6-gone"]
    assert {m for m, _p in reader.calls} == {wire.METHOD_LIST, wire.METHOD_INSPECT}, "never load"
    # Each run's steps are read once: a second open of the panel inspects nothing.
    reader.calls.clear()
    await router.chat_runs("chat-6")
    assert {m for m, _p in reader.calls} == {wire.METHOD_LIST}
    reader.calls.clear()
    assert await router.chat_runs("chat-unknown") == []
    assert reader.calls == [], "a chat with no session asks nothing"
