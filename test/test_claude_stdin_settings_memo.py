"""A Claude CLI that refused settings over stdin is remembered for the gateway's life.

A launcher that adds its own ``--settings`` refuses every session's stdin delivery, so
without the memo each new session paid one refused process before its retry in the flag.
The memo is keyed on the CLI's file (``claude_mod.claude_cli_identity``): a later session
that starts the same file puts settings that fit the argv budget in the flag at once,
and an updated file tries stdin again.
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest

from kiro_crew.acp import client_claude_mode_seams, client_claude_session
from kiro_crew.acp.client import AcpClient, AcpError
from kiro_crew.acp.harness import claude as claude_mod
from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, METHOD_SESSION_LOAD, METHOD_SESSION_NEW

_FLAG_CONFLICT = (
    "JSON-RPC error: {'code': -32603, 'message': 'Internal error: Error: "
    "--initialize-fields=settings cannot be used with --settings.', 'data': "
    "{'startupFailureReason': 'initialize_fields_not_delivered'}}"
)


def _cli(tmp_path, name: str = "claude", body: str = "#!/bin/sh\n") -> str:
    path = tmp_path / name
    path.write_text(body)
    return str(path)


def _client(tmp_path, cli: str | None) -> AcpClient:
    client = AcpClient(work_dir=tmp_path, agent="kirocrew", acp_backend=ACP_BACKEND_CLAUDE)
    client._claude_adapter_disk_version = "0.115.0"
    client._claude_cli_identity = claude_mod.claude_cli_identity(cli)
    return client


def _delivery(client: AcpClient) -> str | None:
    return client._claude_session_meta()["claudeCode"]["options"].get("settingsDelivery")


def _start_behind_launcher(client, monkeypatch) -> list[str | None]:
    """``ensure_ready`` over a CLI that refuses every stdin start, as a launcher that
    adds its own ``--settings`` does; the delivery each start named, in order."""
    starts: list[str | None] = []

    async def _start(c):
        starts.append(delivery := _delivery(c))
        if delivery != claude_mod.CLAUDE_SETTINGS_FLAG_DELIVERY:
            raise AcpError(_FLAG_CONFLICT)

    monkeypatch.setattr(client_claude_mode_seams._client_start, "ensure_ready", _start)
    monkeypatch.setattr(client, "_restore_claude_asking_mode_if_due", lambda: asyncio.sleep(0))
    asyncio.run(client_claude_mode_seams.ensure_ready(client))
    return starts


def test_a_refusal_records_the_cli(tmp_path, monkeypatch):
    cli = _cli(tmp_path)
    assert _start_behind_launcher(_client(tmp_path, cli), monkeypatch) == ["initialize", "argv"]
    assert claude_mod.stdin_settings_refused(claude_mod.claude_cli_identity(cli))


def test_a_later_session_on_the_same_cli_starts_in_the_flag_with_no_refused_start(
    tmp_path, monkeypatch
):
    cli = _cli(tmp_path)
    _start_behind_launcher(_client(tmp_path, cli), monkeypatch)
    later = _client(tmp_path, cli)
    assert _start_behind_launcher(later, monkeypatch) == ["argv"]
    assert later._claude_settings_in_flag is False


def test_another_cli_still_tries_stdin_first(tmp_path, monkeypatch):
    _start_behind_launcher(_client(tmp_path, _cli(tmp_path, "a")), monkeypatch)
    other = _client(tmp_path, _cli(tmp_path, "b"))
    assert _start_behind_launcher(other, monkeypatch) == ["initialize", "argv"]


def test_an_updated_cli_tries_stdin_again(tmp_path, monkeypatch):
    cli = _cli(tmp_path)
    _start_behind_launcher(_client(tmp_path, cli), monkeypatch)
    with open(cli, "a") as f:
        f.write("# updated\n")
    st = os.stat(cli)
    os.utime(cli, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert _delivery(_client(tmp_path, cli)) == "initialize"


def test_a_session_with_no_named_cli_records_nothing(tmp_path, monkeypatch):
    """The adapter's SDK runs its own binary: nothing identifies it, so no memo."""
    _start_behind_launcher(_client(tmp_path, None), monkeypatch)
    assert claude_mod._STDIN_SETTINGS_REFUSED == {}
    assert _delivery(_client(tmp_path, None)) == "initialize"


def test_settings_past_the_argv_budget_still_go_over_stdin(tmp_path, monkeypatch):
    """The memo moves only settings the flag can carry whole; one argument past the
    budget could fail the spawn, so those still try stdin as before."""
    cli = _cli(tmp_path)
    _start_behind_launcher(_client(tmp_path, cli), monkeypatch)
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 20)
    assert _delivery(_client(tmp_path, cli)) == "initialize"


@pytest.mark.parametrize("path", [None, "", "/nonexistent/claude"])
def test_an_unreadable_cli_has_no_identity(path):
    assert claude_mod.claude_cli_identity(path) is None
    claude_mod.note_stdin_settings_refused(None)
    assert not claude_mod.stdin_settings_refused(None)


def test_the_launch_records_the_named_clis_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_mod, "_resolve_claude_code_executable", lambda: None)
    monkeypatch.setattr(claude_mod, "_sdk_bundles_native_binary", lambda _argv: True)
    cli = _cli(tmp_path)
    client = _client(tmp_path, None)
    launch = claude_mod.ClaudeLaunch()
    launch._session, launch._work_dir = client, tmp_path
    launch.apply_spawn_env({"CLAUDE_CODE_EXECUTABLE": cli})
    assert client._claude_cli_identity == claude_mod.claude_cli_identity(cli) is not None


@pytest.mark.asyncio
async def test_a_refused_resume_records_the_cli_and_a_later_resume_loads_in_the_flag(
    tmp_path, _floor_monkeypatch
):
    from test_claude_stdin_refusal_resume import _client as _resuming
    from test_claude_stdin_refusal_resume import _LauncherAdapter

    from kiro_crew import model_registry

    _floor_monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {})
    identity = claude_mod.claude_cli_identity(_cli(tmp_path))
    first = _LauncherAdapter()
    with pytest.raises(AcpError, match="initialize-fields"):
        await _resuming(
            tmp_path, first, _resume_session_id="s1", _claude_cli_identity=identity
        )._initialize_session()
    assert claude_mod.stdin_settings_refused(identity)
    later = _LauncherAdapter()
    await _resuming(
        tmp_path, later, _resume_session_id="s2", _claude_cli_identity=identity
    )._initialize_session()
    assert later.starts() == [(METHOD_SESSION_LOAD, "argv")]


def test_a_replaced_cli_keeps_one_entry_for_its_path(tmp_path, monkeypatch):
    cli = _cli(tmp_path)
    old = claude_mod.claude_cli_identity(cli)
    claude_mod.note_stdin_settings_refused(old)
    st = os.stat(cli)
    os.utime(cli, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    new = claude_mod.claude_cli_identity(cli)
    claude_mod.note_stdin_settings_refused(new)
    assert list(claude_mod._STDIN_SETTINGS_REFUSED) == [old[0]]
    assert claude_mod.stdin_settings_refused(new)
    assert not claude_mod.stdin_settings_refused(old)


def test_the_memo_keeps_at_most_its_cap_of_paths(monkeypatch):
    monkeypatch.setattr(claude_mod, "_STDIN_SETTINGS_REFUSED_CAP", 2)
    a, b, c = (("/cli/" + n, 1, 2, 3, 4) for n in "abc")
    for identity in (a, b, c):
        claude_mod.note_stdin_settings_refused(identity)
    assert list(claude_mod._STDIN_SETTINGS_REFUSED) == ["/cli/b", "/cli/c"]
    # The dropped path just tries stdin once more.
    assert not claude_mod.stdin_settings_refused(a)


def _held_resume(tmp_path, monkeypatch, floor_monkeypatch):
    """A resume on a remembered CLI behind a launcher that refuses ``--resume`` starts
    over stdin, with settings that fit the flag whole until the request's project hold
    (``hold_session_params``) adds a server and puts them back on stdin."""
    from test_claude_stdin_refusal_resume import _answer_with
    from test_claude_stdin_refusal_resume import _client as _resuming
    from test_claude_stdin_refusal_resume import _LauncherAdapter, _resume_only

    from kiro_crew import model_registry

    floor_monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {})
    identity = claude_mod.claude_cli_identity(_cli(tmp_path))
    claude_mod.note_stdin_settings_refused(identity)
    adapter = _LauncherAdapter()
    client = _resuming(tmp_path, adapter, _resume_session_id="s1", _claude_cli_identity=identity)
    _answer_with(client, _resume_only(adapter))
    whole = json.dumps(
        client._claude_session_meta()["claudeCode"]["options"]["settings"],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", len(whole))

    async def held(method, params):
        if method in (METHOD_SESSION_LOAD, METHOD_SESSION_NEW):
            options = params["_meta"]["claudeCode"]["options"]
            options["settings"] = {**options["settings"], "disabledMcpjsonServers": ["added"]}
            stdin = options.get("settingsDelivery") == claude_mod.CLAUDE_SETTINGS_STDIN_DELIVERY
            claude_mod.name_settings_delivery(options, over_stdin=stdin)
        return await adapter.send_request(method, params)

    client._send_request = held  # type: ignore[method-assign]
    return adapter, client


@pytest.mark.asyncio
async def test_a_remembered_resume_its_hold_puts_on_stdin_keeps_its_session(
    tmp_path, monkeypatch, _floor_monkeypatch
):
    """The first held load is retried once in the flag, as its load over stdin would
    be with no remembered CLI, and the retry that fits loads the same session."""
    adapter, client = _held_resume(tmp_path, monkeypatch, _floor_monkeypatch)
    with pytest.raises(AcpError, match="initialize-fields"):
        await client._initialize_session()
    assert adapter.starts() == [(METHOD_SESSION_LOAD, None)]
    assert client._resume_session_id == "s1"
    assert client._claude_settings_in_flag is False

    client._send_request = adapter.send_request  # type: ignore[method-assign]
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 96_000)
    await client._initialize_session()
    assert adapter.starts()[1:] == [(METHOD_SESSION_LOAD, "argv")]
    assert (client._resumed, client._session_id) == (True, "s1")
    assert client._claude_settings_in_flag is False


@pytest.mark.asyncio
async def test_a_remembered_resume_its_hold_keeps_past_the_budget_opens_a_fresh_session(
    tmp_path, monkeypatch, _floor_monkeypatch
):
    """A retry its hold puts past the budget again is not retried in the flag, which
    could carry those settings only by cutting Crew's own ask rules: the shared start's
    ``session/new`` fallback runs, and a resume-only launcher accepts it."""
    adapter, client = _held_resume(tmp_path, monkeypatch, _floor_monkeypatch)
    with pytest.raises(AcpError, match="initialize-fields"):
        await client._initialize_session()

    await client._initialize_session()
    assert adapter.starts()[1:] == [(METHOD_SESSION_LOAD, None), (METHOD_SESSION_NEW, None)]
    assert (client._resumed, client._session_id) == (False, "sess-new")
    assert client._claude_settings_in_flag is False


@pytest.mark.asyncio
async def test_a_remembered_resume_past_the_budget_keeps_the_fallback(
    tmp_path, monkeypatch, _floor_monkeypatch
):
    """A remembered CLI's resume whose settings are past the argv budget from the start
    goes over stdin with every ask rule, and its refused load keeps the shared start's
    ``session/new`` fallback, as on main: the flag could carry those settings only by
    cutting Crew's own ask rules."""
    from test_claude_stdin_refusal_resume import _answer_with
    from test_claude_stdin_refusal_resume import _client as _resuming
    from test_claude_stdin_refusal_resume import _LauncherAdapter, _resume_only

    from kiro_crew import model_registry

    _floor_monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {})
    identity = claude_mod.claude_cli_identity(_cli(tmp_path))
    claude_mod.note_stdin_settings_refused(identity)
    monkeypatch.setattr(client_claude_session, "_CLAUDE_CREDENTIAL_ASK_ARGV_BUDGET", 16)
    adapter = _LauncherAdapter()
    client = _resuming(tmp_path, adapter, _resume_session_id="s1", _claude_cli_identity=identity)
    _answer_with(client, _resume_only(adapter))

    await client._initialize_session()
    stdin = claude_mod.CLAUDE_SETTINGS_STDIN_DELIVERY
    assert adapter.starts() == [(METHOD_SESSION_LOAD, stdin), (METHOD_SESSION_NEW, stdin)]
    assert client._claude_whole_settings_in_flag is True
    assert client._claude_settings_in_flag is False
    assert (client._resumed, client._session_id) == (False, "sess-new")
