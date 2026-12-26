"""The auto MCP-events shim: harness and server detection, the decision table, the shim."""

from __future__ import annotations

import asyncio
import itertools
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import edition_locks
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.channel_host import auto_boot, auto_detect, boot, deliver, shim
from kiro_crew.channel_host.mcp_http import ChannelServerError
from kiro_crew.config import sections_dashboard
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.config.sections_channels import build_channel_servers_config


@pytest.fixture(autouse=True)
def _fresh_cache() -> Any:
    auto_detect.reset_cache()
    yield
    auto_detect.reset_cache()


# -- harness detection -------------------------------------------------------


@pytest.mark.parametrize(
    "backend, version, native",
    [
        # kiro-cli 3.11.0's bundled engine: KAS, but no MCP events.
        (ACP_BACKEND_KAS, "0.66.168", False),
        (ACP_BACKEND_KAS, "0.66.171", False),
        (ACP_BACKEND_KAS, "0.66.172", True),
        (ACP_BACKEND_KAS, "0.66.179-next.6", True),
        # The release that ships native MCP events: the shim steps aside.
        (ACP_BACKEND_KAS, "0.66.180", True),
        (ACP_BACKEND_KAS, "", False),
        (ACP_BACKEND_KIRO, "0.66.200", False),
        (ACP_BACKEND_CLAUDE, "", False),
    ],
)
def test_harness_mcp_events_table(backend: str, version: str, native: bool) -> None:
    got = auto_detect.harness_mcp_events(backend, version)
    assert got.native is native and got.why


def _init(*methods: str) -> dict[str, Any]:
    return {"agentCapabilities": {"_meta": {"kiro": {"extensionMethods": list(methods)}}}}


@pytest.mark.parametrize(
    "version, init, native",
    [
        # The listed method wins over the version, both ways.
        ("0.66.168", _init("_kiro/events/unsubscribe", "_kiro/session/compact"), True),
        ("0.66.177", _init("_kiro/session/compact"), False),
        ("", _init(), False),
        # No list at all: the running engine's version is the fallback.
        ("0.66.177", {"agentCapabilities": {}}, True),
        ("0.66.168", None, False),
        # A malformed list reads as no list, as Kiro Agent's workflow verbs read it.
        ("0.66.168", _init("_kiro/events/unsubscribe", 3), False),  # type: ignore[arg-type]
    ],
)
def test_the_advertised_events_method_is_the_signal(version: str, init: Any, native: bool) -> None:
    assert auto_detect.harness_mcp_events(ACP_BACKEND_KAS, version, init).native is native


def test_a_non_kas_harness_that_lists_the_method_counts() -> None:
    got = auto_detect.harness_mcp_events(ACP_BACKEND_CLAUDE, "", _init("_kiro/events/unsubscribe"))
    assert got.native is True


def _provider(backend: str, init: Any = None, **versions: str) -> Any:
    return SimpleNamespace(
        capabilities=capabilities_for(backend), initialize_result=init, **versions
    )


def _sessions(provider: Any) -> Any:
    return SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda key: provider))


def test_session_harness_reads_the_engine_of_the_live_provider() -> None:
    state = _sessions(_provider(ACP_BACKEND_KAS, kas_bundle_engine_version="0.66.168"))
    got = auto_detect.session_harness_events(state, "dashboard:member-bot")
    assert got is not None and got.native is False and "0.66.168" in got.why
    state = _sessions(_provider(ACP_BACKEND_KAS, kas_bundle_engine_version="0.66.177"))
    assert auto_detect.session_harness_events(state, "k").native is True  # type: ignore[union-attr]


def test_a_live_session_with_no_recorded_version_reads_crews_engine(monkeypatch: Any) -> None:
    """Before the session records its engine, the installed engine answers; no
    reader of kiro-cli's unpacked engine exists."""
    import kiro_crew.acp.chat_runtime_sharing as chat_runtime_sharing
    import kiro_crew.agent_sdk.kas_engine as kas_engine

    assert not hasattr(chat_runtime_sharing, "relay_engine_version")
    assert not hasattr(kas_engine, "relay_engine_version")

    monkeypatch.setattr(kas_engine, "bundle_engine_version", lambda: "0.66.177")
    got = auto_detect.session_harness_events(_sessions(_provider(ACP_BACKEND_KAS)), "k")
    assert got is not None and got.native is True


def test_session_harness_reads_the_running_engines_initialize_answer() -> None:
    # The running engine is 0.66.168 but lists the method: native.
    provider = _provider(ACP_BACKEND_KAS, kas_bundle_engine_version="0.66.168")
    provider.initialize_result = None
    provider.client = SimpleNamespace(initialize_result=_init("_kiro/events/unsubscribe"))
    got = auto_detect.session_harness_events(_sessions(provider), "k")
    assert got is not None and got.native is True


def test_a_cold_session_is_judged_by_its_pinned_backend(monkeypatch: Any) -> None:
    import kiro_crew.agent_sdk.kas_engine as kas_engine
    import kiro_crew.members as members

    asked: list[Any] = []

    def select(key: Any, member: Any, default: Any, override: Any = None, **kw: Any) -> str:
        asked.append((key, member, default, kw))
        return ACP_BACKEND_KAS

    monkeypatch.setattr(members, "select_provider_backend", select)
    monkeypatch.setattr(kas_engine, "bundle_engine_version", lambda: "0.66.168")
    got = auto_detect.session_harness_events(_sessions(None), "dashboard:member-bot")
    assert got is not None and got.native is False and "no harness running yet" in got.why
    monkeypatch.setattr(kas_engine, "bundle_engine_version", lambda: "0.66.177")
    got = auto_detect.session_harness_events(_sessions(None), "dashboard:member-bot")
    assert got is not None and got.native is True
    # The gate got the member backend, the default and the crewmate pin.
    assert asked[0][0] == "dashboard:member-bot" and "crew_backend" in asked[0][3]


def test_a_cold_session_made_on_a_kiro_pick_is_judged_on_kas(monkeypatch: Any) -> None:
    import kiro_crew.agent_sdk.kas_engine as kas_engine
    import kiro_crew.crewmate_harness as harness
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.members_parts import member_sessions

    # The default is a KAS engine with MCP events.
    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = ACP_BACKEND_KAS
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: cfg))
    monkeypatch.setattr(harness, "crewmate_backend_pin", lambda c, key: None)
    monkeypatch.setattr(kas_engine, "bundle_engine_version", lambda: "0.66.177")
    # After a restart the stored pick is restored (``note_session_backend_pick``).
    monkeypatch.setattr(member_sessions, "_SESSION_BACKEND_PICKS", {})
    member_sessions.note_session_backend_pick("dashboard:made-on-kiro", "kiro")
    got = auto_detect.session_harness_events(_sessions(None), "dashboard:made-on-kiro")
    # The removed Kiro CLI harness's pick runs on KAS, so it is judged as KAS.
    assert got is not None and got.native is True and "kiro-cli" not in got.why
    # Without the pick the same session is judged on the KAS default.
    member_sessions.note_session_backend_pick("dashboard:made-on-kiro", "")
    got = auto_detect.session_harness_events(_sessions(None), "dashboard:made-on-kiro")
    assert got is not None and got.native is True


@pytest.mark.parametrize(
    "installed, native",
    [("", None), ("0.66.168", False), ("0.66.177", True)],
)
def test_a_cold_session_is_judged_by_the_installed_engine(
    monkeypatch: Any, installed: str, native: bool | None
) -> None:
    import kiro_crew.agent_sdk.kas_engine as kas_engine
    import kiro_crew.crewmate_harness as harness
    import kiro_crew.members as members

    monkeypatch.setattr(kas_engine, "bundle_engine_version", lambda: installed)
    monkeypatch.setattr(harness, "crewmate_backend_pin", lambda c, key: None)
    monkeypatch.setattr(members, "select_provider_backend", lambda *a, **k: ACP_BACKEND_KAS)
    got = auto_detect.session_harness_events(_sessions(None), "dashboard:member-bot")
    assert (got.native if got is not None else None) is native


def test_a_cold_session_whose_pin_cannot_be_read_waits(monkeypatch: Any) -> None:
    import kiro_crew.crewmate_harness as harness

    def broken(cfg: Any, key: str) -> Any:
        raise RuntimeError("config unreadable")

    monkeypatch.setattr(harness, "crewmate_backend_pin", broken)
    assert auto_detect.session_harness_events(_sessions(None), "k") is None


# -- server detection ---------------------------------------------------------


class _FakeServer:
    """Stands in for ``McpStdioClient``: one copy of a server, counted."""

    started = 0
    capabilities: dict[str, Any] = {}
    events: list[dict[str, Any]] = []
    modern = True
    fail = False

    def __init__(self, entry: dict[str, Any], **_: Any) -> None:
        self.entry = entry

    async def __aenter__(self) -> "_FakeServer":
        type(self).started += 1
        if type(self).fail:
            raise ChannelServerError("server exited")
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def request(self, method: str, params: dict[str, Any], timeout: float = 30) -> Any:
        assert method == "events/list"
        return {"events": type(self).events}


def _fake(caps: dict[str, Any], events: list[dict[str, Any]], fail: bool = False) -> type:
    return type(
        "Fake", (_FakeServer,), {"started": 0, "capabilities": caps, "events": events, "fail": fail}
    )


_STDIO = {"command": "/usr/bin/srv", "args": ["-x"], "env": {"A": "1"}}
_EVENTS_CAPS = {"extensions": {"io.modelcontextprotocol/events": {}}}


@pytest.mark.asyncio
async def test_a_server_with_the_events_extension_lists_its_event_names_once() -> None:
    fake = _fake(_EVENTS_CAPS, [{"name": "github.changed"}, {"bad": 1}])
    first = await auto_detect.probe_server_events("gh", _STDIO, client=fake)
    again = await auto_detect.probe_server_events("gh", dict(_STDIO), client=fake)
    assert first.events and first.names == ("github.changed",)
    assert again == first and fake.started == 1


@pytest.mark.asyncio
async def test_a_server_without_the_extension_or_with_a_non_object_has_no_events() -> None:
    for caps in ({}, {"extensions": {}}, {"extensions": {"io.modelcontextprotocol/events": True}}):
        auto_detect.reset_cache()
        got = await auto_detect.probe_server_events("x", _STDIO, client=_fake(caps, []))
        assert got.events is False


@pytest.mark.asyncio
async def test_a_failed_probe_is_retried_only_after_its_ttl(monkeypatch: Any) -> None:
    from kiro_crew.testing.clock import ManualClock

    fake = _fake(_EVENTS_CAPS, [], fail=True)
    clock = ManualClock()
    clock.install(monkeypatch, auto_detect)
    assert (await auto_detect.probe_server_events("x", _STDIO, client=fake)).events is False
    await auto_detect.probe_server_events("x", _STDIO, client=fake)
    assert fake.started == 1
    clock.advance(auto_detect.PROBE_FAILURE_TTL_SECS + 1)
    await auto_detect.probe_server_events("x", _STDIO, client=fake)
    assert fake.started == 2


@pytest.mark.asyncio
async def test_a_url_server_is_not_started() -> None:
    got = await auto_detect.probe_server_events("r", {"url": "https://x"}, client=_fake({}, []))
    assert got.events is False


# -- the decision table ---------------------------------------------------------


@pytest.mark.parametrize(
    "preview, harness_native, server_events", list(itertools.product([True, False], repeat=3))
)
def test_decision_table(preview: bool, harness_native: bool, server_events: bool) -> None:
    harness = auto_detect.HarnessEvents(harness_native, "")
    server = auto_detect.ServerEvents(server_events, (), "")
    want = preview and not harness_native and server_events
    assert auto_detect.wants_shim(preview, harness, server) is want


# -- the spec shim ---------------------------------------------------------------


class _PollClient:
    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self.pages, self.asked = pages, []

    async def request(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        assert method == "events/poll"
        self.asked.append(params)
        return self.pages.pop(0)


def _event(n: int) -> dict[str, Any]:
    return {"eventId": f"e{n}", "name": "github.changed", "data": {"text": f"#{n} ci"}}


@pytest.mark.asyncio
async def test_spec_shim_starts_from_now_and_saves_the_page_cursor(tmp_path: Path) -> None:
    store = shim.CursorStore(tmp_path / "c.json", pattern=shim.SPEC_CURSOR, default="")
    got: list[dict[str, Any]] = []

    async def take(event: dict[str, Any]) -> bool:
        got.append(event)
        return True

    s = shim.SpecEventsShim(
        "gh", "sub", lambda: None, "github.changed", {"target": "a/b"}, store, take
    )
    client = _PollClient([{"events": [_event(1)], "cursor": "c-7", "nextPollMs": 45000}])
    out = await s._poll(client, s.event_name, s.cursor)
    assert client.asked[0] == {
        "name": "github.changed",
        "arguments": {"target": "a/b"},
        "cursor": None,
    }
    assert await s._take(out) is True
    assert [e["eventId"] for e in got] == ["e1"] and store.load("sub") == "c-7"
    assert s._wait == 45.0


@pytest.mark.asyncio
async def test_spec_shim_keeps_the_cursor_on_a_held_event_and_skips_taken_ones(
    tmp_path: Path,
) -> None:
    store = shim.CursorStore(tmp_path / "c.json", pattern=shim.SPEC_CURSOR, default="")
    took: list[str] = []
    hold = {"e2"}

    async def take(event: dict[str, Any]) -> bool:
        if event["eventId"] in hold:
            return False
        took.append(event["eventId"])
        return True

    s = shim.SpecEventsShim("gh", "sub", lambda: None, "github.changed", {}, store, take)
    s.cursor = "c-1"
    page = {"events": [_event(1), _event(2), {"eventId": "x", "name": "other"}], "cursor": "c-9"}
    assert await s._take(page) is False
    assert s.cursor == "c-1" and store.load("sub") == ""
    hold.clear()
    assert await s._take(page) is True
    assert took == ["e1", "e2"] and store.load("sub") == "c-9"


@pytest.mark.asyncio
async def test_a_held_page_resumes_at_the_held_event_without_polling_again(
    tmp_path: Path,
) -> None:
    store = shim.CursorStore(tmp_path / "c.json", pattern=shim.SPEC_CURSOR, default="")
    took: list[str] = []
    hold = {"e3"}

    async def take(event: dict[str, Any]) -> bool:
        if event["eventId"] in hold:
            return False
        took.append(event["eventId"])
        return True

    s = shim.SpecEventsShim("gh", "sub", lambda: None, "github.changed", {}, store, take)
    # More events than the eventId memory holds: replaying from the start would loop.
    s._seen.clear()
    page = {"events": [_event(n) for n in range(1, 6)], "cursor": "c-9"}
    assert await s._take(page) is False
    client = _PollClient([])
    held = await s._poll(client, s.event_name, s.cursor)
    assert client.asked == [] and [e["eventId"] for e in held["events"]] == ["e3", "e4", "e5"]
    hold.clear()
    assert await s._take(held) is True
    assert took == ["e1", "e2", "e3", "e4", "e5"] and store.load("sub") == "c-9"
    assert s._held is None


def test_a_saved_channel_servers_switch_reads_as_slack_v2() -> None:
    from kiro_crew.config.loader_builders import _feature_previews
    from kiro_crew.config.sections import FEATURE_PREVIEW_DEFAULT_ON

    on = dict.fromkeys(FEATURE_PREVIEW_DEFAULT_ON, True)  # the default-on previews
    assert _feature_previews({"channel_servers": True}, {}) == {**on, "slack_v2": True}
    kept_off = {**on, "slack_v2": False}
    assert _feature_previews({"channel_servers": True, "slack_v2": False}, {}) == kept_off
    # Still off until MCP events is on, with the saved value kept.
    cfg = _cfg(**_feature_previews({"channel_servers": True}, {}))
    assert edition_locks.preview_on("slack_v2", cfg) is False
    assert edition_locks.preview_missing("slack_v2", cfg) == ("mcp_events",)


def test_mcp_event_text_is_marked_untrusted_and_framed() -> None:
    text = deliver.mcp_event_text("gh[x]", _event(3))
    assert text == "[MCP event, untrusted] [ghx github.changed] [event e3] #3 ci"
    raw = deliver.mcp_event_text("s", {"eventId": "e", "name": "n", "data": {"k": 1}})
    assert raw.endswith('{"k":1}')


# -- boot and the supervisor ------------------------------------------------------


@pytest.mark.asyncio
async def test_off_by_default_starts_nothing() -> None:  # mcp_events unset
    orch = SimpleNamespace(_cfg=KiroCrewConfig(), _auto_events_task=None)
    await auto_boot.start_auto_events(orch)
    assert orch._auto_events_task is None


def test_config_keeps_the_auto_event_settings() -> None:
    raw = {"gh": [{"name": "github.changed", "arguments": {}}]}
    cfg = build_channel_servers_config(
        {"auto_event_subscriptions": raw, "auto_event_sessions": ["dashboard:a", 3]}
    )
    assert cfg.auto_event_subscriptions == raw and cfg.auto_event_sessions == ["dashboard:a"]
    assert (
        build_channel_servers_config({"auto_event_subscriptions": []}).auto_event_subscriptions
        == {}
    )
    subs = auto_boot.parse_subscriptions({"gh": [{"name": "n"}, {"arguments": {}}, "x"]})
    assert subs == {"gh": (auto_boot.Subscription("n", {}),)}


@pytest.mark.parametrize(
    "native, events, started", [(False, True, 1), (True, True, 0), (False, False, 0)]
)
@pytest.mark.asyncio
async def test_reconcile_runs_a_shim_only_where_the_table_says(
    monkeypatch: Any, tmp_path: Path, native: bool, events: bool, started: int
) -> None:
    ran: list[str] = []

    class _Shim:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def run(self) -> None:
            ran.append("run")
            await asyncio.Event().wait()

    monkeypatch.setattr(shim, "SpecEventsShim", _Shim)
    monkeypatch.setattr(
        auto_detect,
        "session_harness_events",
        lambda state, key: auto_detect.HarnessEvents(native, ""),
    )
    monkeypatch.setattr(
        auto_boot,
        "kit_servers",
        lambda key, agent, kind, wd=None, project="": {"gh": dict(_STDIO), "other": {}},
    )

    async def probe(name: str, entry: dict[str, Any], **kw: Any) -> auto_detect.ServerEvents:
        return auto_detect.ServerEvents(events, ("github.changed",) if events else (), "")

    monkeypatch.setattr(auto_detect, "probe_server_events", probe)
    orch = SimpleNamespace(dashboard_state=SimpleNamespace(_slots=_open_bot()))
    subs = {"gh": [{"name": "github.changed", "arguments": {"target": "a/b"}}]}
    sup = auto_boot.AutoEvents(orch, subs, ["dashboard:bot"], tmp_path)
    await sup.reconcile()
    await asyncio.sleep(0)
    assert len(sup.tasks) == started and len(ran) == started
    for task in sup.tasks.values():
        task.cancel()
    await asyncio.gather(*sup.tasks.values(), return_exceptions=True)


def _open_bot() -> dict[str, Any]:
    """The open dashboard slot ``dashboard:bot`` the supervisor tests subscribe."""
    return {"bot": SimpleNamespace(key="bot", agent="", agent_kind="", project="")}


def _kit_spec(tmp_path: Path, monkeypatch: Any, *, registry: bool = False) -> list[Any]:
    servers = {
        "gh": _STDIO,
        "off": {**_STDIO, "disabled": True},
        "muted": _STDIO,
        # An admin catalog's record with a runnable command: never launched here.
        "catalog": {**_STDIO, "type": "registry"},
    }
    import kiro_crew.agent as agent_facade
    import kiro_crew.agent_sdk.session_kit as session_kit
    import kiro_crew.mcp_cleanup as mcp_cleanup
    import kiro_crew.session_agent_selection as selection

    asked: list[Any] = []

    def resolve(*args: Any, **kwargs: Any) -> Any:
        asked.append((args[2], args[3], kwargs))
        return SimpleNamespace(kiro_agent="bot-file")

    monkeypatch.setattr(selection, "resolve_session_agent_bindings", resolve)

    def entries(name: str, work_dir: Any, key: str) -> dict[str, Any]:
        asked.append(("kit", name, work_dir, key))
        return dict(servers) if name == "bot-file" else {}

    monkeypatch.setattr(session_kit, "session_kit_entries", entries)
    monkeypatch.setattr(
        mcp_cleanup, "mcp_server_muted_in_any_store", lambda name, entry=None, **k: name == "muted"
    )
    monkeypatch.setattr(agent_facade, "_mcp_registry_mode", lambda: registry)
    return asked


def test_kit_servers_reads_the_spec_the_member_bindings_name(
    monkeypatch: Any, tmp_path: Path
) -> None:
    asked = _kit_spec(tmp_path, monkeypatch)
    # The roster alias ("bot") differs from the spec's name: the bindings decide.
    got = auto_boot.kit_servers("dashboard:member-bot", "bot", "member", "/work/bot")
    assert got == {"gh": _STDIO}
    assert asked[0][:2] == ("dashboard:member-bot", "bot")
    assert asked[0][2] == {"agent_kind": "member"}
    # What the session mounts on that spec, in its own work dir.
    assert asked[1] == ("kit", "bot-file", "/work/bot", "dashboard:member-bot")


def test_kit_servers_launches_nothing_under_an_mcp_registry_ceiling(
    monkeypatch: Any, tmp_path: Path
) -> None:
    _kit_spec(tmp_path, monkeypatch, registry=True)
    assert auto_boot.kit_servers("dashboard:member-bot", "bot", "member") == {}
    import kiro_crew.agent as agent_facade

    def unreadable() -> bool:
        raise RuntimeError("config plane down")

    monkeypatch.setattr(agent_facade, "_mcp_registry_mode", unreadable)
    assert auto_boot._registry_governed() is True


@pytest.mark.asyncio
async def test_a_changed_launch_entry_replaces_the_shim(monkeypatch: Any, tmp_path: Path) -> None:
    started: list[str] = []

    class _Shim:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def run(self) -> None:
            started.append("run")
            await asyncio.Event().wait()

    monkeypatch.setattr(shim, "SpecEventsShim", _Shim)
    monkeypatch.setattr(
        auto_detect,
        "session_harness_events",
        lambda state, key: auto_detect.HarnessEvents(False, ""),
    )
    entry = {"gh": dict(_STDIO)}
    monkeypatch.setattr(
        auto_boot,
        "kit_servers",
        lambda key, agent, kind, wd=None, project="": {"gh": dict(entry["gh"])},
    )

    async def probe(name: str, e: dict[str, Any], **kw: Any) -> auto_detect.ServerEvents:
        return auto_detect.ServerEvents(True, ("github.changed",), "")

    monkeypatch.setattr(auto_detect, "probe_server_events", probe)
    orch = SimpleNamespace(dashboard_state=SimpleNamespace(_slots=_open_bot()))
    subs = {
        "gh": [
            {"name": "github.changed", "arguments": {}},
            {"name": "github.changed", "arguments": {"t": 1}},
        ]
    }
    sup = auto_boot.AutoEvents(orch, subs, ["dashboard:bot"], tmp_path)
    await sup.reconcile()
    first = set(sup.tasks)
    entry["gh"] = {**_STDIO, "args": ["-y"]}
    await sup.reconcile()
    assert len(first) == 2 and len(sup.tasks) == 2 and not first & set(sup.tasks)
    for task in sup.tasks.values():
        task.cancel()
    await asyncio.gather(*sup.tasks.values(), return_exceptions=True)


def test_a_mate_owned_bot_reads_its_own_file(monkeypatch: Any, tmp_path: Path) -> None:
    _kit_spec(tmp_path, monkeypatch)
    import kiro_crew.mate_worker_kit as kit
    import kiro_crew.session_agent_selection as selection

    monkeypatch.setattr(
        selection,
        "resolve_session_agent_bindings",
        lambda *a, **k: SimpleNamespace(
            kiro_agent="kirocrew-mate-conductor", selection_kind="member", resolved_alias="bot"
        ),
    )
    # A server its ``tools`` does not reference is never loaded, so never started here.
    # Neither a server its ``tools`` does not reference nor one its own exclusions
    # withhold whole is loaded, so neither is started here.
    owned = {
        "tools": ["@gh-owned", "@excluded"],
        "excludedTools": ["@excluded/*"],
        "mcpServers": {"gh-owned": _STDIO, "unreferenced": _STDIO, "excluded": _STDIO},
    }
    monkeypatch.setattr(kit, "_owned_file", lambda member: (tmp_path / "bot.json", owned))
    assert auto_boot.kit_servers("dashboard:member-bot", "bot", "member") == {"gh-owned": _STDIO}


def test_the_session_kit_is_what_the_projection_mounts(monkeypatch: Any) -> None:
    import kiro_crew.acp.session_mcp as session_mcp
    from kiro_crew.agent_sdk import session_kit

    spec = {"mcpServers": {"gh": _STDIO, "switched-off": _STDIO, "unreferenced": _STDIO}}
    asked: list[Any] = []

    def projection(agent: str, **kw: Any) -> Any:
        asked.append((agent, kw))
        return SimpleNamespace(servers=[{"name": "gh"}, {"name": "kirocrew-core"}], agent_spec=spec)

    monkeypatch.setattr(session_mcp, "session_mcp_projection", projection)
    assert session_kit.session_kit_entries("bot", "/w", "dashboard:b") == {"gh": _STDIO}
    assert asked == [("bot", {"work_dir": "/w", "session_key": "dashboard:b"})]


@pytest.mark.parametrize(
    "tools, granted",
    [(["@gh"], True), (["@gh/list"], True), (["*"], True), ([], False), (None, False)],
)
def test_the_tools_allowlist_decides_a_mate_kit_server(tools: Any, granted: bool) -> None:
    from kiro_crew.agent_sdk.session_kit import tools_allowlist_grants

    assert tools_allowlist_grants({"tools": tools}, "gh") is granted


def test_a_long_session_key_still_gets_distinct_checkpoint_files(tmp_path: Path) -> None:
    sup = auto_boot.AutoEvents(SimpleNamespace(), {}, [], tmp_path)
    key = "dashboard:" + "x" * 300
    sub = auto_boot.Subscription("e", {})
    one = sup._shim(key, "gh-a", dict(_STDIO), sub)
    two = sup._shim(key, "gh-b", dict(_STDIO), sub)
    assert one.cursors.path != two.cursors.path


def test_the_log_is_never_opened_through_a_link(tmp_path: Path) -> None:
    from kiro_crew.channel_host import mcp_stdio

    target = tmp_path / "policy.json"
    target.write_text("{}", encoding="utf-8")
    link = tmp_path / "logs" / "s.log"
    link.parent.mkdir()
    link.symlink_to(target)
    with pytest.raises(OSError):
        mcp_stdio._open_log(link)
    assert target.read_text(encoding="utf-8") == "{}"
    fresh = mcp_stdio._open_log(tmp_path / "logs" / "ok.log")
    fresh.close()


@pytest.mark.asyncio
async def test_the_stderr_log_never_grows_past_its_cap(tmp_path: Path) -> None:
    from kiro_crew.channel_host import mcp_stdio

    stream = asyncio.StreamReader()
    for n in range(10):
        stream.feed_data(bytes([65 + n]) * 300)
    stream.feed_eof()
    path = tmp_path / "logs" / "s.log"
    await mcp_stdio._drain_stderr(stream, mcp_stdio._open_log(path), cap=1000)
    data = path.read_bytes()
    # Past the cap the file starts again from empty, so it ends with the newest lines.
    assert len(data) <= 1000 and data.endswith(b"J" * 300)


def test_an_entry_with_a_vault_reference_is_refused_not_resolved(monkeypatch: Any) -> None:
    from kiro_crew.channel_host import mcp_stdio
    from kiro_crew.mcp_gateway import secret_uri

    def never(*a: Any, **k: Any) -> Any:
        raise AssertionError("the shim never resolves a vault reference")

    monkeypatch.setattr(secret_uri, "resolve_secret_uris", never)
    with pytest.raises(ChannelServerError):
        mcp_stdio._entry_argv_env({"command": "/bin/sh", "env": {"T": "secret://gh"}})


def test_home_placeholders_expand_and_loader_keys_go_inside(monkeypatch: Any) -> None:
    from kiro_crew.channel_host import mcp_stdio

    monkeypatch.setenv("HOME", "/home/someone")
    entry = {
        "command": "/bin/sh",
        "args": ["${HOME}/srv.py"],
        "env": {"PYTHONPATH": "${HOME}/lib", "B": "2"},
    }
    argv, _launcher, own, inner = mcp_stdio._entry_argv_env(entry)
    assert argv[1] == "/home/someone/srv.py"
    assert inner == {"PYTHONPATH": "/home/someone/lib"} and own == {"B": "2"}


def test_a_mixed_case_path_declaration_finds_the_command(tmp_path: Path) -> None:
    from kiro_crew.channel_host import mcp_stdio

    # Windows finds a command only under a PATHEXT suffix.
    tool = tmp_path / ("srv-bin.bat" if os.name == "nt" else "srv-bin")
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    tool.chmod(0o755)
    entry = {"command": "srv-bin", "env": {"Path": str(tmp_path), "B": "2"}}
    argv, launcher, own, _inner = mcp_stdio._entry_argv_env(entry)
    assert os.path.normcase(argv[0]) == os.path.normcase(str(tool))
    assert str(tmp_path) in launcher["PATH"]
    assert "Path" not in own and own == {"B": "2"}


def test_a_relative_command_resolves_in_the_servers_directory(tmp_path: Path) -> None:
    from kiro_crew.channel_host import mcp_stdio

    # Windows finds a command only under a PATHEXT suffix.
    name = "srv.bat" if os.name == "nt" else "srv"
    tool = tmp_path / "tools" / name
    tool.parent.mkdir()
    tool.write_text("#!/bin/sh\n", encoding="utf-8")
    tool.chmod(0o755)
    command = os.path.join(".", "tools", "srv")
    argv, _launcher, _own, _inner = mcp_stdio._entry_argv_env({"command": command}, str(tmp_path))
    assert os.path.normcase(argv[0]) == os.path.normcase(str(tmp_path / "tools" / name))
    with pytest.raises(mcp_stdio.ChannelServerError, match="command not found"):
        mcp_stdio._entry_argv_env({"command": command}, str(tmp_path / "elsewhere"))


@pytest.mark.asyncio
async def test_the_probe_runs_the_server_in_the_given_directory() -> None:
    seen: list[Any] = []

    class _Cwd(_FakeServer):
        def __init__(self, entry: dict[str, Any], **kw: Any) -> None:
            seen.append(kw.get("cwd"))

    fake = type(
        "F", (_Cwd,), {"started": 0, "capabilities": _EVENTS_CAPS, "events": [], "fail": False}
    )
    await auto_detect.probe_server_events("x", _STDIO, cwd="/work/a", client=fake)
    await auto_detect.probe_server_events("x", _STDIO, cwd="/work/b", client=fake)
    assert seen == ["/work/a", "/work/b"]


def test_the_command_expands_home_placeholders(monkeypatch: Any, tmp_path: Path) -> None:
    from kiro_crew.channel_host import mcp_stdio

    monkeypatch.setenv("HOME", str(tmp_path))
    argv, _launcher, _own, _inner = mcp_stdio._entry_argv_env({"command": "${HOME}/bin/srv"})
    assert argv[0] == f"{tmp_path}/bin/srv"


@pytest.mark.asyncio
async def test_declared_env_survives_the_wrap(monkeypatch: Any) -> None:
    import kiro_crew.sandbox_spawn as sandbox_spawn
    from kiro_crew.channel_host import mcp_stdio

    wrapped: dict[str, Any] = {}

    async def wrap(argv: Any, **kw: Any) -> Any:
        wrapped.update(kw)
        # The wrap drops what the server did not declare.
        return list(argv), {k: v for k, v in kw["env"].items() if k != "AWS_REGION"}, None

    monkeypatch.setattr(sandbox_spawn, "sandboxed_spawn_argv_async", wrap)
    monkeypatch.setenv("AWS_REGION", "gateway-own")
    seen: dict[str, Any] = {}

    async def spawn(*argv: Any, **kw: Any) -> Any:
        seen.update(kw["env"])
        # Discarded, so a server that logs each poll grows no file.
        assert kw["stderr"] is asyncio.subprocess.DEVNULL
        raise OSError("not starting anything in a test")

    import kiro_crew.sandbox_rlimit as sandbox_rlimit

    monkeypatch.setattr(sandbox_rlimit, "create_subprocess_limited", spawn)
    entry = {"command": "/bin/sh", "env": {"AWS_REGION": "declared"}}
    with pytest.raises(OSError):
        await mcp_stdio.McpStdioClient(entry)._spawn()
    assert seen["AWS_REGION"] == "declared"
    # A third-party server: the gateway's secrets masked, never judged kiro-cli by name.
    from kiro_crew.sandbox_tiers import app_backend_secret_mask_targets

    assert wrapped["extra_hidden_dirs"] == app_backend_secret_mask_targets()
    assert wrapped["_prepare"].keywords == {"is_kiro_cli": False}
    assert wrapped["mode"] == mcp_stdio._spawn_tier()


@pytest.mark.parametrize(
    "configured, tier",
    [
        ("off", "standard"),
        ("auto", "standard"),
        ("standard", "standard"),
        ("strict", "strict"),
        ("cc", "cc"),
    ],
)
def test_the_server_runs_at_the_operators_tier_never_looser_than_standard(
    monkeypatch: Any, configured: str, tier: str
) -> None:
    import kiro_crew.sandbox as sandbox
    from kiro_crew.channel_host import mcp_stdio

    monkeypatch.setattr(sandbox, "configured_sandbox_mode", lambda: configured)
    monkeypatch.setattr(sandbox, "effective_sandbox_mode", lambda mode: mode)
    assert mcp_stdio._spawn_tier() == tier


def test_a_declared_credential_the_launcher_scrubs_is_refused() -> None:
    from kiro_crew.channel_host import mcp_stdio

    entry = {"command": "/bin/sh", "env": {"AWS_SECRET_ACCESS_KEY": "declared"}}
    with pytest.raises(mcp_stdio.ChannelServerError, match="credential"):
        mcp_stdio._entry_argv_env(entry)


def test_the_work_dir_is_the_slots_workspace_first(tmp_path: Path) -> None:
    slot = SimpleNamespace(agent="a", agent_kind="", project=str(tmp_path))
    _agent, _kind, project = auto_boot._slot_agent(slot)
    assert auto_boot._work_dir("dashboard:bot", project) == str(tmp_path)
    assert auto_boot._work_dir("dashboard:bot", "") != str(tmp_path)


@pytest.mark.asyncio
async def test_any_probe_error_is_a_cached_failure() -> None:
    class _Boom(_FakeServer):
        async def __aenter__(self) -> "_Boom":
            raise ValueError("unexpected")

    got = await auto_detect.probe_server_events("x", _STDIO, client=_Boom)
    assert got.events is False and got.at > 0


def test_each_subscription_has_its_own_checkpoint_file(tmp_path: Path) -> None:
    sup = auto_boot.AutoEvents(SimpleNamespace(), {}, [], tmp_path)
    one = sup._shim("dashboard:bot", "gh", dict(_STDIO), auto_boot.Subscription("e", {}))
    two = sup._shim("dashboard:bot", "gh", dict(_STDIO), auto_boot.Subscription("e", {"t": 1}))
    assert one.cursors.path != two.cursors.path


def test_status_reports_the_mcp_events_switch_at_start(monkeypatch: Any) -> None:
    from kiro_crew.dashboard import handlers_system

    monkeypatch.setattr(auto_boot, "started_with_preview", True)
    assert handlers_system._mcp_events_at_start() is True


# -- the preview prerequisite: mcp_events, slack_v2 and another dependent -----------

#: Stands in for ``bot_messaging``, which requires ``mcp_events`` too.
STUB = "stub_dependent"


@pytest.fixture
def _with_stub(monkeypatch: Any) -> None:
    # In place: the facade and its owner hold the one dict.
    monkeypatch.setitem(sections_dashboard.FEATURE_PREVIEW_REQUIRES, STUB, ("mcp_events",))


def _cfg(**previews: bool) -> KiroCrewConfig:
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = dict(previews)
    return cfg


def test_slack_v2_declares_mcp_events() -> None:
    assert sections_dashboard.FEATURE_PREVIEW_REQUIRES["slack_v2"] == ("mcp_events",)
    for name, needs in sections_dashboard.FEATURE_PREVIEW_REQUIRES.items():
        assert name in sections_dashboard.FEATURE_PREVIEW_FLAGS
        assert set(needs) <= set(sections_dashboard.FEATURE_PREVIEW_FLAGS)


@pytest.mark.usefixtures("_with_stub")
@pytest.mark.parametrize("base, slack, stub", list(itertools.product([True, False], repeat=3)))
def test_dependent_previews_run_only_with_the_base_and_keep_their_saved_value(
    base: bool, slack: bool, stub: bool
) -> None:
    saved = {"mcp_events": base, "slack_v2": slack, STUB: stub}
    cfg = _cfg(**saved)
    assert edition_locks.preview_on("mcp_events", cfg) is base
    assert edition_locks.preview_on("slack_v2", cfg) is (slack and base)
    assert edition_locks.preview_on(STUB, cfg) is (stub and base)
    assert edition_locks.preview_missing("slack_v2", cfg) == (() if base else ("mcp_events",))
    # Nothing is turned on or off for the person: the stored switches are as saved.
    assert cfg.dashboard.feature_previews == saved


@pytest.mark.asyncio
async def test_slack_v2_without_mcp_events_starts_nothing_and_says_so(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cfg = _cfg(slack_v2=True, mcp_events=False)
    cfg.channel_servers.servers = {
        "slack": {"command": ["/usr/bin/true"], "bots": {"b": {"session": "dashboard:x"}}}
    }
    asked: list[str] = []
    orch = SimpleNamespace(_cfg=cfg, _channel_host_task=None, _auto_events_task=None)
    with caplog.at_level("INFO", logger="kiro_crew.channel_host"):
        await boot.start_channel_host(orch, lambda member: asked.append(member) or True)
        await auto_boot.start_auto_events(orch)
    assert orch._channel_host_task is None and orch._auto_events_task is None and asked == []
    lines = [r.getMessage() for r in caplog.records if "needs mcp_events" in r.getMessage()]
    assert lines == ["feature preview slack_v2 is on but needs mcp_events; not started"]
    assert boot.preview_at_start() is False
    assert cfg.dashboard.feature_previews == {"slack_v2": True, "mcp_events": False}


@pytest.mark.asyncio
async def test_mcp_events_alone_runs_the_auto_shim(monkeypatch: Any) -> None:
    orch = SimpleNamespace(_cfg=_cfg(mcp_events=True), _auto_events_task=None, dashboard_state=None)
    from kiro_crew import pre_exec_stops

    await auto_boot.start_auto_events(orch)
    task = orch._auto_events_task
    assert task is not None
    # An in-place restart stops it too: its server copies must not outlive the exec.
    assert auto_boot.PRE_EXEC_NAME in pre_exec_stops._stops
    await pre_exec_stops._stops[auto_boot.PRE_EXEC_NAME]()
    assert task.done() and auto_boot.PRE_EXEC_NAME not in pre_exec_stops._stops
    await auto_boot.stop_auto_events(orch)


# -- the stdio client against a real child process ---------------------------------

_FAKE_SERVER = r"""
import json, sys

legacy = sys.argv[1] == "legacy"


def say(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    message = json.loads(line)
    method, mid = message.get("method"), message.get("id")
    if mid is None:
        continue  # a notification
    if method == "server/discover" and legacy:
        say({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "no"}})
    elif method in ("server/discover", "initialize"):
        print("a stray line", flush=True)
        say({"jsonrpc": "2.0", "id": 900, "method": "roots/list"})
        say({"jsonrpc": "2.0", "id": mid, "result": {"capabilities": {"events": {}}}})
    elif method == "events/poll":
        say({"jsonrpc": "2.0", "id": mid, "result": {"events": [], "params": message["params"]}})
    elif method == "exit":
        sys.exit(0)
    else:
        say({"jsonrpc": "2.0", "id": mid, "error": {"code": -1, "message": "bad"}})
"""


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["modern", "legacy"])
async def test_the_stdio_client_speaks_both_handshakes(
    monkeypatch: Any, tmp_path: Path, mode: str
) -> None:
    import sys

    import kiro_crew.sandbox_rlimit as sandbox_rlimit
    import kiro_crew.sandbox_spawn as sandbox_spawn
    from kiro_crew.channel_host import mcp_stdio
    from kiro_crew.testing.wait import default_timeout

    async def wrap(argv: Any, **kw: Any) -> Any:
        return list(argv), dict(kw["env"]), None

    async def spawn(*argv: Any, profile: str = "", **kw: Any) -> Any:
        return await asyncio.create_subprocess_exec(*argv, **kw)

    monkeypatch.setattr(sandbox_spawn, "sandboxed_spawn_argv_async", wrap)
    monkeypatch.setattr(sandbox_rlimit, "create_subprocess_limited", spawn)
    script = tmp_path / "server.py"
    script.write_text(_FAKE_SERVER, encoding="utf-8")
    entry = {"command": sys.executable, "args": [str(script), mode]}
    client = mcp_stdio.McpStdioClient(entry, stderr_path=tmp_path / "logs" / "s.log")
    async with client as live:
        assert live.modern is (mode == "modern")
        assert live.capabilities == {"events": {}}
        got = await live.request("events/poll", {"name": "n"})
        assert got["params"]["name"] == "n"
        assert ("_meta" in got["params"]) is (mode == "modern")
        with pytest.raises(mcp_stdio.ChannelServerError, match="bad"):
            await live.request("other", {})
        with pytest.raises(mcp_stdio.ChannelServerError, match="server exited"):
            await live.request("exit", {}, timeout=default_timeout())
    assert client._proc is None
    with pytest.raises(mcp_stdio.ChannelServerError, match="server exited"):
        await client.request("events/poll", {})


# -- governance, work dir, one key per Bot, checkpoints ------------------------------


def _deny_mcp(*refs: str) -> None:
    _set_policy({"mcp": {"mode": "deny", "deny": list(refs)}})


def _set_policy(scopes: dict[str, Any]) -> None:
    import dataclasses

    from kiro_crew.platform import governance as gov
    from kiro_crew.platform import set_context
    from kiro_crew.platform.bootstrap import build_default_context
    from kiro_crew.platform.profile import PROFILE_STANDALONE

    ceiling = gov.parse_policy({"version": 1, "boot": {}, **scopes})
    ctx = build_default_context(KiroCrewConfig(), profile=PROFILE_STANDALONE)
    set_context(dataclasses.replace(ctx, governance=ceiling))


@pytest.fixture
def _restore_context() -> Any:
    from kiro_crew.platform import reset_context

    yield
    reset_context()


def test_the_mcp_ceiling_decides_a_server(_restore_context: Any) -> None:
    assert auto_boot.mcp_server_permitted("dashboard:bot", "ghbot", "gh") is True
    _deny_mcp("@gh")
    assert auto_boot.mcp_server_permitted("dashboard:bot", "ghbot", "gh") is False
    assert auto_boot.mcp_server_permitted("dashboard:bot", "ghbot", "other") is True


def test_the_mcp_servers_ceiling_decides_a_server_by_what_it_runs(
    monkeypatch: Any, _restore_context: Any
) -> None:
    import kiro_crew.sel as sel_module
    from kiro_crew import mcp_server_policy

    entries = {
        "gh": {"command": "npx", "args": ["-y", "gh-events@1.2.3"]},
        "own": {"url": "https://mcp.example.com/mcp"},
    }
    monkeypatch.setattr(
        mcp_server_policy, "_entry_behind", lambda server, agent: (server, entries[server])
    )
    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        sel_module,
        "sel",
        lambda: SimpleNamespace(log_governance_decision=lambda **kw: rows.append(kw)),
    )
    _set_policy({"mcp_servers": {"mode": "allow", "allow": ["https://mcp.example.com/*"]}})
    assert auto_boot.mcp_server_permitted("dashboard:bot", "ghbot", "own") is True
    assert auto_boot.mcp_server_permitted("dashboard:bot", "ghbot", "gh") is False
    assert auto_boot.mcp_server_permitted("dashboard:bot", "ghbot", "gh", audit=True) is False
    refused = [row for row in rows if row["scope"] == "mcp_servers"]
    assert [(row["session_key"], row["tool_name"], row["outcome"]) for row in refused] == [
        ("dashboard:bot", "auto_events_shim", "denied")
    ]


def test_an_unreadable_mcp_ceiling_permits_nothing(monkeypatch: Any) -> None:
    import kiro_crew.platform.governance_profiles as governance_profiles

    def broken(*a: Any, **k: Any) -> Any:
        raise RuntimeError("policy store down")

    monkeypatch.setattr(governance_profiles, "governance_permits", broken)
    assert auto_boot.mcp_server_permitted("dashboard:bot", "ghbot", "gh") is False


def _supervisor(monkeypatch: Any, tmp_path: Path, slots: dict[str, Any] | None = None) -> Any:
    class _Shim:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        async def run(self) -> None:
            await asyncio.Event().wait()

    monkeypatch.setattr(shim, "SpecEventsShim", _Shim)
    monkeypatch.setattr(
        auto_detect,
        "session_harness_events",
        lambda state, key: auto_detect.HarnessEvents(False, ""),
    )
    monkeypatch.setattr(
        auto_boot, "kit_servers", lambda key, agent, kind, wd=None, project="": {"gh": dict(_STDIO)}
    )
    monkeypatch.setattr(auto_boot, "_work_dir", lambda key, project="": str(tmp_path))

    async def probe(name: str, e: dict[str, Any], **kw: Any) -> auto_detect.ServerEvents:
        return auto_detect.ServerEvents(True, ("github.changed",), "")

    monkeypatch.setattr(auto_detect, "probe_server_events", probe)
    orch = SimpleNamespace(dashboard_state=SimpleNamespace(_slots=slots or _open_bot()))
    subs = {"gh": [{"name": "github.changed", "arguments": {}}]}
    return auto_boot.AutoEvents(orch, subs, ["dashboard:bot"], tmp_path)


async def _drop(sup: Any) -> None:
    for task in sup.tasks.values():
        task.cancel()
    await asyncio.gather(*sup.tasks.values(), return_exceptions=True)


@pytest.mark.asyncio
async def test_a_denied_server_gets_no_shim_and_a_later_deny_stops_it(
    monkeypatch: Any, tmp_path: Path
) -> None:
    allowed = {"gh": True}
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda key, agent, s, **k: allowed[s])
    sup = _supervisor(monkeypatch, tmp_path)
    await sup.reconcile()
    assert len(sup.tasks) == 1
    running = next(iter(sup.tasks.values()))
    allowed["gh"] = False
    await sup.reconcile()
    assert sup.tasks == {} and running.cancelled()
    await sup.reconcile()
    assert sup.tasks == {}


@pytest.mark.asyncio
async def test_a_missing_work_dir_starts_nothing(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    sup = _supervisor(monkeypatch, tmp_path)
    monkeypatch.setattr(auto_boot, "_work_dir", lambda key, project="": str(tmp_path / "gone"))
    await sup.reconcile()
    assert sup.tasks == {}


def test_the_fallback_work_dir_is_made_before_the_probe(monkeypatch: Any, tmp_path: Path) -> None:
    import kiro_crew.config.loader as loader

    monkeypatch.setattr(loader, "_session_work_dir", lambda key: tmp_path / "ws" / "bot")
    assert auto_boot._work_dir("dashboard:bot") == str(tmp_path / "ws" / "bot")
    assert (tmp_path / "ws" / "bot").is_dir()


@pytest.mark.asyncio
async def test_one_bot_under_two_keys_gets_one_shim(monkeypatch: Any, tmp_path: Path) -> None:
    import kiro_crew.members as members
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key

    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    slot = SimpleNamespace(key="bot", agent="ghbot", agent_kind="", project="")
    monkeypatch.setattr(members, "is_member_session_key", lambda key: True)
    sup = _supervisor(monkeypatch, tmp_path, {"bot": slot})
    # Configured as the bare slot key and as its effective key, open in the dashboard.
    sup.sessions = ["bot", effective_session_key(slot)]
    keys = list(auto_boot.bot_sessions(sup.orch.dashboard_state, sup.sessions))
    assert keys == [effective_session_key(slot)]
    await sup.reconcile()
    assert len(sup.tasks) == 1
    await _drop(sup)


def test_a_changed_launch_entry_gets_its_own_checkpoint(tmp_path: Path) -> None:
    sup = auto_boot.AutoEvents(SimpleNamespace(), {}, [], tmp_path)
    sub = auto_boot.Subscription("github.changed", {})
    one = sup._shim("dashboard:bot", "gh", dict(_STDIO), sub)
    two = sup._shim("dashboard:bot", "gh", {**_STDIO, "args": ["--store", "other"]}, sub)
    three = sup._shim("dashboard:bot", "gh", dict(_STDIO), sub)
    assert one.cursors.path != two.cursors.path
    assert one.cursors.path == three.cursors.path


def test_a_configured_session_with_no_open_slot_gets_no_shim() -> None:
    # Waking a Bot that is not open is not this path's: its agent, workspace and
    # checkpoint identity are the open slot's.
    state = SimpleNamespace(_slots={})
    assert auto_boot.bot_sessions(state, ["dashboard:dormant"]) == {}


@pytest.mark.asyncio
async def test_a_failed_checkpoint_write_keeps_the_old_cursor(tmp_path: Path) -> None:
    store = shim.CursorStore(tmp_path / "c.json", pattern=shim.SPEC_CURSOR, default="")
    fails = [True]
    real = store.save

    def save(bot: str, cursor: str) -> None:
        if fails[0]:
            raise OSError("disk full")
        real(bot, cursor)

    store.save = save  # type: ignore[method-assign]
    took: list[str] = []

    async def take(event: dict[str, Any]) -> bool:
        took.append(event["eventId"])
        return True

    spec = shim.SpecEventsShim("gh", "b", lambda: None, "github.changed", {}, store, take)
    page = {"events": [_event(1)], "cursor": "c-1"}
    with pytest.raises(OSError):
        await spec._take(page)
    assert spec.cursor == "" and took == ["e1"]
    # The page is held with nothing left to deliver, so the next try saves the cursor
    # again instead of polling the old one (which would replay a long page).
    held = await spec._poll(None, "github.changed", spec.cursor)
    assert held["events"] == [] and held["cursor"] == "c-1"
    fails[0] = False
    assert await spec._take(held) is True
    assert spec._held is None
    assert spec.cursor == "c-1" and took == ["e1"]
    assert store.load("b") == "c-1"


@pytest.mark.asyncio
async def test_stderr_is_drained_after_the_log_breaks(tmp_path: Path) -> None:
    from kiro_crew.channel_host import mcp_stdio

    class _Broken:
        def seek(self, *a: Any) -> None:
            pass

        def tell(self) -> int:
            return 0

        def write(self, chunk: bytes) -> None:
            raise OSError("disk quota")

        def flush(self) -> None:
            pass

        def close(self) -> None:
            pass

    stream = asyncio.StreamReader()
    for _ in range(5):
        stream.feed_data(b"x" * 100)
    stream.feed_eof()
    await mcp_stdio._drain_stderr(stream, _Broken(), cap=1000)
    # Read to the end: a pipe nobody reads would block the server.
    assert stream.at_eof()


@pytest.mark.asyncio
async def test_an_answered_probe_is_asked_again_after_its_ttl(monkeypatch: Any) -> None:
    calls: list[str] = []

    class _Once(_FakeServer):
        async def __aenter__(self) -> "_Once":
            calls.append("probe")
            return await super().__aenter__()

    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, auto_detect)
    await auto_detect.probe_server_events("x", _STDIO, client=_Once)
    await auto_detect.probe_server_events("x", _STDIO, client=_Once)
    assert calls == ["probe"]
    clock.advance(auto_detect.PROBE_SUCCESS_TTL_SECS + 1)
    await auto_detect.probe_server_events("x", _STDIO, client=_Once)
    assert calls == ["probe", "probe"]


@pytest.mark.asyncio
async def test_each_new_or_changed_permission_is_audited(monkeypatch: Any, tmp_path: Path) -> None:
    allowed = {"gh": True}
    audited: list[bool] = []

    def permitted(key: str, agent: str, server: str, *, audit: bool = False, app: str = "") -> bool:
        if audit:
            audited.append(allowed[server])
        return allowed[server]

    monkeypatch.setattr(auto_boot, "mcp_server_permitted", permitted)
    sup = _supervisor(monkeypatch, tmp_path)
    await sup.reconcile()
    await sup.reconcile()
    allowed["gh"] = False
    await sup.reconcile()
    assert audited == [True, False]
    await _drop(sup)


@pytest.mark.asyncio
async def test_a_rebound_chat_gets_its_own_first_audit(monkeypatch: Any, tmp_path: Path) -> None:
    audited: list[tuple[str, str]] = []

    def permitted(key: str, agent: str, server: str, *, audit: bool = False, app: str = "") -> bool:
        if audit:
            audited.append((agent, app))
        return True

    monkeypatch.setattr(auto_boot, "mcp_server_permitted", permitted)
    sup = auto_boot.AutoEvents(SimpleNamespace(dashboard_state=None), {}, [], tmp_path)
    assert await sup._permitted_now("dashboard:bot", "a", "gh")
    assert await sup._permitted_now("dashboard:bot", "a", "gh")
    assert await sup._permitted_now("dashboard:bot", "b", "gh")
    assert await sup._permitted_now("dashboard:bot", "b", "gh", "my-app")
    assert audited == [("a", ""), ("b", ""), ("b", "my-app")]
    # Back to the first binding: the trail's latest record must be this answer.
    assert await sup._permitted_now("dashboard:bot", "a", "gh")
    assert audited[-1] == ("a", "")


def test_the_permission_check_writes_its_sel_record(monkeypatch: Any) -> None:
    import kiro_crew.platform.governance_profiles as governance_profiles

    asked: list[dict[str, Any]] = []

    def vet(scope: str, item: str, **kw: Any) -> Any:
        asked.append({"scope": scope, "item": item, **kw})
        return SimpleNamespace(permitted=False)

    monkeypatch.setattr(governance_profiles, "vet_and_audit", vet)
    assert auto_boot.mcp_server_permitted("dashboard:bot", "ghbot", "gh", audit=True) is False
    assert asked[0]["scope"] == "mcp" and asked[0]["item"] == "@gh"
    assert asked[0]["fail_closed"] is True and asked[0]["tool_name"] == "auto_events_shim"


def test_the_sel_record_names_the_app_whose_profile_decided(monkeypatch: Any) -> None:
    import kiro_crew.platform.governance_profiles as governance_profiles
    import kiro_crew.sel as sel_module

    rows: list[dict[str, Any]] = []
    monkeypatch.setattr(
        governance_profiles,
        "governance_permits",
        lambda *a, **k: SimpleNamespace(permitted=True, rule="", layer="", reason=""),
    )
    monkeypatch.setattr(
        sel_module,
        "sel",
        lambda: SimpleNamespace(log_governance_decision=lambda **kw: rows.append(kw)),
    )
    assert auto_boot.mcp_server_permitted("dashboard:bot", "a", "gh", audit=True, app="my-app")
    assert auto_boot.mcp_server_permitted("dashboard:bot", "a", "gh", audit=True)
    assert rows[0]["app"] == "my-app" and rows[1]["app"] == ""


def test_a_governance_row_carries_its_app_in_metadata(monkeypatch: Any) -> None:
    import kiro_crew.sel as sel_module

    events: list[Any] = []
    log = sel_module.SecurityEventLog.__new__(sel_module.SecurityEventLog)
    monkeypatch.setattr(
        log, "log", lambda event, critical=False: events.append(event), raising=False
    )
    kw = {"session_key": "dashboard:bot", "tool_name": "t", "outcome": "allowed"}
    sel_module.SecurityEventLog.log_governance_decision(log, redact=lambda s: s, app="x", **kw)
    sel_module.SecurityEventLog.log_governance_decision(log, redact=lambda s: s, **kw)
    assert events[0].metadata["app"] == "x" and "app" not in events[1].metadata


@pytest.mark.asyncio
async def test_a_failed_probe_keeps_a_running_shim(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    sup = _supervisor(monkeypatch, tmp_path)
    await sup.reconcile()
    running = dict(sup.tasks)
    assert len(running) == 1

    async def failing(name: str, e: dict[str, Any], **kw: Any) -> auto_detect.ServerEvents:
        return auto_detect.ServerEvents(False, (), f"{auto_detect.PROBE_FAILED} (TimeoutError)")

    monkeypatch.setattr(auto_detect, "probe_server_events", failing)
    await sup.reconcile()
    assert sup.tasks == running and not next(iter(running.values())).done()

    # A confirmed answer without events does stop it.
    async def none(name: str, e: dict[str, Any], **kw: Any) -> auto_detect.ServerEvents:
        return auto_detect.ServerEvents(False, (), "no events extension")

    monkeypatch.setattr(auto_detect, "probe_server_events", none)
    await sup.reconcile()
    assert sup.tasks == {}


@pytest.mark.asyncio
async def test_a_push_only_event_is_not_offered_to_the_polling_shim() -> None:
    caps = {"extensions": {"io.modelcontextprotocol/events": {}}}
    events = [
        {"name": "polled"},
        {"name": "both", "delivery": ["poll", "push"]},
        {"name": "pushed", "delivery": ["push"]},
    ]
    got = await auto_detect.probe_server_events("x", _STDIO, client=_fake(caps, events))
    assert got.events is True and got.names == ("polled", "both")


def test_a_long_opaque_cursor_is_a_cursor() -> None:
    assert shim.SPEC_CURSOR.fullmatch("c" * 600)
    assert shim.SPEC_CURSOR.fullmatch("c" * 4096)
    assert not shim.SPEC_CURSOR.fullmatch("c" * 4097)


@pytest.mark.asyncio
async def test_has_more_with_a_cursor_that_does_not_move_waits(tmp_path: Path) -> None:
    store = shim.CursorStore(tmp_path / "c.json", pattern=shim.SPEC_CURSOR, default="")

    async def take(event: dict[str, Any]) -> bool:
        return True

    spec = shim.SpecEventsShim("gh", "b", lambda: None, "github.changed", {}, store, take)

    class _Client:
        def __init__(self, cursor: str) -> None:
            self.cursor = cursor

        async def request(self, method: str, params: dict[str, Any], timeout: float) -> Any:
            return {"events": [], "cursor": self.cursor, "hasMore": True}

    await spec._poll(_Client("c-2"), "github.changed", "c-1")
    assert spec._wait == 0.0
    spec._wait = 0.0
    await spec._poll(_Client("c-1"), "github.changed", "c-1")
    assert spec._wait == shim.SPEC_POLL_MIN_SECS


def test_probe_answers_are_bounded(monkeypatch: Any) -> None:
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, auto_detect)
    monkeypatch.setattr(auto_detect, "PROBE_CACHE_MAX", 3)
    for n in range(5):
        auto_detect._remember(
            f"k{n}", auto_detect.ServerEvents(True, ("e",), "x", at=clock.monotonic())
        )
    assert list(auto_detect._CACHE) == ["k2", "k3", "k4"]
    clock.advance(auto_detect.PROBE_SUCCESS_TTL_SECS + 1)
    auto_detect._remember(
        "fresh", auto_detect.ServerEvents(True, ("e",), "x", at=clock.monotonic())
    )
    assert list(auto_detect._CACHE) == ["fresh"]


@pytest.mark.asyncio
async def test_a_denied_server_stops_before_the_next_probe(
    monkeypatch: Any, tmp_path: Path
) -> None:
    allowed = {"gh": True, "other": True}
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda key, agent, s, **k: allowed[s])
    sup = _supervisor(monkeypatch, tmp_path)
    monkeypatch.setattr(
        auto_boot,
        "kit_servers",
        lambda key, agent, kind, wd=None, project="": {
            "gh": dict(_STDIO),
            "other": {**_STDIO, "args": ["-o"]},
        },
    )
    sup.subscriptions["other"] = sup.subscriptions["gh"]
    await sup.reconcile()
    gh = [t for k, t in sup.tasks.items() if k[1] == "gh"]
    assert len(gh) == 1
    seen: list[bool] = []

    async def probe(name: str, e: dict[str, Any], **kw: Any) -> auto_detect.ServerEvents:
        # The gh shim is already stopped when the next server is probed.
        seen.append(gh[0].done())
        return auto_detect.ServerEvents(True, ("github.changed",), "")

    monkeypatch.setattr(auto_detect, "probe_server_events", probe)
    allowed["gh"] = False
    await sup.reconcile()
    assert seen == [True]
    await _drop(sup)


@pytest.mark.asyncio
async def test_a_revoked_shim_stops_before_any_probe(monkeypatch: Any, tmp_path: Path) -> None:
    allowed = {"gh": True, "first": True}
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda key, agent, s, **k: allowed[s])
    sup = _supervisor(monkeypatch, tmp_path)
    await sup.reconcile()
    gh = list(sup.tasks.values())
    # A server probed before gh in the kit order, whose handshake the pass awaits.
    monkeypatch.setattr(
        auto_boot,
        "kit_servers",
        lambda key, agent, kind, wd=None, project="": {
            "first": {**_STDIO, "args": ["-f"]},
            "gh": dict(_STDIO),
        },
    )
    sup.subscriptions["first"] = sup.subscriptions["gh"]
    seen: list[bool] = []

    async def probe(name: str, e: dict[str, Any], **kw: Any) -> auto_detect.ServerEvents:
        seen.append(gh[0].done())
        return auto_detect.ServerEvents(True, ("github.changed",), "")

    monkeypatch.setattr(auto_detect, "probe_server_events", probe)
    allowed["gh"] = False
    await sup.reconcile()
    assert seen == [True]
    await _drop(sup)


@pytest.mark.asyncio
async def test_an_invalid_next_cursor_is_not_progress(tmp_path: Path) -> None:
    store = shim.CursorStore(tmp_path / "c.json", pattern=shim.SPEC_CURSOR, default="")

    async def take(event: dict[str, Any]) -> bool:
        return True

    spec = shim.SpecEventsShim("gh", "b", lambda: None, "github.changed", {}, store, take)

    class _Client:
        async def request(self, method: str, params: dict[str, Any], timeout: float) -> Any:
            return {"events": [], "cursor": "bad\ncursor", "hasMore": True}

    await spec._poll(_Client(), "github.changed", "c-1")
    assert spec._wait == shim.SPEC_POLL_MIN_SECS


@pytest.mark.asyncio
async def test_the_request_deadline_covers_the_write() -> None:
    from kiro_crew.channel_host import mcp_stdio

    client = mcp_stdio.McpStdioClient(dict(_STDIO))
    stuck = asyncio.Event()

    async def send(message: dict[str, Any]) -> None:
        await stuck.wait()  # a server that stopped reading its stdin

    client._send = send  # type: ignore[method-assign]
    with pytest.raises(mcp_stdio.ChannelServerError, match="timed out"):
        await client._request("events/poll", {}, 0.05)


@pytest.mark.asyncio
async def test_the_audited_answer_is_the_one_acted_on(monkeypatch: Any, tmp_path: Path) -> None:
    # The ceiling denies between the plain read and the audited one.
    def permitted(key: str, agent: str, server: str, *, audit: bool = False, app: str = "") -> bool:
        return not audit

    monkeypatch.setattr(auto_boot, "mcp_server_permitted", permitted)
    sup = _supervisor(monkeypatch, tmp_path)
    await sup.reconcile()
    assert sup.tasks == {}


@pytest.mark.asyncio
async def test_each_event_asks_the_ceiling_before_it_wakes_the_bot(
    monkeypatch: Any, tmp_path: Path
) -> None:
    woke: list[str] = []

    async def wake(
        get_state: Any, key: str, text: str, admit: Any = None, *, hold_under_grants: bool
    ) -> bool:
        # An event's wake still waits while the chat is under YOLO or trusts all tools.
        assert hold_under_grants is True
        st = get_state()
        slot = (getattr(st, "_slots", None) or {}).get("bot") if st else None
        if admit is not None and slot is not None and not admit(slot):
            return False
        woke.append(text)
        return True

    allowed = [True]
    monkeypatch.setattr(deliver, "deliver_to_session", wake)
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: allowed[0])
    state = SimpleNamespace(_slots=_open_bot())
    sup = auto_boot.AutoEvents(SimpleNamespace(dashboard_state=state), {}, ["bot"], tmp_path)
    take = sup._shim("dashboard:bot", "gh", dict(_STDIO), auto_boot.Subscription("e", {})).deliver
    assert await take(_event(1)) is True
    allowed[0] = False
    # Held, not delivered: the next pass stops the shim.
    assert await take(_event(2)) is False and len(woke) == 1


@pytest.mark.asyncio
async def test_a_deny_during_the_pass_starts_no_shim(monkeypatch: Any, tmp_path: Path) -> None:
    asked: list[int] = []

    def permitted(*a: Any, **k: Any) -> bool:
        asked.append(1)
        # Permitted while the pass looks at the server, denied by the time it starts.
        return len(asked) <= 2

    monkeypatch.setattr(auto_boot, "mcp_server_permitted", permitted)
    sup = _supervisor(monkeypatch, tmp_path)
    await sup.reconcile()
    assert sup.tasks == {}


@pytest.mark.asyncio
async def test_a_work_dir_that_cannot_be_made_starts_nothing(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    sup = _supervisor(monkeypatch, tmp_path)
    monkeypatch.setattr(auto_boot, "_work_dir", lambda key, project="": None)
    await sup.reconcile()
    assert sup.tasks == {}


@pytest.mark.asyncio
async def test_a_servers_event_list_is_bounded() -> None:
    long = "x" * (auto_detect.EVENT_NAME_MAX_CHARS + 1)
    events = [{"name": f"e{n}"} for n in range(auto_detect.EVENT_NAMES_MAX + 10)]
    events.insert(0, {"name": long})
    got = await auto_detect.probe_server_events("x", _STDIO, client=_fake(_EVENTS_CAPS, events))
    assert len(got.names) == auto_detect.EVENT_NAMES_MAX and long not in got.names


@pytest.mark.asyncio
async def test_an_agent_switch_replaces_the_shim_and_holds_events_meanwhile(
    monkeypatch: Any, tmp_path: Path
) -> None:
    woke: list[str] = []

    async def wake(get_state: Any, key: str, text: str, admit: Any = None, **_kw: Any) -> bool:
        st = get_state()
        slot = (getattr(st, "_slots", None) or {}).get("bot") if st else None
        if admit is not None and slot is not None and not admit(slot):
            return False
        woke.append(text)
        return True

    monkeypatch.setattr(deliver, "deliver_to_session", wake)
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    real = shim.SpecEventsShim
    sup = _supervisor(monkeypatch, tmp_path)
    await sup.reconcile()
    first = set(sup.tasks)
    assert len(first) == 1
    slot = sup.orch.dashboard_state._slots["bot"]
    fake = shim.SpecEventsShim
    monkeypatch.setattr(shim, "SpecEventsShim", real)
    take = sup._shim(
        "dashboard:bot", "gh", dict(_STDIO), auto_boot.Subscription("e", {}), agent=""
    ).deliver
    monkeypatch.setattr(shim, "SpecEventsShim", fake)
    # Rebound to another agent: an event before the next pass is held, not delivered.
    slot.agent = "other-agent"
    assert await take(_event(1)) is False and woke == []
    await sup.reconcile()
    assert len(sup.tasks) == 1 and not first & set(sup.tasks)
    await _drop(sup)


@pytest.mark.asyncio
async def test_a_subscribed_name_survives_the_bound_and_a_cut_is_counted() -> None:
    events = [{"name": f"e{n}"} for n in range(auto_detect.EVENT_NAMES_MAX + 10)]
    events.append({"name": "wanted"})
    got = await auto_detect.probe_server_events(
        "x", _STDIO, client=_fake(_EVENTS_CAPS, events), keep=frozenset({"wanted"})
    )
    assert "wanted" in got.names and len(got.names) == auto_detect.EVENT_NAMES_MAX
    assert got.dropped == 11


@pytest.mark.skipif(os.name == "nt", reason="FIFOs are POSIX")
def test_a_fifo_at_the_log_path_never_blocks_the_open(tmp_path: Path) -> None:
    from kiro_crew.channel_host import mcp_stdio

    fifo = tmp_path / "logs" / "s.log"
    fifo.parent.mkdir()
    os.mkfifo(fifo)
    with pytest.raises((OSError, mcp_stdio.ChannelServerError)):
        mcp_stdio._open_log(fifo)


def test_the_mcp_check_carries_the_chats_app(monkeypatch: Any) -> None:
    import kiro_crew.platform.governance_profiles as governance_profiles

    asked: list[dict[str, Any]] = []

    def record(scope: str, item: str, **kw: Any) -> Any:
        asked.append(kw)
        return SimpleNamespace(permitted=True)

    monkeypatch.setattr(governance_profiles, "governance_permits", record)
    monkeypatch.setattr(governance_profiles, "vet_and_audit", record)
    assert auto_boot.mcp_server_permitted("dashboard:bot", "a", "gh", app="my-app")
    assert auto_boot.mcp_server_permitted("dashboard:bot", "a", "gh", audit=True, app="my-app")
    assert [k["app"] for k in asked] == ["my-app", "my-app"]
    slot = SimpleNamespace(key="bot", agent="a", agent_kind="", project="", _app="my-app")
    state = SimpleNamespace(_slots={"bot": slot})
    assert list(auto_boot.bot_sessions(state, ["bot"]).values()) == [("a", "", "", "my-app")]


def test_the_kit_resolves_in_the_chats_workspace(monkeypatch: Any, tmp_path: Path) -> None:
    asked = _kit_spec(tmp_path, monkeypatch)
    auto_boot.kit_servers("dashboard:member-bot", "bot", "member", "/work/p", "/work/p")
    # The workspace reaches the binding resolver, as turn admission passes it.
    assert asked[0][:2] == ("dashboard:member-bot", "bot")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field, value",
    [("agent", "b"), ("agent_kind", "member"), ("project", "/other"), ("_app", "x")],
)
async def test_any_binding_change_holds_events(
    monkeypatch: Any, tmp_path: Path, field: str, value: str
) -> None:
    woke: list[str] = []

    async def wake(get_state: Any, key: str, text: str, admit: Any = None, **_kw: Any) -> bool:
        st = get_state()
        slot = (getattr(st, "_slots", None) or {}).get("bot") if st else None
        if admit is not None and slot is not None and not admit(slot):
            return False
        woke.append(text)
        return True

    monkeypatch.setattr(deliver, "deliver_to_session", wake)
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    slot = SimpleNamespace(key="bot", agent="a", agent_kind="", project="/p", _app="")
    state = SimpleNamespace(_slots={"bot": slot})
    sup = auto_boot.AutoEvents(SimpleNamespace(dashboard_state=state), {}, ["bot"], tmp_path)
    sub = auto_boot.Subscription("e", {})
    take = sup._shim("dashboard:bot", "gh", dict(_STDIO), sub, "/p", "a", "/p", "").deliver
    assert await take(_event(1)) is True
    setattr(slot, field, value)
    assert await take(_event(2)) is False and len(woke) == 1


def test_a_cursor_may_hold_spaces_but_no_control_characters() -> None:
    assert shim.SPEC_CURSOR.fullmatch('{"offset": 2}')
    assert not shim.SPEC_CURSOR.fullmatch("a\nb")
    assert not shim.SPEC_CURSOR.fullmatch("a\x00b")


def test_a_unicode_cursor_is_a_cursor(tmp_path: Path) -> None:
    assert shim.SPEC_CURSOR.fullmatch("café")
    assert shim.SPEC_CURSOR.fullmatch("カーソル-2")
    assert shim.SPEC_CURSOR.fullmatch("é" * 4096)
    assert not shim.SPEC_CURSOR.fullmatch("é" * 4097)
    assert not shim.SPEC_CURSOR.fullmatch("a\u200bb")  # a format character
    assert not shim.SPEC_CURSOR.fullmatch("a\x85b")  # a C1 control
    assert not shim.SPEC_CURSOR.fullmatch("")
    store = shim.CursorStore(tmp_path / "c.json", pattern=shim.SPEC_CURSOR, default="")
    store.save("b", "café")
    assert store.load("b") == "café"


def _idle_slot(monkeypatch: Any, queue: list[dict[str, Any]]) -> tuple[Any, list[Any]]:
    """An idle open slot holding *queue*, and the origins each delivery was sent with."""
    import kiro_crew.dashboard.session_deliver as session_deliver

    slot = SimpleNamespace(
        key="bot", running=False, is_closing=False, _queue=queue, _lock=asyncio.Lock()
    )
    sent: list[Any] = []

    async def resolve(st: Any, key: str) -> Any:
        return slot

    async def start(state: Any, slot: Any, text: str, origin: Any, **k: Any) -> str:
        sent.append(origin)
        return session_deliver.DELIVERED_TURN

    monkeypatch.setattr(deliver, "_resolve_slot", resolve)
    monkeypatch.setattr(deliver, "_slot_trusted", lambda s: False)
    monkeypatch.setattr(deliver, "_idle_slot_admits_drain", lambda st, s: True)
    monkeypatch.setattr(session_deliver, "deliver", start)
    return slot, sent


_IDLE_STATE = SimpleNamespace(is_yolo_active=lambda: False, flush_slot_now=lambda s: True)


async def _admitted(key: str = "k") -> bool:
    return await deliver.deliver_to_session(lambda: _IDLE_STATE, key, "x", admit=lambda s: True)


@pytest.mark.asyncio
async def test_an_admitted_message_never_queues_behind_waiting_work(monkeypatch: Any) -> None:
    _, sent = _idle_slot(monkeypatch, [{"id": "q1"}])
    assert await _admitted() is False and sent == []


@pytest.mark.asyncio
async def test_a_parked_send_the_startup_drain_accepted_holds_an_admitted_message(
    monkeypatch: Any,
) -> None:
    from kiro_crew.dashboard.slot_queue_repository import (
        RESTORED_BOOT_ACCEPTED_KEY,
        RESTORED_QUEUE_KEY,
    )

    entry = {"id": "r1", RESTORED_QUEUE_KEY: True, RESTORED_BOOT_ACCEPTED_KEY: True}
    _, sent = _idle_slot(monkeypatch, [entry])
    assert await _admitted() is False and sent == []


@pytest.mark.asyncio
async def test_an_admitted_message_starts_its_turn_or_waits(monkeypatch: Any) -> None:
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY

    slot, sent = _idle_slot(monkeypatch, [{"id": "r1", RESTORED_QUEUE_KEY: True}])
    # An unsent restored card waits for its person and holds nothing.
    assert await _admitted() is True
    assert sent[0].start_only is True and sent[0].untrusted is True
    await slot._lock.acquire()  # an agent switch holds the slot
    assert await _admitted() is False and len(sent) == 1
    slot._lock.release()
    monkeypatch.setattr(deliver, "_idle_slot_admits_drain", lambda st, s: False)
    assert await _admitted() is False and len(sent) == 1  # a sign-in or Stop hold


def test_startup_memory_preparation_holds_an_admitted_message(monkeypatch: Any) -> None:
    import kiro_crew.dashboard.chat_runner as chat_runner

    monkeypatch.setattr(chat_runner, "idle_slot_admits_drain", lambda st, s: True)
    preparing = SimpleNamespace(done=lambda: False)
    assert not deliver._idle_slot_admits_drain(SimpleNamespace(memory_startup_task=preparing), None)
    ready = SimpleNamespace(done=lambda: True)
    assert deliver._idle_slot_admits_drain(SimpleNamespace(memory_startup_task=ready), None)


@pytest.mark.asyncio
async def test_a_start_only_peer_never_queues(monkeypatch: Any) -> None:
    import kiro_crew.dashboard.session_deliver as session_deliver
    from kiro_crew import crew_pause

    asked: list[bool] = []

    def enqueue_or_run_prompt(text: str, run: Any, state: Any, **k: Any) -> bool:
        asked.append(k["behind_waiting"])
        return True

    slot = SimpleNamespace(
        running=False, _queue=[{"id": "r1"}], enqueue_or_run_prompt=enqueue_or_run_prompt
    )
    monkeypatch.setattr(crew_pause, "holds_slot", lambda s: False)
    origin = session_deliver.peer(steer=False, untrusted=True, start_only=True)
    assert await session_deliver.deliver(None, slot, "x", origin) == session_deliver.DELIVERED_TURN
    assert asked == [False]
    slot.running = True
    assert await session_deliver.deliver(None, slot, "x", origin) == session_deliver.NOT_DELIVERED
    assert asked == [False]


def test_a_tab_linked_to_a_channel_session_is_not_bound_as_its_tab() -> None:
    slot = SimpleNamespace(key="bot", agent="a", agent_kind="", project="/p", _app="")
    binding = ("a", "", "/p", "")
    assert auto_boot._slot_bound_as(slot, "dashboard:bot", binding)
    slot.linked_session_key = "slack:C1:1.2"
    assert not auto_boot._slot_bound_as(slot, "dashboard:bot", binding)


@pytest.mark.asyncio
async def test_a_shim_replaced_on_the_same_stream_resumes_its_page(
    monkeypatch: Any, tmp_path: Path
) -> None:
    woke: list[str] = []
    busy = {"on": False}

    async def wake(get_state: Any, key: str, text: str, admit: Any = None, **_kw: Any) -> bool:
        if busy["on"]:
            return False
        woke.append(text)
        busy["on"] = True  # the first event's turn keeps the Bot busy
        return True

    monkeypatch.setattr(deliver, "deliver_to_session", wake)
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    slot = SimpleNamespace(key="bot", agent="a", agent_kind="", project="", _app="")
    state = SimpleNamespace(_slots={"bot": slot})
    sup = auto_boot.AutoEvents(SimpleNamespace(dashboard_state=state), {}, ["bot"], tmp_path)
    sub = auto_boot.Subscription("github.changed", {})
    page = {"events": [_event(1), _event(2)], "cursor": "c-2"}
    first = sup._shim("dashboard:bot", "gh", dict(_STDIO), sub, "/p", "a", "", "")
    assert await first._take(page) is False and len(woke) == 1
    # The owner sets the project to the dir the chat already used: same stream.
    slot.project = "/p"
    second = sup._shim("dashboard:bot", "gh", dict(_STDIO), sub, "/p", "a", "/p", "")
    busy["on"] = False
    # The server sends the page again from the saved cursor: e1 is not delivered twice.
    assert await second._take(page) is True
    assert woke == [
        deliver.mcp_event_text("gh", _event(1)),
        deliver.mcp_event_text("gh", _event(2)),
    ]


@pytest.mark.asyncio
async def test_a_shim_launched_under_a_stale_binding_starts_no_turn(
    monkeypatch: Any, tmp_path: Path
) -> None:
    woke: list[str] = []

    async def wake(get_state: Any, key: str, text: str, admit: Any = None, **_kw: Any) -> bool:
        st = get_state()
        slot = (getattr(st, "_slots", None) or {}).get("bot") if st else None
        if admit is not None and slot is not None and not admit(slot):
            return False
        woke.append(text)
        return True

    monkeypatch.setattr(deliver, "deliver_to_session", wake)
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    # The chat moved to another project while the shim for "/p" was starting.
    slot = SimpleNamespace(key="bot", agent="a", agent_kind="", project="/other", _app="")
    state = SimpleNamespace(_slots={"bot": slot})
    sup = auto_boot.AutoEvents(SimpleNamespace(dashboard_state=state), {}, ["bot"], tmp_path)
    sub = auto_boot.Subscription("e", {})
    take = sup._shim("dashboard:bot", "gh", dict(_STDIO), sub, "/p", "a", "/p", "").deliver
    assert await take(_event(1)) is False and woke == []


@pytest.mark.asyncio
async def test_the_launch_helpers_run_off_the_loop(monkeypatch: Any, tmp_path: Path) -> None:
    import kiro_crew.sandbox_rlimit as sandbox_rlimit
    import kiro_crew.sandbox_spawn as sandbox_spawn
    from kiro_crew.channel_host import mcp_stdio

    ran: list[str] = []
    real = asyncio.to_thread

    async def to_thread(fn: Any, *a: Any, **k: Any) -> Any:
        ran.append(getattr(fn, "__name__", repr(fn)))
        return await real(fn, *a, **k)

    async def wrap(argv: Any, **kw: Any) -> Any:
        launcher = tmp_path / "launcher"
        launcher.write_text("", encoding="utf-8")
        return list(argv), dict(kw["env"]), str(launcher)

    async def spawn(*argv: Any, **kw: Any) -> Any:
        raise OSError("not starting anything in a test")

    monkeypatch.setattr(mcp_stdio.asyncio, "to_thread", to_thread)
    monkeypatch.setattr(sandbox_spawn, "sandboxed_spawn_argv_async", wrap)
    monkeypatch.setattr(sandbox_rlimit, "create_subprocess_limited", spawn)
    # A fully qualified path under tmp_path: no host shell, on any platform.
    command = str(tmp_path / "srv")
    client = mcp_stdio.McpStdioClient({"command": command, "env": {"PYTHONPATH": "/x"}})
    with pytest.raises(OSError):
        await client._spawn()
    await client._stop()
    assert "which" in ran and "unlink" in ran


@pytest.mark.asyncio
async def test_a_binding_change_during_the_ceiling_check_holds_the_event(
    monkeypatch: Any, tmp_path: Path
) -> None:
    woke: list[str] = []

    async def wake(get_state: Any, key: str, text: str, admit: Any = None, **_kw: Any) -> bool:
        st = get_state()
        slot = (getattr(st, "_slots", None) or {}).get("bot") if st else None
        if admit is not None and slot is not None and not admit(slot):
            return False
        woke.append(text)
        return True

    slot = SimpleNamespace(key="bot", agent="a", agent_kind="", project="/p", _app="")

    def permitted(*a: Any, **k: Any) -> bool:
        slot.project = "/other"  # switched while the ceiling was being read
        return True

    monkeypatch.setattr(deliver, "deliver_to_session", wake)
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", permitted)
    state = SimpleNamespace(_slots={"bot": slot})
    sup = auto_boot.AutoEvents(SimpleNamespace(dashboard_state=state), {}, ["bot"], tmp_path)
    sub = auto_boot.Subscription("e", {})
    take = sup._shim("dashboard:bot", "gh", dict(_STDIO), sub, "/p", "a", "/p", "").deliver
    assert await take(_event(1)) is False and woke == []


@pytest.mark.asyncio
async def test_a_binding_change_during_the_pass_starts_no_stale_shim(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(auto_boot, "mcp_server_permitted", lambda *a, **k: True)
    sup = _supervisor(monkeypatch, tmp_path)
    slot = sup.orch.dashboard_state._slots["bot"]

    async def probe(name: str, e: dict[str, Any], **kw: Any) -> auto_detect.ServerEvents:
        slot.agent = "switched"  # rebound while the pass waited on the probe
        return auto_detect.ServerEvents(True, ("github.changed",), "")

    monkeypatch.setattr(auto_detect, "probe_server_events", probe)
    await sup.reconcile()
    assert sup.tasks == {}


@pytest.mark.asyncio
async def test_the_resolved_slot_is_asked_right_before_the_turn(monkeypatch: Any) -> None:
    import kiro_crew.dashboard.session_deliver as session_deliver

    started: list[str] = []

    async def start(*a: Any, **k: Any) -> str:
        started.append("turn")
        return session_deliver.DELIVERED_TURN

    slot = SimpleNamespace(
        key="bot", running=False, is_closing=False, project="/p", _queue=[], _lock=asyncio.Lock()
    )
    monkeypatch.setattr(deliver, "_idle_slot_admits_drain", lambda st, s: True)
    state = SimpleNamespace(is_yolo_active=lambda: False)

    async def resolve(st: Any, key: str) -> Any:
        slot.project = "/other"  # switched while the slot was being resolved
        return slot

    monkeypatch.setattr(deliver, "_resolve_slot", resolve)
    monkeypatch.setattr(deliver, "_slot_trusted", lambda s: False)
    monkeypatch.setattr(session_deliver, "deliver", start)
    held = await deliver.deliver_to_session(
        lambda: state, "dashboard:bot", "x", admit=lambda s: s.project == "/p"
    )
    assert held is False and started == []


def test_a_closed_chat_has_no_binding(tmp_path: Path) -> None:
    sup = auto_boot.AutoEvents(
        SimpleNamespace(dashboard_state=SimpleNamespace(_slots={})), {}, [], tmp_path
    )
    assert sup._bound_as("dashboard:bot", ("", "", "", "")) is False
