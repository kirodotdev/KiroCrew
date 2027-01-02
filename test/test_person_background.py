"""Background work for one chat runs on that chat's own KAS process, one session per task."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from shared_crew_gate import shared_crew  # noqa: F401

from kiro_crew import runtime_ownership as ro
from kiro_crew.acp import chat_runtime_sharing_fabric as sharing_fabric
from kiro_crew.acp import person_background as pb
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
from kiro_crew.start_priority import StartPriority
from kiro_crew.testing.ids import UNALLOCATABLE_PID

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")  # the fabric's path

OWNER = "dashboard:chat-1-1790000000"
POOL = sharing_fabric.POOL_PRINCIPAL
#: The scope of a start placed alone (``_place_alone``): unique, so nothing joins it.
ALONE = "gen-alone-1"


def _settings(sandbox: str = "standard") -> SimpleNamespace:
    """A manager's config: the tier a process starts at now."""
    return SimpleNamespace(agent=SimpleNamespace(sandbox=sandbox))


class _Runtime:
    def __init__(self, backend: str = ACP_BACKEND_KAS, fail: bool = False) -> None:
        self.pid = UNALLOCATABLE_PID
        self.acp_backend = backend
        self.sandbox_mode = "standard"
        self.handle = SimpleNamespace(session_id="bg-1", destroy=AsyncMock(), served_model="m")
        self.create_session = AsyncMock(
            side_effect=RuntimeError("refused") if fail else None, return_value=self.handle
        )
        self.kill = AsyncMock()

    def is_alive(self) -> bool:
        return True


def _scenario(
    runtime,
    *,
    key_scope=POOL,
    closed=False,
    backend=ACP_BACKEND_KAS,
    config=None,
    **open_kwargs,
):
    """Place OWNER's lease on *runtime*, keyed in *key_scope*, then open a task."""

    async def run():
        table = FabricRuntimeOwnership()
        pb.table = lambda: table
        try:
            key = SimpleNamespace(trust_scope=(key_scope, "", ""))

            async def spawn():
                return runtime

            placed = await table.acquire(key, OWNER, spawn, cap=10)
            if closed:
                table.close_to_joins(runtime.pid)
            session = await pb.open_person_background(
                OWNER,
                agent="kirocrew-lite",
                background_backend=backend,
                config=config or _settings(),
                **open_kwargs,
            )
            return table, placed, session
        finally:
            pb.table = ro.table

    return asyncio.run(run())


def test_a_task_for_a_chat_runs_tool_free_on_that_chat_s_process():
    runtime = _Runtime()
    table, _placed, session = _scenario(runtime)
    assert session is not None and session.runtime is runtime
    kwargs = runtime.create_session.await_args.kwargs
    assert kwargs["agent"] == "kirocrew-lite" and kwargs["mcp_servers"] == []
    assert table.leases_on_runtime(runtime) == 2
    pb.table = lambda: table
    try:
        asyncio.run(session.destroy())
    finally:
        pb.table = ro.table
    runtime.handle.destroy.assert_awaited_once()
    # The chat still holds its lease, so the process lives on.
    assert table.leases_on_runtime(runtime) == 1
    runtime.kill.assert_not_awaited()


@pytest.mark.parametrize("priority", list(StartPriority))
def test_a_task_starts_its_session_at_the_priority_it_was_asked_for(priority):
    # A person-waiting task must not queue behind background starts on the owner's process.
    runtime = _Runtime()
    _table, _placed, session = _scenario(runtime, start_priority=priority)
    assert session is not None
    assert runtime.create_session.await_args.kwargs["start_priority"] is priority


def test_a_task_starts_in_the_background_when_no_priority_is_given():
    runtime = _Runtime()
    _scenario(runtime)
    assert runtime.create_session.await_args.kwargs["start_priority"] is StartPriority.BACKGROUND


@pytest.mark.parametrize(
    "case",
    ["a_process_of_its_own", "not_kas", "closed", "no_owner"],
)
def test_anything_but_the_owner_s_own_open_kas_process_takes_the_bg_runtime(case):
    runtime = _Runtime(backend=ACP_BACKEND_CLAUDE if case == "not_kas" else ACP_BACKEND_KAS)
    if case == "no_owner":
        table = FabricRuntimeOwnership()
        pb.table = lambda: table
        try:
            # No owning chat: no pool, so nothing is joined.
            opened = pb.open_person_background(
                "", agent="kirocrew-lite", background_backend=ACP_BACKEND_KAS, config=_settings()
            )
            assert asyncio.run(opened) is None
        finally:
            pb.table = ro.table
        return
    _table, _placed, session = _scenario(
        runtime,
        key_scope=ALONE if case == "a_process_of_its_own" else POOL,
        closed=case == "closed",
    )
    assert session is None
    runtime.create_session.assert_not_awaited()


@pytest.mark.usefixtures("shared_crew")
@pytest.mark.parametrize(
    ("now", "joins"),
    [
        (_settings("standard"), True),
        (_settings("off"), True),
        (_settings("strict"), False),
    ],
)
def test_a_task_joins_no_engine_looser_than_the_setting_now(now, joins):
    """As ``_bg`` leaves its own process once ``agent.sandbox`` is tightened."""
    _table, _placed, session = _scenario(_Runtime(), config=now)
    assert (session is not None) is joins


def test_an_owner_chat_s_task_joins_its_pool_process_with_shared_crew_on_or_off():
    """The placement keys the owner's chat in the one pool, teammates admitted or not, and
    the chat's background task joins the process that chat holds."""
    scope = sharing_fabric.share_principal_of(OWNER)
    assert scope == POOL
    runtime = _Runtime()
    table, _placed, session = _scenario(runtime, key_scope=scope)
    assert session is not None and session.runtime is runtime
    assert table.leases_on_runtime(runtime) == 2


def test_a_refused_start_gives_the_lease_back_and_falls_back():
    runtime = _Runtime(fail=True)
    table, _placed, session = _scenario(runtime)
    assert session is None
    assert table.leases_on_runtime(runtime) == 1


def test_the_last_holder_s_task_ends_the_process():
    runtime = _Runtime()

    async def run():
        table = FabricRuntimeOwnership()
        pb.table = lambda: table
        try:
            key = SimpleNamespace(trust_scope=(POOL, "", ""))

            async def spawn():
                return runtime

            placed = await table.acquire(key, OWNER, spawn, cap=10)
            session = await pb.open_person_background(
                OWNER, agent="kirocrew-lite", background_backend=ACP_BACKEND_KAS, config=_settings()
            )
            await table.release(placed.lease)  # the chat leaves mid-task
            runtime.kill.assert_not_awaited()
            await session.destroy()
        finally:
            pb.table = ro.table

    asyncio.run(run())
    runtime.kill.assert_awaited_once()


def test_a_one_liner_for_a_chat_never_touches_the_bg_runtime(monkeypatch):
    from kiro_crew.llm_helpers_parts import background_turns as bt

    handle = SimpleNamespace(destroy=AsyncMock(), served_model="")

    async def prompt(_text, allow_image=False):
        yield SimpleNamespace(kind=bt.EVENT_TEXT_CHUNK, text="Title")
        yield SimpleNamespace(kind=bt.EVENT_COMPLETE, stop_reason="end_turn", text="")

    handle.prompt = prompt
    opened: list[str] = []

    async def fake_open(owner, start_priority, background_backend, config, model=None):
        opened.append(owner)
        return handle

    monkeypatch.setattr(bt, "_open_person_background", fake_open)
    sessions = SimpleNamespace(get_bg_session=AsyncMock())
    text = asyncio.run(
        bt.run_bg_oneliner(sessions, "name it", crew_log_session_key=OWNER, memory_gate=False)
    )
    assert text == "Title" and opened == [OWNER]
    sessions.get_bg_session.assert_not_awaited()
    handle.destroy.assert_awaited_once()


def test_a_consolidation_for_a_chat_runs_in_a_session_destroyed_after(monkeypatch):
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.llm_helpers_parts import background_turns as bt

    person = SimpleNamespace(
        handle=SimpleNamespace(session_id="bg-2", served_model=""),
        runtime=SimpleNamespace(pid=UNALLOCATABLE_PID - 4, acp_backend=ACP_BACKEND_KAS),
        destroy=AsyncMock(),
    )

    async def fake_open(owner, start_priority, background_backend, config, model=None):
        return person

    monkeypatch.setattr(bt, "_open_person_background", fake_open)
    monkeypatch.setattr(
        agent_specs, "authored_spec_toolless_verdict", lambda name, backend=None: True
    )
    monkeypatch.setattr(
        agent_specs,
        "session_spec_declares_zero_tools",
        lambda agent, runtime, authored_before_spawn: authored_before_spawn,
    )
    sessions = SimpleNamespace(get_or_create=AsyncMock(), _configured_bg_backend_raw=lambda: "kas")

    async def run():
        async with bt.background_turn(
            sessions,
            task="consolidation",
            agent="kirocrew-lite",
            session_key="_consolidate",
            fresh_conversation=True,
            crew_log_kind="memory_consolidation",
            crew_log_session_key=OWNER,
        ) as client:
            assert client._handle is person.handle
            person.destroy.assert_not_awaited()

    asyncio.run(run())
    person.destroy.assert_awaited_once()
    sessions.get_or_create.assert_not_awaited()


@pytest.mark.parametrize("case", ["unconfirmed_after_start", "rewrite_running"])
def test_a_consolidation_whose_spec_is_not_confirmed_after_start_uses_the_bg_session(
    monkeypatch, case
):
    """The person path runs the after-start check and rewrite gate the ``_bg`` path runs."""
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.llm_helpers_parts import background_turns as bt

    person = SimpleNamespace(
        handle=SimpleNamespace(session_id="bg-3", served_model=""),
        runtime=SimpleNamespace(pid=UNALLOCATABLE_PID - 5, acp_backend=ACP_BACKEND_KAS),
        destroy=AsyncMock(),
    )

    async def fake_open(owner, start_priority, background_backend, config, model=None):
        return person

    seen: list[tuple[str, bool]] = []

    def after_start(agent, runtime, authored_before_spawn):
        seen.append((agent, authored_before_spawn))
        return case != "unconfirmed_after_start" and authored_before_spawn

    monkeypatch.setattr(bt, "_open_person_background", fake_open)
    monkeypatch.setattr(
        agent_specs, "authored_spec_toolless_verdict", lambda name, backend=None: True
    )
    monkeypatch.setattr(agent_specs, "session_spec_declares_zero_tools", after_start)
    if case == "rewrite_running":
        monkeypatch.setitem(bt._lite_rewrites, "running", 1)
    bg_client = object()
    sessions = SimpleNamespace(
        get_or_create=AsyncMock(return_value=(bg_client, False, False)),
        _configured_bg_backend_raw=lambda: "kas",
    )
    monkeypatch.setattr(bt, "_lite_spec_unconfirmed", AsyncMock(return_value=False))

    async def run():
        async with bt.background_turn(
            sessions,
            task="consolidation",
            agent="kirocrew-lite",
            session_key="_consolidate",
            crew_log_kind="memory_consolidation",
            crew_log_session_key=OWNER,
        ) as client:
            return client

    client = asyncio.run(run())
    assert seen == [("kirocrew-lite", case != "rewrite_running")]
    person.destroy.assert_awaited_once()
    sessions.get_or_create.assert_awaited_once()
    assert client is bg_client


def test_a_repair_landing_during_the_after_start_read_leaves_the_person_session_unconfirmed(
    monkeypatch,
):
    """A rewrite begun while the after-start read runs may have hidden what the
    session loaded, so the clean file does not vouch for it: the read is taken again
    without the pre-start vouch, as on the ``_bg`` path, and the turn falls back."""
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.llm_helpers_parts import background_turns as bt

    person = SimpleNamespace(
        handle=SimpleNamespace(session_id="bg-4", served_model=""),
        runtime=SimpleNamespace(pid=UNALLOCATABLE_PID - 6, acp_backend=ACP_BACKEND_KAS),
        destroy=AsyncMock(),
    )

    async def fake_open(owner, start_priority, background_backend, config, model=None):
        return person

    monkeypatch.setitem(bt._lite_rewrites, "begun", bt._lite_rewrites["begun"])
    seen: list[bool] = []

    def after_start(agent, runtime, authored_before_spawn):
        seen.append(authored_before_spawn)
        if len(seen) == 1:
            # The repair lands inside this read: ``repair_lite_spec``'s first step.
            bt._lite_rewrites["begun"] += 1
        return authored_before_spawn

    monkeypatch.setattr(bt, "_open_person_background", fake_open)
    monkeypatch.setattr(
        agent_specs, "authored_spec_toolless_verdict", lambda name, backend=None: True
    )
    monkeypatch.setattr(agent_specs, "session_spec_declares_zero_tools", after_start)
    bg_client = object()
    sessions = SimpleNamespace(
        get_or_create=AsyncMock(return_value=(bg_client, False, False)),
        _configured_bg_backend_raw=lambda: "kas",
    )
    monkeypatch.setattr(bt, "_lite_spec_unconfirmed", AsyncMock(return_value=False))

    async def run():
        async with bt.background_turn(
            sessions,
            task="consolidation",
            agent="kirocrew-lite",
            session_key="_consolidate",
            crew_log_kind="memory_consolidation",
            crew_log_session_key=OWNER,
        ) as client:
            return client

    client = asyncio.run(run())
    assert seen == [True, False]
    person.destroy.assert_awaited_once()
    assert client is bg_client


_SERVER = {"mcpServers": {"x": {"command": "x"}}}


def _plant_specs(monkeypatch, *, lite_mounts: bool, chat_mounts: bool):
    """Real specs in the test's agents folder: Crew's lite spec and a person's chat agent."""
    import json

    from kiro_crew import agent as agent_module
    from kiro_crew.agent_materialization import service_agents

    monkeypatch.setattr(agent_module, "_background_agent_model", lambda: "auto")
    monkeypatch.setattr(agent_module, "_background_cc_model", lambda: "auto")
    monkeypatch.setattr(agent_module.agent_state, "set_cc_model", lambda *_a, **_k: None)
    agents = agent_module.kiro_agents_dir_path()
    agents.mkdir(parents=True, exist_ok=True)
    service_agents._install_lite_agent_fallback()
    lite = agents / agent_module._LITE_AGENT_FILENAME
    if lite_mounts:
        mounting = {**json.loads(lite.read_text()), **_SERVER}
        lite.write_text(json.dumps(mounting))
        # KAS is sent Crew's own template, never the file (``lite_spec_for_kas``), so
        # a lite spec KAS runs mounts a server only when that template does.
        monkeypatch.setattr(agent_module, "lite_spec_for_kas", lambda: mounting)
    chat = {"name": "mychat", "description": "a person's chat agent", "tools": []}
    (agents / "mychat.json").write_text(json.dumps({**chat, **(_SERVER if chat_mounts else {})}))


def _kas_process():
    """The KAS process a chat is on: no projection, running the chat agent."""
    return SimpleNamespace(
        _agent="mychat", _work_dir=None, _native_skill_projection=None, acp_backend=ACP_BACKEND_KAS
    )


@pytest.mark.parametrize("lite_mounts", [False, True])
def test_the_after_start_read_judges_the_session_s_agent_not_the_process_s(
    monkeypatch, lite_mounts
):
    """On KAS the answer follows the background agent's spec, whichever way the
    process's own chat agent answers."""
    from kiro_crew.agent_sdk.agent_specs import session_spec_declares_zero_tools

    _plant_specs(monkeypatch, lite_mounts=lite_mounts, chat_mounts=not lite_mounts)
    confirmed = session_spec_declares_zero_tools(
        "kirocrew-lite", _kas_process(), authored_before_spawn=True
    )
    assert confirmed is (not lite_mounts)


@pytest.mark.parametrize("lite_mounts", [False, True])
def test_a_consolidation_on_a_chat_s_process_runs_the_real_kas_check(monkeypatch, lite_mounts):
    """The person path's after-start read, unstubbed: a lite spec that mounts a server
    sends the turn to the shared background session; a tool-less one keeps it."""
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.llm_helpers_parts import background_turns as bt

    _plant_specs(monkeypatch, lite_mounts=lite_mounts, chat_mounts=not lite_mounts)
    person = SimpleNamespace(
        handle=SimpleNamespace(session_id="bg-4", served_model=""),
        runtime=_kas_process(),
        destroy=AsyncMock(),
    )

    async def fake_open(owner, start_priority, background_backend, config, model=None):
        return person

    monkeypatch.setattr(bt, "_open_person_background", fake_open)
    # The pre-start read is the one the turn already took; the after-start read is real.
    monkeypatch.setattr(
        agent_specs, "authored_spec_toolless_verdict", lambda name, backend=None: True
    )
    monkeypatch.setattr(bt, "_lite_spec_unconfirmed", AsyncMock(return_value=False))
    bg_client = object()
    sessions = SimpleNamespace(
        get_or_create=AsyncMock(return_value=(bg_client, False, False)),
        _configured_bg_backend_raw=lambda: "kas",
    )

    async def run():
        async with bt.background_turn(
            sessions,
            task="consolidation",
            agent="kirocrew-lite",
            session_key="_consolidate",
            crew_log_kind="memory_consolidation",
            crew_log_session_key=OWNER,
        ) as client:
            return client

    client = asyncio.run(run())
    if lite_mounts:
        assert client is bg_client
    else:
        assert client._handle is person.handle
        sessions.get_or_create.assert_not_awaited()
    person.destroy.assert_awaited_once()


class _ManagerCfg:
    """The session manager's config: the background agent's model pin is ``role-pin``."""

    def __init__(self) -> None:
        self.asked: list[tuple] = []
        self.agent = _settings().agent

    def acp_effective_model(self, agent, override, namespace=None):
        self.asked.append((agent, override))
        return "role-pin" if agent == "kirocrew-lite" else "chat-pin"


def _pins(monkeypatch) -> list[tuple]:
    """Record each model pin sent; a read of the config file on disk fails the test."""
    from kiro_crew.acp import session_handle_model_selection as selection
    from kiro_crew.config import loader

    applied: list[tuple] = []

    async def apply(handle, configured_model, *, backend):
        applied.append((handle, configured_model, backend))

    def disk(cls):
        raise AssertionError("the person path read config.json from disk")

    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(disk))
    monkeypatch.setattr(selection, "apply_configured_model", apply)
    return applied


def test_a_task_on_a_chat_s_process_runs_on_the_background_role_s_model(monkeypatch):
    """The session is put on the background agent's model from the manager's own config,
    as the ``_bg`` start selects it, never left on what the chat's process gives it."""
    applied = _pins(monkeypatch)
    cfg = _ManagerCfg()
    runtime = _Runtime()
    _table, _placed, session = _scenario(runtime, config=cfg)
    assert session is not None
    assert cfg.asked == [("kirocrew-lite", None)]
    assert applied == [(runtime.handle, "role-pin", ACP_BACKEND_KAS)]


def _adopted(monkeypatch, backend):
    """Make ``live.adopted`` read ``agent.acp_backend`` *backend*: the person path must not ask it."""
    from kiro_crew.config import live

    monkeypatch.setattr(
        live, "adopted", lambda: SimpleNamespace(agent=SimpleNamespace(acp_backend=backend))
    )


def _manager_reads(case):
    """``_configured_bg_backend_raw`` as the session manager answers it for *case*."""
    if case == "missing":
        return {}
    if case == "raises":

        def raises():
            raise RuntimeError("config broke")

        return {"_configured_bg_backend_raw": raises}
    return {"_configured_bg_backend_raw": lambda: case}


def _with_owner_on(runtime, coro_fn):
    """Run *coro_fn* with OWNER's lease on *runtime*, keyed in the pool: its result, and
    the leases on *runtime* after it (OWNER's alone, whether or not a task joined)."""

    async def run():
        table = FabricRuntimeOwnership()
        pb.table = lambda: table
        try:

            async def spawn():
                return runtime

            await table.acquire(SimpleNamespace(trust_scope=(POOL, "", "")), OWNER, spawn, cap=10)
            return await coro_fn(), table.leases_on_runtime(runtime)
        finally:
            pb.table = ro.table

    return asyncio.run(run())


# (the manager's background backend, what ``live.adopted`` reads, joined?)
_BACKENDS = [
    (ACP_BACKEND_CODEX, ACP_BACKEND_KAS, False),
    (ACP_BACKEND_KAS, ACP_BACKEND_CODEX, True),
    ("missing", ACP_BACKEND_KAS, False),
    ("raises", ACP_BACKEND_KAS, False),
]


@pytest.mark.parametrize(("manager", "adopted", "joined"), _BACKENDS)
def test_a_one_liner_joins_only_when_the_manager_s_background_backend_is_kas(
    monkeypatch, manager, adopted, joined
):
    """The backend ``get_bg_session`` would run it on decides, never a second config read."""
    from kiro_crew.llm_helpers_parts import background_turns as bt

    _adopted(monkeypatch, adopted)
    runtime = _Runtime()
    bg = SimpleNamespace(served_model="", destroy=AsyncMock())

    async def prompt(_text, allow_image=False):
        yield SimpleNamespace(kind=bt.EVENT_TEXT_CHUNK, text="Title")
        yield SimpleNamespace(kind=bt.EVENT_COMPLETE, stop_reason="end_turn", text="")

    bg.prompt = runtime.handle.prompt = prompt
    applied = _pins(monkeypatch)
    sessions = SimpleNamespace(
        get_bg_session=AsyncMock(return_value=bg), _cfg=_ManagerCfg(), **_manager_reads(manager)
    )
    text, leases = _with_owner_on(
        runtime,
        lambda: bt.run_bg_oneliner(
            sessions, "name it", crew_log_session_key=OWNER, memory_gate=False
        ),
    )
    assert text == "Title" and leases == 1
    assert [pin for _h, pin, _b in applied] == (["role-pin"] if joined else [])
    assert runtime.create_session.await_count == int(joined)
    assert sessions.get_bg_session.await_count == int(not joined)


@pytest.mark.parametrize(("manager", "adopted", "joined"), _BACKENDS)
def test_a_background_turn_joins_only_when_the_manager_s_background_backend_is_kas(
    monkeypatch, manager, adopted, joined
):
    from kiro_crew.agent_sdk import agent_specs
    from kiro_crew.llm_helpers_parts import background_turns as bt

    _adopted(monkeypatch, adopted)
    monkeypatch.setattr(
        agent_specs, "authored_spec_toolless_verdict", lambda name, backend=None: True
    )
    monkeypatch.setattr(
        agent_specs,
        "session_spec_declares_zero_tools",
        lambda agent, runtime, authored_before_spawn: True,
    )
    monkeypatch.setattr(bt, "_lite_spec_unconfirmed", AsyncMock(return_value=False))
    runtime = _Runtime()
    bg_client = object()
    applied = _pins(monkeypatch)
    sessions = SimpleNamespace(
        get_or_create=AsyncMock(return_value=(bg_client, False, False)),
        _cfg=_ManagerCfg(),
        **_manager_reads(manager),
    )

    async def turn():
        async with bt.background_turn(
            sessions,
            task="consolidation",
            agent="kirocrew-lite",
            session_key="_consolidate",
            crew_log_kind="memory_consolidation",
            crew_log_session_key=OWNER,
        ) as client:
            return client

    client, leases = _with_owner_on(runtime, turn)
    assert leases == 1
    assert [pin for _h, pin, _b in applied] == (["role-pin"] if joined else [])
    assert runtime.create_session.await_count == int(joined)
    assert sessions.get_or_create.await_count == int(not joined)
    assert (client is bg_client) is not joined


def test_the_task_s_model_is_resolved_off_the_gateway_loop(monkeypatch):
    """An ``auto`` pin reads the installed agent's file."""
    from kiro_crew.acp import session_handle_model_selection

    read_on: list[int] = []
    applied: list[str] = []

    class _Config:
        def acp_effective_model(self, _agent, _model, *, namespace):
            read_on.append(threading.get_ident())
            return "pin"

    async def apply(_handle, pin, *, backend):
        applied.append(pin)

    monkeypatch.setattr(session_handle_model_selection, "apply_configured_model", apply)
    asyncio.run(pb._apply_background_model(object(), "kirocrew-lite", _Config()))
    assert applied == ["pin"] and read_on != [threading.get_ident()]


@pytest.mark.parametrize(
    ("named", "applied_model"), [("auto", ""), ("model-named", "model-named"), (None, "model-chat")]
)
def test_the_model_a_caller_names_comes_before_the_default_model(monkeypatch, named, applied_model):
    """Background Model Auto must not run on the Default Model of the person's chats."""
    from kiro_crew.acp import session_handle_model_selection
    from kiro_crew.config.loader import KiroCrewConfig

    config = KiroCrewConfig()
    config.agent.model = "model-chat"
    apply = AsyncMock()
    monkeypatch.setattr(session_handle_model_selection, "apply_configured_model", apply)
    asyncio.run(pb._apply_background_model(object(), "kirocrew-lite", config, named))
    assert apply.await_args.args[1] == applied_model


@pytest.mark.parametrize("closing", [False, True])
def test_no_task_joins_a_chats_process_while_the_manager_is_closing(monkeypatch, closing):
    """``get_bg_session`` refuses then, and a join must not go around it."""
    from kiro_crew.agent_sdk import person_background
    from kiro_crew.llm_helpers_parts import background_turns as bt

    joined = object()
    opened = AsyncMock(return_value=joined)
    monkeypatch.setattr(person_background, "open_person_background", opened)
    sessions = SimpleNamespace(_closing=closing, _cfg="cfg")

    got = asyncio.run(
        bt._open_person_background(OWNER, StartPriority.BACKGROUND, ACP_BACKEND_KAS, sessions)
    )

    assert got is (None if closing else joined)
    assert opened.await_count == (0 if closing else 1)
    if not closing:
        assert opened.await_args.kwargs["config"] == "cfg"


def test_a_one_liner_is_refused_while_the_manager_is_closing(monkeypatch):
    from kiro_crew.agent_sdk import person_background
    from kiro_crew.llm_helpers_parts import background_turns as bt
    from kiro_crew.session import SessionClosingError

    opened = AsyncMock()
    monkeypatch.setattr(person_background, "open_person_background", opened)
    sessions = SimpleNamespace(
        _closing=True, get_bg_session=AsyncMock(side_effect=SessionClosingError("closing"))
    )
    with pytest.raises(SessionClosingError):
        asyncio.run(
            bt.run_bg_oneliner(sessions, "name it", crew_log_session_key=OWNER, memory_gate=False)
        )
    opened.assert_not_awaited()
