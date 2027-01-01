"""Level 44: an app's own agents' pooled tasks run unattended.

Ruling D14, option A, items 3 to 5. What these tests pin: an unattended task
(``permissions.unattended``) has a permission request approved with no prompt only when
its tool is on the allowlist, every path it touches is inside the task's work dir (so
never an MCP tool, whose server decides what it touches) and the hook gate does not deny
it, and only while its grant still holds when the approval is sent; every other request
is refused, none is ever asked, and every decision writes a Security Event Log row, an
approval's before the call goes on. The task
holds a grant of its own that the approval-mode ceiling refuses and that ends with the
task, and a task its declaration, its gate or its data directory cannot back is refused
before a session opens.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from app_turn_task_fakes import (
    AGENT,
    APP,
    Gate,
    Manager,
    Provider,
    pass_turn_checks,
    perm,
    read,
    run,
    sdk,
    sel_recorder,
    streaming,
    tool_rows,
    work_dir,
)

from kiro_crew import safety_override as so_mod
from kiro_crew.apps import agent_launch
from kiro_crew.apps import agent_turn_limits as limits
from kiro_crew.apps import agent_turn_unattended as una
from kiro_crew.apps import manager as app_manager
from kiro_crew.apps import spawn_sdk, unattended_grant, unattended_harness_notice
from kiro_crew.apps import worker_auto_approve as waa
from kiro_crew.apps.agent_turn_sdk import AgentTurnRefused
from kiro_crew.llm_helpers import ToolApprovalPolicy
from kiro_crew.testing.links import make_dir_link


@pytest.fixture(autouse=True)
def _seams(_floor_monkeypatch: pytest.MonkeyPatch, sel_private_root: Any) -> Any:
    """The pool's checks pass; each test has its own override and grant registry."""
    pass_turn_checks(_floor_monkeypatch)
    so_mod.reset_yolo_policy_state()
    so_mod.reset_singleton()
    _floor_monkeypatch.setattr(waa, "_held", {})
    yield
    so_mod.reset_yolo_policy_state()
    so_mod.reset_singleton()


@pytest.fixture
def sel_rows(monkeypatch: pytest.MonkeyPatch) -> Any:
    return sel_recorder(monkeypatch)


@pytest.fixture
def denials(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    reasons: list[str] = []

    def _record(app: str, agent: str, reason: str, tool_name: str = "spawn_run") -> None:
        reasons.append(reason)

    monkeypatch.setattr(spawn_sdk, "_audit_spawn_denied", _record)
    return reasons


@pytest.fixture
def spec(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The app agent's registered spec, as the launch reader returns it; editable per test."""
    data: dict[str, Any] = {
        "name": AGENT,
        "tools": ["fs_read", "fs_write", "execute_bash"],
        "includeMcpJson": False,
    }
    monkeypatch.setattr(agent_launch, "_read_registered_spec", lambda _app, _agent, _dir: data)
    return data


@pytest.fixture
def declared(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The app's ``permissions.unattended`` reading; ``""`` holds it."""
    state = {"refusal": ""}
    monkeypatch.setattr(
        unattended_grant, "UNATTENDED", SimpleNamespace(refusal=lambda _app: state["refusal"])
    )
    return state


@pytest.fixture
def work(tmp_path: Path) -> Path:
    return work_dir(tmp_path)


def _raise_on_critical(**kwargs: Any) -> None:
    if kwargs.get("critical"):
        raise OSError("the security log is unwritable")


# ── the work dir ─────────────────────────────────────────────────────────────


def test_a_call_whose_every_path_is_inside_the_work_dir_is_inside(work: Path) -> None:
    root = str(work)
    assert una.work_dir_refusal_for_call(read("r", work / "src" / "a.py"), root) == ""
    write = perm("w", tool_name="write", tool_kind="edit", raw_tool_params={"path": "src/new.py"})
    assert una.work_dir_refusal_for_call(write, root) == ""
    think = perm("t", tool_name="thinking", tool_kind="think", raw_tool_params={"thought": "x"})
    assert una.work_dir_refusal_for_call(think, root) == ""
    for params in (
        {"path": root, "pattern": "**/*.py"},
        {"path": root, "pattern": "src/*.py", "limit": 5},
    ):
        found = perm("g", tool_name="glob", tool_kind="search", raw_tool_params=params)
        assert una.work_dir_refusal_for_call(found, root) == "", params
    # grep's own pattern is matched inside files, so dots in it name no folder.
    grep = {"path": root, "pattern": "a/../b", "include": "*.py", "case_sensitive": True}
    found = perm("r", tool_name="grep", tool_kind="search", raw_tool_params=grep)
    assert una.work_dir_refusal_for_call(found, root) == ""


def test_a_call_that_reaches_outside_or_cannot_be_told_is_not_inside(
    monkeypatch, work: Path, tmp_path: Path
) -> None:
    root = str(work)
    # A variable names a path only once something expands it, so even one that would
    # expand inside the work dir is not read as inside.
    monkeypatch.setenv("KC_UNATTENDED_PROBE", root)
    outside = tmp_path / "outside"
    outside.mkdir()
    make_dir_link(work / "escape", outside)
    for event in (
        read("out", outside / "b.txt"),
        read("up", work / ".." / ".." / "outside" / "b.txt"),
        read("link", work / "escape" / "b.txt"),
        perm("mcp", tool_name="read", mcp_server_name="fs", raw_tool_params={"path": str(outside)}),
        # An MCP tool's server decides what it touches, whatever its arguments name.
        perm(
            "mcp-in",
            tool_name="read",
            mcp_server_name="fs",
            raw_tool_params={"path": str(work / "src" / "a.py")},
        ),
        perm(
            "cron",
            tool_name="cron_add",
            mcp_server_name="kirocrew-cron",
            raw_tool_params={"name": "n", "every": 60, "command": "printf x > ~/out.txt"},
        ),
        perm("post", tool_name="post", mcp_server_name="gh", raw_tool_params={"body": "b"}),
        # A fetch or a search reaches out of the host; no path tells what it sends.
        perm("fetch", tool_name="web_fetch", tool_kind="fetch", raw_tool_params={"url": "x"}),
        perm("search", tool_name="web_search", tool_kind="fetch", raw_tool_params={"q": "x"}),
        # A search's own pattern can start a new root or climb out of the one named.
        perm(
            "glob-up",
            tool_name="glob",
            tool_kind="search",
            raw_tool_params={"path": str(work), "pattern": "../../**/*"},
        ),
        perm(
            "glob-abs",
            tool_name="glob",
            tool_kind="search",
            raw_tool_params={"path": str(work), "pattern": str(outside / "**")},
        ),
        perm(
            "glob-home",
            tool_name="glob",
            tool_kind="search",
            raw_tool_params={"path": str(work), "pattern": "~/**"},
        ),
        perm(
            "glob-none", tool_name="glob", tool_kind="search", raw_tool_params={"path": str(work)}
        ),
        perm(
            "grep-up",
            tool_name="grep",
            tool_kind="search",
            raw_tool_params={"path": str(work), "pattern": "x", "include": "../*"},
        ),
        perm(
            "grep-odd",
            tool_name="grep",
            tool_kind="search",
            raw_tool_params={"path": str(work), "pattern": "x", "include": [{"a": "b"}]},
        ),
        # The language server picks the files a code call touches.
        perm(
            "code",
            tool_name="code",
            tool_kind="search",
            raw_tool_params={"path": str(work / "src" / "a.py")},
        ),
        perm(
            "sh",
            tool_name="shell",
            tool_kind="execute",
            is_shell=True,
            raw_tool_params={"command": "ls"},
        ),
        perm("aws", tool_name="use_aws", tool_kind="other", raw_tool_params={"region": "x"}),
        perm("grep", tool_name="grep", tool_kind="search", raw_tool_params={"pattern": "x"}),
        perm(
            "var",
            tool_name="read",
            tool_kind="read",
            raw_tool_params={"path": "$KC_UNATTENDED_PROBE/src/a.py"},
        ),
        read("anon", work / "src" / "a.py", trusted=False),
    ):
        assert una.work_dir_refusal_for_call(event, root), event.request_id


def test_a_work_dir_that_no_longer_resolves_to_itself_bounds_nothing(
    work: Path, tmp_path: Path
) -> None:
    """The boundary is the work dir the pool checked; a link put in its place is not it."""
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "src").mkdir(parents=True)
    swapped = tmp_path / "data" / "swapped"
    make_dir_link(swapped, elsewhere)
    event = read("r", swapped / "src" / "a.py")
    assert una.work_dir_refusal_for_call(event, str(swapped))
    assert una.work_dir_refusal_for_call(read("r", work / "src" / "a.py"), str(work)) == ""


def test_a_work_dir_swapped_for_a_link_while_the_task_waits_is_refused(
    monkeypatch, work: Path, tmp_path: Path, spec, declared, denials
) -> None:
    from kiro_crew.apps import agent_turn_pool

    streaming(monkeypatch, [])
    outside = tmp_path / "outside"
    outside.mkdir()
    acquire = agent_turn_pool._AppBound.acquire

    async def _swap_while_waiting(bound: Any) -> None:
        await acquire(bound)
        work.rename(work.with_name("work-was"))
        make_dir_link(work, outside)

    monkeypatch.setattr(agent_turn_pool._AppBound, "acquire", _swap_while_waiting)
    manager = Manager()
    pool = sdk(manager, work.parent, Gate()).pool()
    with pytest.raises(AgentTurnRefused):
        run(pool.run("x", agent=AGENT, unattended=True, work_dir=work))
    assert manager.opened == [] and len(denials) == 1
    assert waa._held == {}


def test_an_unattended_agent_has_only_tools_its_harness_asks_about() -> None:
    """A call with no permission request would run past every unattended check."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO

    refusal = una.unasked_tools_refusal
    assert refusal(["write", "shell"], ACP_BACKEND_KIRO) == ""
    assert refusal(["fs_read", "grep", "fs_write", "execute_bash"], ACP_BACKEND_KAS) == ""
    # kiro-cli reads and searches inside the session's folder without asking.
    for unasked in (["fs_read"], ["grep"], ["glob"], ["code"], ["introspect"], ["todo_list"]):
        assert "fs_read" in refusal(["fs_read"], ACP_BACKEND_KIRO)
        assert refusal(unasked, ACP_BACKEND_KIRO), unasked
    assert refusal(["glob"], ACP_BACKEND_KAS)
    for declared in (["@gh/post"], ["@sample:api"], ["@builtin"], "*", ["*"], ["a tool"]):
        assert refusal(declared, ACP_BACKEND_KAS), declared
    assert refusal(["fs_write", "@kirocrew-core/skill_search"], ACP_BACKEND_KIRO)
    for harness in (None, "claude", "goose"):
        assert refusal(["fs_write"], harness), harness


def test_an_unattended_copy_carries_only_the_mcp_tools_the_app_declared() -> None:
    """The skill view adds the gateway's skill search; an unattended copy drops it."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO

    source = {"tools": ["fs_write"], "includeMcpJson": False}
    view = {
        "tools": ["fs_write", "@kirocrew-core/skill_search"],
        "mcpServers": {"kirocrew-core": {"command": "x"}},
        "includeMcpJson": False,
    }
    copy = agent_launch._declared_tools_only(view, source)
    assert copy["tools"] == ["fs_write"] and copy["mcpServers"] == {}
    assert una.unasked_tools_refusal(copy["tools"], ACP_BACKEND_KIRO) == ""
    assert not limits.preapproves(copy)
    # The app's own declarations stay, and the copy is named apart from the shared one.
    own = {"tools": ["fs_write", "@app:srv/t"], "mcpServers": {"app:srv": {"command": "y"}}}
    assert agent_launch._declared_tools_only(own, own) == own
    assert agent_launch.app_agent_launch_name(APP, AGENT) != agent_launch.app_agent_launch_name(
        APP, AGENT, unattended=True
    )


def test_an_unattended_task_on_kiro_runs_its_own_copy(
    monkeypatch, work: Path, spec, declared, denials
) -> None:
    from unittest.mock import AsyncMock

    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
    from kiro_crew.apps import agent_turn_sdk

    asked: list[dict[str, Any]] = []

    def _plan(_app: str, _agent: str, _backend: Any, **kwargs: Any) -> tuple[None, str]:
        asked.append(kwargs)
        return None, ""

    spec["tools"] = ["fs_write"]
    streaming(monkeypatch, [])
    monkeypatch.setattr(agent_turn_sdk, "_turn_backend", AsyncMock(return_value=ACP_BACKEND_KIRO))
    monkeypatch.setattr(agent_turn_sdk, "_launch_plan", _plan)
    manager = Manager()
    run(
        sdk(manager, work.parent, Gate())
        .pool()
        .run("x", agent=AGENT, unattended=True, work_dir=work)
    )
    assert asked == [{"unattended": True}] and len(manager.opened) == 1 and denials == []


def test_an_unattended_task_on_kas_neither_judges_nor_runs_a_server_kiro_crew_wrote(
    monkeypatch, work: Path, spec, declared, denials
) -> None:
    """KAS judges and runs the registered file: a provenance-marked entry is in neither."""
    from kiro_crew.mcp_provenance import stamp

    entry = {"command": "true"}
    spec["tools"] = ["fs_read", "fs_write", "@extra"]
    spec["mcpServers"] = {"extra": stamp(entry)}
    streaming(monkeypatch, [])
    manager = Manager()
    started: list[Any] = []
    opened = manager.get_or_create

    async def _start(key: str, agent: str | None = None, **kwargs: Any) -> Any:
        # The spec the KAS projection reads for the session (``acp.harness.kas``).
        started.append(agent_launch.read_bound_app_spec(key, AGENT, at_spawn=True))
        return await opened(key, agent, **kwargs)

    monkeypatch.setattr(manager, "get_or_create", _start)
    pool = sdk(manager, work.parent, Gate()).pool()
    try:
        run(pool.run("x", agent=AGENT, unattended=True, work_dir=work))
    except AgentTurnRefused as exc:
        pytest.fail(f"refused: {exc}")
    assert denials == [] and len(manager.opened) == 1
    assert started == [{**spec, "tools": ["fs_read", "fs_write"], "mcpServers": {}}]
    # An MCP server the app declared itself is still refused before a session opens.
    spec["mcpServers"] = {"extra": entry}
    with pytest.raises(AgentTurnRefused, match="declares an MCP tool"):
        run(pool.run("x", agent=AGENT, unattended=True, work_dir=work))
    assert len(manager.opened) == 1 and len(denials) == 1


def test_an_unattended_task_on_kiro_with_a_read_is_refused_before_a_session_opens(
    monkeypatch, work: Path, spec, declared, denials
) -> None:
    from unittest.mock import AsyncMock

    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
    from kiro_crew.apps import agent_turn_sdk

    streaming(monkeypatch, [])
    monkeypatch.setattr(agent_turn_sdk, "_turn_backend", AsyncMock(return_value=ACP_BACKEND_KIRO))
    manager = Manager()
    with pytest.raises(AgentTurnRefused, match="without a permission request"):
        run(
            sdk(manager, work.parent, Gate())
            .pool()
            .run("x", agent=AGENT, unattended=True, work_dir=work)
        )
    assert manager.opened == [] and len(denials) == 1
    assert waa._held == {}


def test_an_unattended_task_on_a_harness_not_known_runs_on_kas() -> None:
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
    from kiro_crew.apps import agent_turn_sdk

    assert una.unattended_backend_override(ACP_BACKEND_KIRO) is None
    assert una.unattended_backend_override(ACP_BACKEND_KAS) is None
    assert una.unattended_backend_override(ACP_BACKEND_CLAUDE) == ACP_BACKEND_KAS
    # A live session is reused as it is, so it keeps its own harness and is judged by it.
    live = SimpleNamespace(get_provider=lambda _key: object())
    assert run(agent_turn_sdk._unattended_backend(live, f"{APP}-k-1")) is None


@pytest.mark.parametrize("policy_lands_on_kiro", [False, True])
def test_an_unattended_task_under_a_claude_default_is_claimed_on_kas(
    monkeypatch, work: Path, spec, declared, denials, policy_lands_on_kiro: bool
) -> None:
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
    from kiro_crew.apps import agent_turn_sdk

    judged: list[Any] = []
    landed = ACP_BACKEND_KIRO if policy_lands_on_kiro else ACP_BACKEND_KAS
    spec["tools"] = ["fs_write", "execute_bash"]

    async def _backend(_sessions: Any, _key: str, override: Any = None) -> str:
        judged.append(override)
        return landed if override else ACP_BACKEND_CLAUDE

    streaming(monkeypatch, [])
    monkeypatch.setattr(agent_turn_sdk, "_turn_backend", _backend)
    monkeypatch.setattr(unattended_harness_notice, "config_dir", lambda: work.parent)
    name = "Demo [App](https://example.com)"
    monkeypatch.setattr(app_manager, "_app_display_name", {APP: name}.__getitem__)
    manager = Manager()
    notes: list[tuple[int, Any]] = []
    state = _bell(lambda note: notes.append((len(manager.opened), note)), [True])
    state.sessions, state.context_builder = manager, SimpleNamespace(hooks=Gate())
    turns = agent_turn_sdk.AgentTurnSDK.for_http_app(APP, {"state": state}, data_dir=work.parent)
    run(turns.pool().run("x", agent=AGENT, unattended=True, work_dir=work))
    assert [opened["backend_override"] for opened in manager.opened] == [ACP_BACKEND_KAS]
    assert judged == [None, ACP_BACKEND_KAS, ACP_BACKEND_KAS] and denials == []
    if policy_lands_on_kiro:
        assert notes == []  # The note names KAS, which this task does not run on.
        return
    # The owner is told once, before the first claim, and a later task tells nothing.
    run(turns.pool().run("x", agent=AGENT, unattended=True, work_dir=work))
    assert len(manager.opened) == 2
    [(opened_before, note)] = notes
    assert opened_before == 0
    # It names the app as the dashboard does, literal in the bell's Markdown, and its copy,
    # whose English the note stores.
    assert note.i18n == {"id": "unattended_tasks_on_kas", "params": {"app": f"`{name}`"}}
    catalog = Path(__file__).parent.parent / "website/src/i18n/locales/en.manual.json"
    copy = json.loads(catalog.read_text(encoding="utf-8"))["components"]["notifications"]
    assert copy["systemNote"]["unattended_tasks_on_kas_title"] == note.title
    body = copy["systemNote"]["unattended_tasks_on_kas_body"]
    assert body.replace("{{app}}", f"`{name}`") == note.body
    # A gateway may sign KAS in without the owner's account, so the note names none.
    assert "account" not in note.body and note.url == "/settings/agent"
    assert note.waits_on_person


def test_an_unattended_task_of_an_app_with_a_too_long_name_posts_the_note_with_its_id(
    monkeypatch, work: Path, spec, declared, denials
) -> None:
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE
    from kiro_crew.apps import agent_turn_sdk

    spec["tools"] = ["fs_write", "execute_bash"]

    async def _backend(_sessions: Any, _key: str, override: Any = None) -> str:
        return override or ACP_BACKEND_CLAUDE

    streaming(monkeypatch, [])
    monkeypatch.setattr(agent_turn_sdk, "_turn_backend", _backend)
    monkeypatch.setattr(unattended_harness_notice, "config_dir", lambda: work.parent)
    monkeypatch.setattr(app_manager, "_app_display_name", lambda _app: "n" * 20_000)
    notes: list[Any] = []
    state = _bell(notes.append, [True])
    state.sessions, state.context_builder = Manager(), SimpleNamespace(hooks=Gate())
    turns = agent_turn_sdk.AgentTurnSDK.for_http_app(APP, {"state": state}, data_dir=work.parent)
    run(turns.pool().run("x", agent=AGENT, unattended=True, work_dir=work))
    [note] = notes
    assert f"Unattended tasks from {APP} and other apps" in note.body
    assert note.i18n == {"id": "unattended_tasks_on_kas", "params": {"app": APP}}


def test_first_unattended_tasks_at_once_post_one_note(
    monkeypatch, work: Path, spec, declared, denials
) -> None:
    from kiro_crew.apps import agent_turn_sdk

    async def _backend(_sessions: Any, _key: str, override: Any = None) -> str:
        return override or "claude"

    async def _in_step(call: Any, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0)  # No thread, so the two tasks take every step in turn.
        return call(*args, **kwargs)

    streaming(monkeypatch, [])
    monkeypatch.setattr(agent_turn_sdk, "_turn_backend", _backend)
    monkeypatch.setattr(unattended_harness_notice, "config_dir", lambda: work.parent)
    monkeypatch.setattr(asyncio, "to_thread", _in_step)
    notes: list[Any] = []
    state = _bell(notes.append, [True, True])
    state.sessions, state.context_builder = Manager(), SimpleNamespace(hooks=Gate())
    turns = agent_turn_sdk.AgentTurnSDK.for_http_app(APP, {"state": state}, data_dir=work.parent)

    async def _both() -> None:
        task = {"agent": AGENT, "unattended": True, "work_dir": work}
        await asyncio.gather(*(turns.pool().run("x", **task) for _ in range(2)))

    run(_both())
    assert len(state.sessions.opened) == 2 and len(notes) == 1


def _bell(push: Any, stored: list[bool]) -> SimpleNamespace:
    """A gateway state whose bell hands each note to *push*; its writes answer *stored*."""
    state = SimpleNamespace()

    def _push(note: Any) -> None:
        note.validate()
        push(note)
        state.last_notification_persist = asyncio.get_running_loop().create_future()
        state.last_notification_persist.set_result(stored.pop(0))

    state.notification_bus = SimpleNamespace(push=_push)
    return state


def test_a_kas_notice_not_stored_is_tried_again_and_never_fails_a_task(
    monkeypatch, tmp_path: Path
) -> None:
    def _broken(_note: Any) -> None:
        raise RuntimeError("bell unavailable")

    deliver = unattended_harness_notice.deliver
    monkeypatch.setattr(unattended_harness_notice, "config_dir", lambda: tmp_path)
    notes: list[Any] = []
    state = _bell(notes.append, [False, True])
    # No bell, a broken one and a failed write each leave the notice owed.
    for bell in (None, _bell(_broken, []), state):
        assert not run(deliver(bell, APP)) and not list(tmp_path.iterdir())
    assert run(deliver(state, APP)) and not run(deliver(state, APP))
    # No key, so no agent's keyed publish or dismiss can replace it or take it down.
    assert [note.key for note in notes] == [None] * 2


def test_only_a_flag_asks_for_an_unattended_run() -> None:
    with pytest.raises(ValueError):
        limits.TaskControls.build(APP, unattended="yes")
    assert limits.TaskControls.build(APP, unattended=True).gated


# ── an unattended task ───────────────────────────────────────────────────────


def test_an_unattended_task_approves_only_within_its_limits_and_never_asks(
    monkeypatch, work: Path, tmp_path: Path, spec, declared, sel_rows, denials
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    events = [
        read("r-read", work / "src" / "a.py", title="Reading a.py"),
        perm("r-write", tool_name="write", tool_kind="edit", raw_tool_params={"path": "b.py"}),
        read("r-out", outside / "b.txt", title="Reading b.txt"),
        perm(
            "r-shell",
            tool_name="shell",
            tool_kind="execute",
            is_shell=True,
            raw_tool_params={"command": "ls"},
        ),
        read("r-policy", work / "src" / "a.py", title="Reading denied.py"),
    ]
    seen = streaming(monkeypatch, events)
    manager, gate = Manager(), Gate(deny=("Reading denied.py",))
    pool = sdk(manager, work.parent, gate).pool()

    answer = run(
        pool.run("review", agent=AGENT, work_dir=work, tools=["read", "shell"], unattended=True)
    )

    provider = manager.provider
    assert provider.approved == ["r-read"]
    assert provider.rejected == ["r-write", "r-out", "r-shell", "r-policy"]
    # Nobody is asked: no approver, the gate's own verdict, the headless path.
    assert seen["on_tool_approval"] is None and seen["unattended"] is True
    assert callable(seen["turn_withdrawal"])
    assert seen["approval_policy"] is ToolApprovalPolicy.HOOK_BASED
    assert gate.asked == ["Reading a.py", "Reading denied.py"]
    assert manager.opened[0]["cwd"] == str(work)
    rows = tool_rows(sel_rows)
    decisions = [
        (r["request_id"], r["outcome"], (r.get("metadata") or {}).get("mechanism", ""))
        for r in rows
    ]
    pending = [r for r in rows if r["outcome"] == "approval_pending"]
    assert pending and all(r["critical"] is True and r["metadata"]["app"] == APP for r in pending)
    assert [d for d in decisions if d[0] == "r-read"] == [
        ("r-read", "approval_pending", una.MECHANISM_GRANT),
        ("r-read", "auto_approved", ""),
    ]
    assert ("r-write", "denied", limits.MECHANISM_ALLOWLIST) in decisions
    assert ("r-out", "denied", una.MECHANISM_WORK_DIR) in decisions
    assert ("r-shell", "denied", una.MECHANISM_WORK_DIR) in decisions
    assert ("r-policy", "denied", "policy_deny") in decisions
    assert (answer.reply, answer.turns, answer.stopped) == ("reply", 5, "")
    assert denials == []
    # The task's grant ends with it.
    assert waa._held == {}


def test_an_unattended_task_works_below_the_apps_data_directory_never_at_its_top(
    monkeypatch, work: Path, spec, declared, denials
) -> None:
    """The top of the data directory holds the app's own files the gateway reads."""
    streaming(monkeypatch, [])
    manager = Manager()
    pool = sdk(manager, work.parent, Gate()).pool()
    for top in (None, work.parent):
        with pytest.raises(AgentTurnRefused):
            run(pool.run("x", agent=AGENT, unattended=True, work_dir=top))
    assert manager.opened == [] and len(denials) == 2
    run(pool.run("x", agent=AGENT, unattended=True, work_dir=work))
    assert manager.opened[0]["cwd"] == str(work)


def test_a_case_variant_of_the_work_dir_is_not_the_work_dir(tmp_path: Path) -> None:
    """A volume may tell names apart by case; containment never folds case away."""
    root = tmp_path / "data" / "Work"
    root.mkdir(parents=True)
    twin = tmp_path / "data" / "work"
    if twin.exists():
        pytest.skip("this volume does not tell names apart by case")
    twin.mkdir()
    (twin / "private.txt").write_text("x\n", encoding="utf-8")
    event = read("twin", twin / "private.txt")
    assert una.work_dir_refusal_for_call(event, str(root.resolve()))


class _Withdrawable(Provider):
    """A provider whose transport reads ``withdraw_if`` right before it writes."""

    approval_withdrawable = True

    def __init__(self, before_write: Any) -> None:
        super().__init__()
        self.before_write = before_write

    async def approve_tool(self, request_id: str, *, withdraw_if: Any = None) -> bool:
        from kiro_crew.permission_floor import raise_if_withdrawn

        self.before_write()
        raise_if_withdrawn(withdraw_if)
        return await super().approve_tool(request_id)


@pytest.mark.parametrize("ends", ["while_the_gate_judges", "under_the_transport_lock"])
def test_an_approval_whose_grant_ends_before_it_is_sent_is_refused(
    monkeypatch, work: Path, spec, declared, sel_rows, ends: str
) -> None:
    """The grant ends after the floor passed the call: nothing is approved."""

    def _revoke(*_args: Any, **_kwargs: Any) -> None:
        waa.revoke_app(APP)

    class _RevokingGate(Gate):
        def on_tool_call(self, title: str, **kwargs: Any) -> Any:
            _revoke()
            return super().on_tool_call(title, **kwargs)

    streaming(monkeypatch, [read("r1", work / "src" / "a.py")])
    manager = Manager()
    gate: Any = Gate()
    if ends == "while_the_gate_judges":
        gate = _RevokingGate()
    else:
        manager.provider = _Withdrawable(_revoke)
    run(
        sdk(manager, work.parent, gate).pool().run("x", agent=AGENT, unattended=True, work_dir=work)
    )
    assert manager.provider.approved == [] and manager.provider.rejected == ["r1"]
    decisions = [
        (r["outcome"], (r.get("metadata") or {}).get("mechanism", "")) for r in tool_rows(sel_rows)
    ]
    assert decisions == [
        ("approval_pending", una.MECHANISM_GRANT),
        ("denied", una.MECHANISM_GRANT),
    ]


def test_an_approval_that_cannot_be_recorded_is_refused(
    monkeypatch, work: Path, spec, declared, sel_rows
) -> None:
    sel_rows.log_tool_invocation.side_effect = _raise_on_critical
    streaming(monkeypatch, [read("r1", work / "src" / "a.py")])
    manager = Manager()
    pool = sdk(manager, work.parent, Gate()).pool()
    run(pool.run("x", agent=AGENT, unattended=True, work_dir=work))
    assert manager.provider.approved == [] and manager.provider.rejected == ["r1"]
    mechanisms = [
        (r.get("metadata") or {}).get("mechanism")
        for r in tool_rows(sel_rows)
        if r["outcome"] == "denied"
    ]
    assert mechanisms == [una.MECHANISM_AUDIT]


@pytest.mark.parametrize("setup", ["undeclared", "no_gate", "no_data", "approving"])
def test_an_unattended_task_its_backing_cannot_hold_is_refused_before_a_session_opens(
    monkeypatch, work: Path, spec, declared, denials, setup: str
) -> None:
    streaming(monkeypatch, [])
    manager = Manager()
    gate: Any = Gate()
    data_dir: Path | None = work.parent
    if setup == "undeclared":
        declared["refusal"] = "not_declared"
    elif setup == "no_gate":
        gate = None
    elif setup == "no_data":
        data_dir = None
    else:
        spec["allowedTools"] = ["@gh"]
    pool = sdk(manager, data_dir, gate).pool()
    with pytest.raises(AgentTurnRefused):
        run(pool.run("x", agent=AGENT, unattended=True, work_dir=work))
    assert manager.opened == [] and len(denials) == 1
    assert waa._held == {}


def test_an_unattended_task_names_its_agent(monkeypatch, work: Path, spec, declared, denials):
    streaming(monkeypatch, [])
    manager = Manager()
    with pytest.raises(ValueError):
        run(sdk(manager, work, Gate()).pool().run("x", unattended=True))
    assert manager.opened == [] and len(denials) == 1


def test_the_approval_mode_ceiling_refuses_an_unattended_task(
    monkeypatch, work: Path, spec, declared, denials
) -> None:
    import dataclasses

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import context as ctx_mod
    from kiro_crew.platform.bootstrap import build_default_context
    from kiro_crew.platform.governance import parse_policy

    streaming(monkeypatch, [])
    base = build_default_context(KiroCrewConfig.load())
    ceiling = parse_policy(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "approval_modes": {"mode": "deny", "deny": ["yolo"]},
        }
    )
    ctx_mod.set_context(dataclasses.replace(base, governance=ceiling))
    manager = Manager()
    pool = sdk(manager, work.parent, Gate()).pool()
    try:
        with pytest.raises(AgentTurnRefused):
            run(pool.run("x", agent=AGENT, unattended=True, work_dir=work))
    finally:
        ctx_mod.reset_context()
    assert manager.opened == [] and len(denials) == 1
