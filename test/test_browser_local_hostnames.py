"""A listed host name opens in Kiro's Chromium even when it resolves nowhere here.

A dev server reached as ``http://dev.example.test:3000`` (a name some other machine's
hosts file maps to loopback, so it resolves nowhere on the gateway's host) is opened by
launching Kiro's Chromium with ``--host-resolver-rules`` for every host name in
``dashboard.browser_local_origins``. Pinned here:

* the launch flag, and no flag when no host name is listed;
* the gate for a mapped name: its exact listed ``host:port`` opens without a lookup,
  pinned to ``127.0.0.1``, and every other port on it, the gateway's own included,
  and a name taken off the list since the browser started, are refused before and
  after the navigation, and before ``navigate`` or ``tabs new`` sends anything;
* a name the running browser does not map keeps the listed-name and DNS rules.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.browser_harness import host_vet, ops, supervisor
from kiro_crew.dashboard.handlers import browser_ops

GATEWAY_PORT = 5476
DEV = "dev.example.test"
MAPPED = frozenset({DEV})


@pytest.fixture
def lookups(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    async def resolve(host: str) -> Sequence[str]:
        asked.append(host)
        if host == "loopname.example.test":
            return ["127.0.0.1"]
        raise OSError("NXDOMAIN")

    monkeypatch.setattr(host_vet, "resolve", resolve)
    monkeypatch.setattr(host_vet, "_cache", {})
    return asked


@pytest.fixture
def listed(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    entries = {f"{DEV}:3000", f"{DEV}:{GATEWAY_PORT}", "loopname.example.test:3000"}
    monkeypatch.setattr(
        browser_ops, "_local_origins_and_port", lambda: (frozenset(entries), GATEWAY_PORT)
    )
    return entries


def _check(url: str, names: frozenset[str] = MAPPED) -> Any:
    return asyncio.run(browser_ops.check_listed_host(url, names))


def _landing(url: str, names: frozenset[str] = MAPPED) -> bool:
    async def remote_of(_host: str) -> tuple[str, int]:
        return ("127.0.0.1", 3000)

    return asyncio.run(browser_ops.listed_landing_inward(url, remote_of, names))


def test_listed_hostnames_are_the_dns_names_among_the_origins() -> None:
    from kiro_crew.config.sections import browser_local_hostnames

    origins = ["localhost:5173", "127.0.0.1:8080", "[::1]:4200", f"{DEV}:3000", "devbox:80"]
    assert browser_local_hostnames(origins) == frozenset({DEV, "devbox"})
    assert browser_local_hostnames(["localhost:5173"]) == frozenset()


def test_only_a_listed_name_that_resolves_nowhere_here_is_mapped(
    lookups: list[str],
) -> None:
    # One this computer resolves keeps its own answer: a dev server on ::1 alone
    # would be unreachable if Chromium were told 127.0.0.1 instead.
    names = frozenset({DEV, "loopname.example.test"})
    # Asked afresh: a hosts entry added since the gate cached "no answer" counts.
    host_vet._cache["loopname.example.test"] = (time.monotonic(), ())
    assert asyncio.run(supervisor._unresolved(names | {"ip6-localhost"})) == MAPPED
    assert sorted(lookups) == sorted(names)


def test_the_flag_maps_each_name_to_ipv4_loopback() -> None:
    assert supervisor.host_resolver_rules({"b.example.test", "a.example.test"}) == (
        "--host-resolver-rules=MAP a.example.test 127.0.0.1,MAP b.example.test 127.0.0.1"
    )


@pytest.mark.asyncio
async def test_kiro_chromium_is_launched_with_the_mapping_only_when_a_name_is_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.browser_harness import chromium, discover, install

    exe = tmp_path / "chrome"
    exe.write_text("", encoding="utf-8")
    spawned: list[list[str]] = []

    class _Proc:
        returncode: int | None = None

    async def fake_launch(self: Any, argv: list[str], *_rest: Any) -> Any:
        spawned.append(argv)
        return _Proc(), "ws://127.0.0.1:1/x"

    monkeypatch.setattr(supervisor.HarnessSupervisor, "_launch_chromium_pipe", fake_launch)
    monkeypatch.setattr(supervisor.HarnessSupervisor, "_launch_chromium_port", fake_launch)
    monkeypatch.setattr(supervisor.platform_compat, "effective_uid", lambda: 501)
    sup = supervisor.HarnessSupervisor(tmp_path, base_env={})
    state = install.InstallState(
        prefix=tmp_path,
        installed=True,
        version=supervisor.HARNESS_VERSION,
        python=None,
        chromium=chromium.ChromiumState(
            version="x", platform="linux64", present=True, executable=exe
        ),
    )
    choice = discover.BrowserChoice(
        kind="kiro_chromium", executable=exe, headless=True, user_data_dir=None
    )
    await sup._launch_chromium(choice, state, MAPPED)
    await sup._launch_chromium(choice, state)
    with_names, without = spawned
    assert [a for a in with_names if a.startswith("--host-resolver-rules")] == [
        f"--host-resolver-rules=MAP {DEV} 127.0.0.1"
    ]
    assert [a for a in without if a.startswith("--host-resolver-rules")] == []


@pytest.mark.asyncio
async def test_the_started_browser_records_the_names_it_was_launched_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from kiro_crew.browser_harness import discover, install

    monkeypatch.setattr(
        install,
        "install_state",
        lambda home: install.InstallState(
            prefix=home,
            installed=True,
            version=supervisor.HARNESS_VERSION,
            python=Path(sys.executable),
            chromium=install.chromium.chromium_state(home),
        ),
    )
    sup = supervisor.HarnessSupervisor(tmp_path / "h", config_reader=lambda: {})
    monkeypatch.setattr(sup, "runtime_dir", lambda: tmp_path / "h" / "run")
    choice = discover.BrowserChoice("kiro_chromium", tmp_path / "chrome", True, None)
    monkeypatch.setattr(sup, "_choose", lambda state: choice)
    monkeypatch.setattr(supervisor, "_listed_loopback_names", lambda: MAPPED | {"up.example"})

    async def unresolved(names: frozenset[str]) -> frozenset[str]:
        return names - {"up.example"}

    monkeypatch.setattr(supervisor, "_unresolved", unresolved)
    launched: list[frozenset[str]] = []

    async def launch(_choice: Any, _state: Any, names: frozenset[str]) -> Any:
        launched.append(names)
        return object(), "ws://127.0.0.1:1/devtools/browser/x"

    class FakeRelay:
        on_upstream_closed: Any = None

        def session_context_ids(self) -> list[str]:
            return []

        async def start(self, upstream: Any, check: Any = None) -> str:
            return "http://127.0.0.1:1/s"

    relay = FakeRelay()
    monkeypatch.setattr(supervisor, "CdpRelay", lambda: relay)
    monkeypatch.setattr(sup, "_launch_chromium", launch)

    async def nothing(*_a: Any, **_k: Any) -> Any:
        return object()

    monkeypatch.setattr(supervisor.local_network, "grant_if_on", nothing)
    monkeypatch.setattr(sup, "_apply_credentials", nothing)
    monkeypatch.setattr(sup, "_start_daemon", nothing)
    monkeypatch.setattr(sup, "_start_worker", nothing)
    await sup._start()
    assert launched == [MAPPED]
    assert sup.loopback_binding() == (relay, MAPPED)


def test_a_mapped_listed_origin_opens_without_a_lookup(
    lookups: list[str], listed: set[str]
) -> None:
    assert _check(f"http://{DEV}:3000/app") == host_vet.HostCheck(False, ("127.0.0.1",))
    assert _landing(f"http://{DEV}:3000/app") is False
    assert lookups == []


@pytest.mark.parametrize(
    "url",
    [
        f"http://{DEV}:3001/",  # another port on the mapped name
        f"http://{DEV}/",  # default port 80, not listed
        f"http://{DEV}:{GATEWAY_PORT}/api/spawn",  # the gateway, even though listed
        f"http://user@{DEV}:3000/",  # userinfo
    ],
)
def test_any_other_origin_on_a_mapped_name_is_refused(
    lookups: list[str], listed: set[str], url: str
) -> None:
    check = _check(url)
    assert check is not None and check.inward is True
    assert _landing(url) is True
    assert lookups == []


def test_a_mapped_name_taken_off_the_list_is_refused_until_the_restart(
    lookups: list[str], listed: set[str]
) -> None:
    listed.discard(f"{DEV}:3000")
    check = _check(f"http://{DEV}:3000/")
    assert check is not None and check.inward is True
    assert _landing(f"http://{DEV}:3000/") is True


def test_a_listed_name_the_browser_does_not_map_keeps_the_listed_rule(
    lookups: list[str], listed: set[str]
) -> None:
    # The person's own Chrome, or a name listed after Kiro's Chromium started: the
    # listed origin is not looked up and nothing is pinned, as for any listed name.
    assert _check("http://loopname.example.test:3000/", frozenset()) is None
    assert _landing("http://loopname.example.test:3000/", frozenset()) is False
    assert lookups == []


def test_an_unlisted_unmapped_name_that_answers_loopback_is_refused(
    lookups: list[str], listed: set[str]
) -> None:
    check = _check("http://loopname.example.test:3001/", frozenset())
    assert check == host_vet.HostCheck(True, ("127.0.0.1",))
    assert lookups == ["loopname.example.test"]


def test_an_unlisted_name_that_resolves_nowhere_lands_refused_on_loopback(
    lookups: list[str], listed: set[str]
) -> None:
    url = "http://other.example.test:3000/"
    assert _check(url) == host_vet.HostCheck(False, ())
    # Its document came from loopback: refused once it lands, as before this change.
    assert _landing(url) is True


def _ops_ctx(tmp_path: Path, calls: list[str]) -> ops.OpContext:
    async def helper(name: str, **_kw: Any) -> Any:
        calls.append(name)
        return {}

    async def sleep(_s: float) -> None:
        return None

    return ops.OpContext(
        helper=helper,
        agent_targets=lambda: ["T-agent"],
        screenshot_dir=tmp_path,
        sleep=sleep,
        url_allowed=lambda _url: True,
        check_host=lambda url: browser_ops.check_listed_host(url, MAPPED),
    )


class _Restarting:
    """A supervisor whose browser restarts onto a mapping of DEV as an op waits."""

    def __init__(self) -> None:
        self.relay: Any = object()
        self.names: frozenset[str] = frozenset()
        self.calls: list[tuple[str, Any]] = []

    def loopback_binding(self) -> tuple[Any, frozenset[str]]:
        return self.relay, self.names

    async def call(self, helper: str, *, relay: Any = None, **_kw: Any) -> Any:
        if relay is not None and relay is not self.relay:
            raise supervisor.BrowserRestarted("restarted")
        self.calls.append((helper, relay))
        return {}

    def restart(self) -> None:
        self.relay, self.names = object(), MAPPED


@pytest.mark.asyncio
async def test_an_op_is_pinned_to_the_browser_its_gate_judged(
    lookups: list[str], listed: set[str]
) -> None:
    # The gate judged DEV:3001 by a browser that did not map DEV; a restart onto one
    # that does must not receive the request, nor be judged by the stale names.
    sup = _Restarting()
    ctx = browser_ops.build_context("k", sup, hub=browser_ops.LiveHub())
    assert await ops.url_passes(ctx, f"http://{DEV}:3001/")
    first = sup.relay
    sup.restart()
    with pytest.raises(supervisor.BrowserRestarted):
        await ctx.helper("goto", url=f"http://{DEV}:3001/")
    with pytest.raises(supervisor.BrowserRestarted):
        await ctx.check_host(f"http://{DEV}:3001/")
    assert sup.calls == []
    # A fresh op judges by the browser that is up now, and refuses the unlisted port.
    ctx = browser_ops.build_context("k", sup, hub=browser_ops.LiveHub())
    assert not await ops.url_passes(ctx, f"http://{DEV}:3001/")
    await ctx.helper("current_tab")
    assert sup.calls == [("current_tab", sup.relay)] and sup.relay is not first


@pytest.mark.asyncio
async def test_a_url_check_with_no_browser_up_refuses_the_op(
    lookups: list[str], listed: set[str]
) -> None:
    # A stop landed after the op's bind: the browser the next helper starts may map
    # names this check never judged, so the check itself refuses.
    sup = _Restarting()
    sup.relay = None
    ctx = browser_ops.build_context("k", sup, hub=browser_ops.LiveHub())
    with pytest.raises(supervisor.BrowserRestarted):
        await ops.url_passes(ctx, f"http://{DEV}:3001/")
    assert sup.calls == []


@pytest.mark.asyncio
async def test_the_live_follow_names_a_browser_that_stopped_as_it_read_the_tab(
    lookups: list[str], listed: set[str]
) -> None:
    # The op's action is done; the follow's own URL check finds no browser up, and
    # answers browser_restarted rather than raising out of the route.
    class _StopsOnRead(_Restarting):
        async def call(self, helper: str, *, relay: Any = None, **_kw: Any) -> Any:
            self.relay = None  # retired while the reply was in flight
            return {"targetId": "T1", "url": f"http://{DEV}:3000/", "title": ""}

    hub = browser_ops.LiveHub()
    out = await browser_ops.follow_current_tab(hub, "k", _StopsOnRead())
    assert out is not None and out["code"] == "browser_restarted"


@pytest.mark.asyncio
async def test_a_start_a_helper_runs_itself_counts_as_starting(tmp_path: Path) -> None:
    sup = supervisor.HarnessSupervisor(tmp_path, base_env={})
    assert sup.kiro_chromium_starting is False
    async with sup._ensure_lock:
        assert sup.kiro_chromium_starting is True


@pytest.mark.parametrize(
    ("op", "args"),
    [
        ("navigate", {"url": f"http://{DEV}:{GATEWAY_PORT}/api/spawn"}),
        ("navigate", {"url": f"http://{DEV}:3001/"}),
        ("tabs", {"action": "new", "url": f"http://{DEV}:3001/"}),
    ],
)
def test_an_unlisted_port_on_a_mapped_name_is_refused_before_any_request(
    lookups: list[str], listed: set[str], tmp_path: Path, op: str, args: dict[str, Any]
) -> None:
    # The route judged this URL before the browser was up, when no name was mapped
    # yet; the op judges it again with the browser that would send the request.
    calls: list[str] = []
    out = asyncio.run(ops.run_op(op, args, _ops_ctx(tmp_path, calls)))
    assert (out["ok"], out["code"]) == (False, "url_blocked")
    assert "goto" not in calls and "new_tab" not in calls
