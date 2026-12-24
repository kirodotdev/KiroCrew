"""A KAS session-start notice that names a refused tool stays out of the folded steps.

The notice is one ``notice`` row that can hold several lines. The row carries
``meta.kind == "tools_withheld"`` when one of them says a tool, or a setting a tool
server needs, was refused or withheld from the agent, and the dashboard's turn fold
exempts that kind. A row whose lines only inform carries no tag and folds as before.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew.acp import kas_agents
from kiro_crew.acp.harness.kas import KasHarness
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.dashboard import chat_runner
from kiro_crew.providers.acp import AcpProvider

_WEBSITE = Path(__file__).resolve().parents[1] / "website" / "src"
_AGENT = "mine"
_KIND = "tools_withheld"
_DENY_SHELL = {"rules": [{"capability": "shell", "effect": "deny", "match": ["*"]}]}


@pytest.fixture
def user_dir(tmp_path, monkeypatch) -> Path:
    user = tmp_path / "home" / "agents"
    user.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    return user


@pytest.fixture
def checkout(tmp_path) -> Path:
    folder = tmp_path / "checkout"
    (folder / ".kiro" / "agents").mkdir(parents=True)
    return folder


def _write(folder: Path, **fields) -> None:
    spec = {"name": _AGENT, "prompt": "p", "tools": ["read", "shell"], **fields}
    (folder / f"{_AGENT}.json").write_text(json.dumps(spec), encoding="utf-8")


async def _extras(work_dir: Path | None = None):
    return await KasHarness().session_extras(_AGENT, work_dir=str(work_dir) if work_dir else None)


@pytest.mark.asyncio
async def test_a_file_that_refuses_every_shell_command_marks_the_notice(user_dir):
    _write(user_dir, permissions=_DENY_SHELL)
    extras = await _extras()
    assert "refuses every shell command" in extras.withheld_credentials_notice
    assert extras.notice_names_refusal is True


@pytest.mark.asyncio
async def test_a_server_that_will_not_run_marks_the_notice(user_dir):
    _write(user_dir, mcpServers={"far": {"url": "http://mcp.example/v1"}})
    extras = await _extras()
    assert "will not run in this session" in extras.withheld_credentials_notice
    assert extras.notice_names_refusal is True


@pytest.mark.asyncio
async def test_a_folder_agent_without_its_own_servers_marks_the_notice(user_dir, checkout):
    _write(checkout / ".kiro" / "agents", mcpServers={"own": {"command": "x"}})
    extras = await _extras(checkout)
    assert "without mcpServers" in extras.withheld_credentials_notice
    assert extras.notice_names_refusal is True


@pytest.mark.asyncio
async def test_a_refusal_beside_an_information_line_marks_the_notice(user_dir, checkout):
    _write(user_dir, permissions=_DENY_SHELL)
    _write(checkout / ".kiro" / "agents")
    extras = await _extras(checkout)
    assert "Your own one runs here" in extras.withheld_credentials_notice
    assert "refuses every shell command" in extras.withheld_credentials_notice
    assert extras.notice_names_refusal is True


@pytest.mark.asyncio
async def test_lines_that_only_inform_leave_the_notice_unmarked(user_dir, checkout):
    _write(user_dir)
    _write(checkout / ".kiro" / "agents")
    extras = await _extras(checkout)
    assert "Your own one runs here" in extras.withheld_credentials_notice
    assert extras.notice_names_refusal is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields", [{"allowedTools": ["*"]}, {"mcpServers": {}}], ids=["other-key", "no-server"]
)
async def test_a_folder_agent_that_lost_no_server_leaves_the_notice_unmarked(
    user_dir, checkout, fields
):
    _write(checkout / ".kiro" / "agents", **fields)
    extras = await _extras(checkout)
    assert f"without {next(iter(fields))}" in extras.withheld_credentials_notice
    assert extras.notice_names_refusal is False


@pytest.mark.parametrize(
    ("withheld", "from_file", "marked"),
    [
        ({"gitlab": (("API_KEY",), ("env",), True)}, (), True),
        ({"far": ((), (kas_agents.NOT_RUN_INSECURE_URL,), False)}, (), True),
        ({"gitlab": ((), (kas_agents.NOT_RUN_REGISTRY,), True)}, (), True),
        ({"kirocrew-core": ((), (kas_agents.NOT_RUN_REGISTRY_IF_GOVERNED,), True)}, (), True),
        # KAS starts this one itself, so nothing is withheld.
        ({"gitlab": ((), (kas_agents.NOT_RUN_REGISTRY,), True)}, ("gitlab",), False),
        ({}, (), False),
    ],
    ids=["env", "insecure-url", "registry", "crews-own", "kas-starts-it", "nothing"],
)
def test_each_server_part_says_whether_something_was_withheld(withheld, from_file, marked):
    from kiro_crew.acp.kas_withheld_notice import names_withheld_server

    assert names_withheld_server(withheld, from_file=frozenset(from_file)) is marked


def _provider(**handle) -> AcpProvider:
    session = AcpSessionProvider.__new__(AcpSessionProvider)
    session._handle = SimpleNamespace(**handle)
    provider = AcpProvider.__new__(AcpProvider)
    provider._client = session
    return provider


@pytest.mark.parametrize("marked", [True, False])
def test_the_mark_reaches_the_provider(marked):
    provider = _provider(kas_withheld_credentials_notice="a line", kas_notice_names_refusal=marked)
    assert provider.withheld_notice_names_refusal is marked


def test_crews_own_servers_found_dropped_by_the_start_mark_the_notice(monkeypatch):
    from kiro_crew import kas_registry_loopback
    from kiro_crew.acp.session_handle_mcp import GOVERNED_DROP_REASON

    monkeypatch.setattr(kas_registry_loopback, "harness_marks_pointers", lambda _h: True)
    provider = AcpProvider.__new__(AcpProvider)
    failures: dict[str, str] = {}
    provider._client = SimpleNamespace(  # type: ignore[assignment]
        kas_withheld_credentials_notice="",
        kas_notice_names_refusal=False,
        mcp_session_report=lambda: SimpleNamespace(payload=lambda: {"failures": failures}),
    )
    assert provider.withheld_notice_names_refusal is False
    failures["kirocrew-core"] = GOVERNED_DROP_REASON
    assert "kirocrew-core" in provider.withheld_credentials_notice
    assert provider.withheld_notice_names_refusal is True


def _surfaced(monkeypatch, **client) -> list[tuple[str, str, str, dict | None]]:
    rows: list[tuple[str, str, str, dict | None]] = []

    def _capture(_state, _slot, role, text, cls="", *, meta=None):
        rows.append((role, text, cls, meta))

    monkeypatch.setattr(chat_runner, "append_and_surface", _capture)
    chat_runner._notice_steer_upgrade(None, None, SimpleNamespace(**client))
    return rows


def test_the_marked_notice_is_the_same_row_with_the_tag(monkeypatch):
    text = "⚠ Agent mine refuses every shell command."
    assert _surfaced(
        monkeypatch, withheld_credentials_notice=text, withheld_notice_names_refusal=True
    ) == [("notice", text, "msg msg-info", {"kind": _KIND})]


def test_an_information_row_and_the_other_notices_carry_no_tag(monkeypatch):
    rows = _surfaced(
        monkeypatch,
        withheld_credentials_notice="ℹ Your own one runs here.",
        withheld_notice_names_refusal=False,
        steer_upgrade_notice="ℹ upgrade",
    )
    assert [meta for *_row, meta in rows] == [None, None]
    rows = _surfaced(
        monkeypatch,
        withheld_credentials_notice="⚠ refused",
        withheld_notice_names_refusal=True,
        steer_upgrade_notice="ℹ upgrade",
    )
    assert {text: meta for _role, text, _cls, meta in rows}["ℹ upgrade"] is None


@pytest.mark.asyncio
async def test_a_resumed_session_records_the_mark(monkeypatch, tmp_path):
    from test_acp_runtime import _make_runtime

    from kiro_crew.acp.harness import SessionExtras
    from kiro_crew.acp.types import ACP_BACKEND_KAS, METHOD_SESSION_LOAD

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew-home"))
    runtime, _, _ = _make_runtime()
    runtime._can_load_session = True
    runtime._acp_backend = ACP_BACKEND_KAS

    async def _send(method, params, timeout=None):
        if method == METHOD_SESSION_LOAD:
            return {"modes": {"currentModeId": "a"}, "models": []}
        return {}

    async def _agents(agent, **_kw):
        return SessionExtras(
            custom_agents=[{"id": agent, "prompt": "", "tools": []}],
            withheld_credentials_notice="a line",
            notice_names_refusal=True,
        )

    monkeypatch.setattr(runtime, "_send_and_await", _send)
    monkeypatch.setattr(runtime, "_kas_custom_agents", _agents)
    handle = await runtime.load_session("", "sid-1", cwd=str(tmp_path), agent="a", session_key="k")
    assert handle.kas_notice_names_refusal is True


@pytest.mark.asyncio
async def test_a_reopened_chat_keeps_the_tag(monkeypatch, tmp_path):
    from chat_runner_coverage_helpers import _state

    from kiro_crew.dashboard.chat_persistence import (
        _save_slot_to_history,
        rehydrate_slot_from_history_async,
    )

    log_dir = tmp_path / "history"
    log_dir.mkdir()
    state = _state(log_dir)
    slot = state.get_or_create_slot("chat-1-kept", agent=_AGENT)
    slot.append("user", "hi", "msg msg-u")
    client = SimpleNamespace(
        withheld_credentials_notice="⚠ refused", withheld_notice_names_refusal=True
    )
    chat_runner._notice_steer_upgrade(state, slot, client)
    slot.append("assistant", "hello", "msg msg-a")
    await asyncio.to_thread(_save_slot_to_history, state, slot, force=True)

    again_state = _state(log_dir)
    again = await rehydrate_slot_from_history_async(again_state, "chat-1-kept")
    [row] = [m for m in again.messages if m["role"] == "notice"]
    assert row["meta"]["kind"] == _KIND


def test_the_website_keeps_the_kind_out_of_the_turn_fold() -> None:
    """A wire token: nothing links the two sides but the string."""
    from kiro_crew.dashboard.chat_utils_injected_rows import TOOLS_WITHHELD_NOTICE_KIND

    assert TOOLS_WITHHELD_NOTICE_KIND == _KIND
    source = (_WEBSITE / "pages" / "chat" / "TurnBlock.tsx").read_text(encoding="utf-8")
    predicate = source.split("const isAlwaysVisible", 1)[1].split("\n)\n", 1)[0]
    assert f"it.msg.meta?.kind === '{_KIND}'" in predicate
