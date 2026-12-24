"""A Kiro chat on a runner runs Kiro Crew's own engine, on the sign-in shared with the server.

Spec: ``docs/system-specs/modules/kirocrew-server.md``, Runner pools.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from kirocrew_server_pool_helpers import world

from kiro_crew.acp import kas_bundle, kas_engine_install, kas_key_preload
from kiro_crew.kirocrew_server import harness_sign_ins
from kiro_crew.kirocrew_server.sandboxes import lease_kas_engine
from kiro_crew.kirocrew_server.sandboxes.base import SandboxError
from kiro_crew.kirocrew_server.sandboxes.runner_lease_shell import LeaseShell
from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost, _Session, harness_argv

_BUNDLE = SimpleNamespace(node_bin=Path("/e/node"), acp_server=Path("/e/acp-server.js"))


@pytest.fixture
def no_install(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: Any, **_k: Any) -> Any:
        raise kas_bundle.KasBundleError("no network")

    monkeypatch.setattr(kas_engine_install, "install_pinned_engine", refuse)
    monkeypatch.setattr(kas_key_preload, "ensure_preload", lambda: "/e/strip.cjs")


@pytest.mark.parametrize("harness", ["kas", "kiro"])
def test_a_lease_on_the_runner_runs_the_runners_engine(
    harness: str, no_install: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: _BUNDLE)
    argv = harness_argv(harness)
    assert argv[0] == str(_BUNDLE.node_bin)
    assert str(_BUNDLE.acp_server) in argv
    # The key stays in the engine: none of the commands it runs is given it.
    assert argv[argv.index("--require") + 1] == "/e/strip.cjs"
    assert "kiro-cli" not in " ".join(argv)


def test_a_runner_with_no_engine_and_no_download_says_so(
    no_install: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: None)
    with pytest.raises(SandboxError, match="no network"):
        lease_kas_engine.engine_argv()


def test_a_container_lease_asks_the_images_own_kiro_crew() -> None:
    argv = harness_argv("kas", in_container=True)
    assert argv[:3] == ["python3", "-I", "-c"]
    compile(argv[3], "start", "exec")


@pytest.mark.asyncio
async def test_the_engines_token_request_never_reaches_a_client(tmp_path: Path) -> None:
    host = SessionHost("l_1", LeaseShell("l_1", tmp_path), "ws://unused", lambda: "")
    to_harness: list[dict[str, Any]] = []
    to_clients: list[dict[str, Any]] = []

    async def harness(_session: _Session, msg: dict[str, Any]) -> None:
        to_harness.append(msg)

    async def client(frame: dict[str, Any]) -> None:
        to_clients.append(frame)

    host._to_harness = harness  # type: ignore[method-assign]
    host._send = client  # type: ignore[method-assign]
    host.clients["c1"] = "m1"
    session = _Session("chat-1", "kas")
    # The engine's first ask has the id 0 and comes before any turn.
    await host._from_harness(
        session, {"id": 0, "method": "_kiro/auth/getAccessToken", "params": {}}
    )
    assert to_clients == []
    assert [m["id"] for m in to_harness] == [0]
    assert "result" not in to_harness[0] and to_harness[0]["error"]["message"]
    assert session.asks == {}


@pytest.mark.asyncio
async def test_a_kiro_sign_in_is_kept_under_the_engine_a_chat_runs(tmp_path: Path) -> None:
    suggested = harness_sign_ins.suggested()
    assert "kiro" not in suggested
    assert suggested["kas"] == ["KIRO_API_KEY"]
    async with world(tmp_path) as w:
        status, body, _ = await w.ada.request(
            "PUT", "/api/v1/me/harness-sign-ins/kas", json_body={"env": {"KIRO_API_KEY": "key"}}
        )
        assert status == 200, body
        ada = w.ctx.store.members_by_email("ada@corp.example")[0]
        assert harness_sign_ins.env_for(w.ctx, ada.id, "kas") == {"KIRO_API_KEY": "key"}
        assert harness_sign_ins.env_for(w.ctx, ada.id, "claude") is None


def test_the_start_command_becomes_the_engine_or_says_why_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[tuple[str, list[str], bool]] = []
    monkeypatch.setenv("KIROCREW_HOME", "/the/leases/own")
    monkeypatch.setattr(
        lease_kas_engine.os,
        "execv",
        lambda path, argv: ran.append((path, argv, "KIROCREW_HOME" in lease_kas_engine.os.environ)),
    )
    monkeypatch.setattr(lease_kas_engine, "engine_argv", lambda: ["/e/node", "acp.js"])
    lease_kas_engine.main()
    # The engine is not told of the folder this command kept its own files in.
    assert ran == [("/e/node", ["/e/node", "acp.js"], False)]

    def none_here() -> list[str]:
        raise SandboxError("Kiro's engine cannot run on this runner: no network")

    monkeypatch.setattr(lease_kas_engine, "engine_argv", none_here)
    with pytest.raises(SystemExit) as stopped:
        lease_kas_engine.main()
    assert "no network" in str(stopped.value.code) and len(ran) == 1


def test_an_engine_whose_key_guard_cannot_be_written_does_not_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def full() -> str:
        raise OSError("no space left on device")

    monkeypatch.setattr(kas_bundle, "installed_bundle", lambda: _BUNDLE)
    monkeypatch.setattr(kas_key_preload, "ensure_preload", full)
    with pytest.raises(SandboxError, match="no space left"):
        lease_kas_engine.engine_argv()
