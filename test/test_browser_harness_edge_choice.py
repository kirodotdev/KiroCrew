"""A hand-picked Edge (``browser.choice: edge``) through a supervisor start and its status:
it attaches to the person's Edge, or fails saying why, and never uses another browser.
"""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from typing import Any

import pytest
from test_browser_harness_supervisor import _held_outside_the_sandbox

from kiro_crew.browser_harness import HARNESS_VERSION, supervisor
from kiro_crew.browser_harness.supervisor import HarnessSupervisor

_PLATFORMS = ["win32", "darwin", "linux"]


def _picked_sup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    live: set[str],
    key: str = "win32",
    choice: str = "edge",
    **facts: Any,
) -> tuple[HarnessSupervisor, list[str]]:
    """A display host on *key* with Chrome, Edge and Kiro's Chromium, *facts* changed.

    *live* names the browsers that accept debugging connections. Returns the supervisor
    and the browsers its starts used; every start stops at the browser it would connect
    to or launch.
    """
    discover, chromium = supervisor.discover, supervisor.install.chromium
    profiles = {"user_chrome": tmp_path / "chrome-profile", "edge": tmp_path / "edge-profile"}
    host = discover.HostFacts(
        chrome=tmp_path / "chrome",
        chrome_profile=profiles["user_chrome"],
        edge=tmp_path / "msedge",
        edge_profile=profiles["edge"],
    )
    host = dataclasses.replace(host, **facts)
    monkeypatch.setattr(discover, "probe_host", lambda *a, **kw: host)
    monkeypatch.setattr(discover, "platform_key", lambda system=None: key)
    state = supervisor.install.InstallState(
        prefix=tmp_path / "h",
        installed=True,
        version=HARNESS_VERSION,
        python=Path(sys.executable),
        chromium=chromium.ChromiumState(
            chromium.CHROMIUM_VERSION, "win64", True, tmp_path / "kiro-chrome", chromium.BUILD_FULL
        ),
    )
    monkeypatch.setattr(supervisor.install, "install_state", lambda home: state)
    sup = HarnessSupervisor(tmp_path / "h", config_reader=lambda: {"choice": choice})
    monkeypatch.setattr(sup, "runtime_dir", lambda: tmp_path / "h" / "run")

    async def devtools(profile: Path) -> str | None:
        kind = next(k for k, p in profiles.items() if p == profile)
        return f"ws://127.0.0.1:1/devtools/browser/{kind}" if kind in live else None

    monkeypatch.setattr(supervisor, "_devtools_ws_url", devtools)
    _held_outside_the_sandbox(monkeypatch)
    used: list[str] = []
    real_user_url = sup._user_browser_ws_url

    async def launch(choice_: Any, state_: Any, names: Any = frozenset()) -> Any:
        used.append(choice_.kind)
        raise supervisor.BrowserUnavailable("stop after the launch was chosen")

    async def user_url(choice_: Any) -> str:
        used.append(choice_.kind)
        raise supervisor.BrowserUnavailable(f"stop before {await real_user_url(choice_)}")

    monkeypatch.setattr(sup, "_launch_chromium", launch)
    monkeypatch.setattr(sup, "_user_browser_ws_url", user_url)
    return sup, used


@pytest.mark.asyncio
@pytest.mark.parametrize("key", _PLATFORMS)
async def test_a_pinned_edge_connects_to_edge_on_every_desktop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    sup, used = _picked_sup(tmp_path, monkeypatch, live={"user_chrome", "edge"}, key=key)
    with pytest.raises(
        supervisor.BrowserUnavailable, match="stop before ws://127.0.0.1:1/devtools/browser/edge$"
    ):
        await sup.ensure()
    assert used == ["edge"]
    assert sup.status()["browser"] == {"kind": "edge", "headless": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("key", _PLATFORMS)
@pytest.mark.parametrize(
    ("choice", "live", "name", "page"),
    [
        ("edge", {"user_chrome"}, "Edge", "edge://inspect/#remote-debugging"),
        ("user_chrome", {"edge"}, "Chrome", "chrome://inspect/#remote-debugging"),
    ],
)
async def test_a_pinned_browser_not_accepting_connections_fails_with_its_own_inspect_page(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    choice: str,
    live: set[str],
    name: str,
    page: str,
) -> None:
    """The other browser accepts connections, and is still never used."""
    sup, used = _picked_sup(tmp_path, monkeypatch, live=live, key=key, choice=choice)
    with pytest.raises(supervisor.BrowserUnavailable) as failed:
        await sup.ensure()
    assert str(failed.value) == (
        f"{name} is not accepting debugging connections: open {page} "
        "and turn on 'Allow remote debugging', then try again"
    )
    assert used == [choice]
    status = sup.status()
    assert (status["connection"], status["detail"]) == ("error", str(failed.value))
    assert status["browser"] == {"kind": choice, "headless": False}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("key", "facts", "reason"),
    [
        *(
            (key, {"edge": None, "edge_profile": None}, "Edge is not installed on this machine")
            for key in _PLATFORMS
        ),
        (
            "win32",
            {"edge_policy_off": True},
            "Edge's RemoteDebuggingAllowed policy is off on this machine, "
            "so it cannot accept debugging connections",
        ),
    ],
    ids=[*(f"not-installed-{key}" for key in _PLATFORMS), "policy-off"],
)
async def test_a_pinned_edge_that_cannot_attach_says_why_before_and_after_a_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, facts: dict, reason: str
) -> None:
    sup, used = _picked_sup(tmp_path, monkeypatch, live={"user_chrome", "edge"}, key=key, **facts)
    pinned = {"kind": "edge", "headless": False, "reason": reason}
    assert sup.status()["browser"] == pinned
    with pytest.raises(supervisor.BrowserUnavailable) as failed:
        await sup.ensure()
    assert str(failed.value) == reason
    assert used == ["edge"]
    status = sup.status()
    assert (status["connection"], status["detail"]) == ("error", reason)
    assert status["browser"] == pinned
