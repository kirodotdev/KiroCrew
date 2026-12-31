"""Kiro's headless Chromium sends the user agent a windowed one sends, never ``HeadlessChrome``.

Some sites answer 403 to any request whose user agent says ``HeadlessChrome``,
their own sign-in script included, and the page then never leaves its loading
screen.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from kiro_crew.browser_harness import HARNESS_VERSION, chromium, discover, install, supervisor
from kiro_crew.browser_harness.supervisor import HarnessSupervisor

_SWITCH = "--user-agent="


def _state(tmp_path: Path, version: str, platform: str | None) -> install.InstallState:
    exe = tmp_path / "chrome"
    exe.write_text("", encoding="utf-8")
    return install.InstallState(
        prefix=tmp_path,
        installed=True,
        version=HARNESS_VERSION,
        python=None,
        chromium=chromium.ChromiumState(
            version=version, platform=platform, present=True, executable=exe
        ),
    )


async def _launch_argv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: install.InstallState, headless: bool
) -> list[str]:
    spawned: list[list[str]] = []

    class _Proc:
        returncode: int | None = None

    async def fake_launch(self: HarnessSupervisor, argv: list[str], *_rest: Any) -> Any:
        spawned.append(argv)
        return _Proc(), "ws://127.0.0.1:1/x"

    monkeypatch.setattr(HarnessSupervisor, "_launch_chromium_pipe", fake_launch)
    # ``raising=False``: prove.py runs this against the base, which has no such method.
    monkeypatch.setattr(HarnessSupervisor, "_launch_chromium_io_pipes", fake_launch, raising=False)
    monkeypatch.setattr(HarnessSupervisor, "_launch_chromium_port", fake_launch)
    monkeypatch.setattr(supervisor.platform_compat, "effective_uid", lambda: 501)
    sup = HarnessSupervisor(tmp_path / "home", base_env={})
    exe = state.chromium.executable
    choice = discover.BrowserChoice(
        kind="kiro_chromium", executable=exe, headless=headless, user_data_dir=None
    )
    await sup._launch_chromium(choice, state)
    (argv,) = spawned
    return argv


def _user_agents(argv: list[str]) -> list[str]:
    return [a[len(_SWITCH) :] for a in argv if a.startswith(_SWITCH)]


@pytest.mark.asyncio
@pytest.mark.parametrize("platform", ["linux64", "linux-arm64", "mac-arm64", "mac-x64", "win64"])
async def test_headless_kiro_chromium_sends_no_headless_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    state = _state(tmp_path, chromium.CHROMIUM_VERSION, platform)
    argv = await _launch_argv(tmp_path, monkeypatch, state, headless=True)

    assert supervisor._HEADLESS_ARG in argv
    (agent,) = _user_agents(argv)
    assert "Headless" not in agent
    major = chromium.CHROMIUM_VERSION.split(".")[0]
    assert f" Chrome/{major}.0.0.0 " in agent
    assert agent.startswith("Mozilla/5.0 (") and agent.endswith(" Safari/537.36")


@pytest.mark.asyncio
async def test_the_major_version_follows_the_build_being_launched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _state(tmp_path, "171.0.9000.12", "linux64")
    argv = await _launch_argv(tmp_path, monkeypatch, state, headless=True)

    assert _user_agents(argv) == [
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/171.0.0.0 Safari/537.36"
    ]


@pytest.mark.asyncio
async def test_a_windowed_kiro_chromium_keeps_its_own_user_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _state(tmp_path, chromium.CHROMIUM_VERSION, "linux64")
    argv = await _launch_argv(tmp_path, monkeypatch, state, headless=False)

    assert _user_agents(argv) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("version", "platform"), [("x", "linux64"), ("154.0.1.2", None)])
async def test_an_unknown_build_adds_no_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str, platform: str | None
) -> None:
    state = _state(tmp_path, version, platform)
    argv = await _launch_argv(tmp_path, monkeypatch, state, headless=True)

    assert supervisor._HEADLESS_ARG in argv
    assert _user_agents(argv) == []
