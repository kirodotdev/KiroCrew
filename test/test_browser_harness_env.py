"""The daemon environment fence (``browser_harness/env.py``).

Pins the RFC's table: the three telemetry switches, the dead PostHog host, the
relay URL, and the removed cloud keys -- which must stay removed even when the
gateway's own environment carries them.
"""

from __future__ import annotations

import io
import os
import types
from pathlib import Path
from typing import Any

import pytest
from named_cases_helpers import named_cases

from kiro_crew import platform_compat
from kiro_crew.browser_harness import chromium_io_pipes, env, supervisor
from kiro_crew.browser_harness.supervisor import HarnessSupervisor
from kiro_crew.config import KiroCrewConfig

try:
    from kiro_crew.browser_harness import daemon_launch
except ImportError:  # a tree without the launcher: its tests fail on their asserts
    daemon_launch = None  # type: ignore[assignment]

_POISONED_BASE = {
    "PATH": "/usr/bin",
    "HOME": "/home/someone",
    "BROWSER_USE_API_KEY": "bu_live_secret",
    "BU_BROWSER_ID": "hosted-browser-1",
    "BU_CDP_WS": "ws://example.invalid/devtools",
    "BU_AUTOSPAWN": "1",
    "BH_TELEMETRY": "true",
    "BROWSER_HARNESS_TELEMETRY": "1",
    "ANONYMIZED_TELEMETRY": "yes",
    "BH_POSTHOG_HOST": "https://eu.i.posthog.com",
    "BH_TAB_MARKER": "1",
    "BH_HOME": "/somewhere/visible",
    "BH_AGENT_WORKSPACE": "/somewhere/with/a/dotenv",
    "BROWSER_USE_OFFLINE": "0",
    "BROWSER_USE_ZDR": "0",
    "BH_OWNER": "another-agent",
    "CLAUDE_CODE_SESSION_ID": "0f0e0d0c-0b0a-0908-0706-050403020100",
    "BH_OWNER_IDLE": "1",
    "BH_IPC_TIMEOUT": "300",
    "BH_IDLE_TIMEOUT": "60",
    "BH_OWNS_BROWSER": "1",
    "BH_CDP_DENY": "tokens",
}


def test_every_removed_key_stays_removed_even_when_the_base_carries_it() -> None:
    out = env.daemon_env(_POISONED_BASE)
    for key in env.REMOVED_ENV:
        assert key not in out, key


def test_every_forced_value_overrides_the_base() -> None:
    out = env.daemon_env(_POISONED_BASE)
    for switch in env.TELEMETRY_SWITCHES:
        assert out[switch] == "false"
    assert out["BH_POSTHOG_HOST"] == env.DEAD_POSTHOG_HOST
    assert out["BH_TAB_MARKER"] == "0"
    assert out["BH_UPDATE_CHECK"] == "0"
    assert out["BROWSER_USE_OFFLINE"] == "1"
    assert out["BROWSER_USE_ZDR"] == "1"
    assert out["BH_OWNER"] == "kirocrew"
    assert out["BH_OWNER_IDLE"] == out["BH_OWNER_FORGET"] == "inf"
    assert out["BH_IPC_TIMEOUT"] == "5"


_DAEMON_SWITCHES = named_cases(
    "test_the_daemon_lifetime_and_deny_switches_are_removed",
    "key",
    [
        "BH_IDLE_TIMEOUT",
        "BH_IDLE_EXIT",
        "BH_OWNER_PID",
        "BH_OWNS_BROWSER",
        "BH_CLOSE_IDLE_TABS",
        "BH_CDP_DENY",
    ],
)


def test_the_relay_url_is_the_only_browser_the_daemon_can_reach(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The environment carries no browser at all, an inherited relay URL included...
    out = env.daemon_env({**_POISONED_BASE, env.CDP_URL_ENV: "http://127.0.0.1:1/stale"})
    assert env.CDP_URL_ENV not in out
    assert "BU_CDP_WS" not in out
    assert "BU_BROWSER_ID" not in out
    # ...and the launcher, non-dumpable first, sets the relay's URL it reads from
    # stdin in its own process, then runs the daemon module there.
    assert daemon_launch.CDP_URL_ENV == env.CDP_URL_ENV
    seen = _launch(monkeypatch, "http://127.0.0.1:4242/secret\n")
    assert seen == [
        ("prctl", 4, 0, 0, 0, 0),  # PR_SET_DUMPABLE, 0
        ("read",),
        ("browser_harness.daemon", "__main__", "http://127.0.0.1:4242/secret"),
    ]


def test_the_launcher_starts_no_daemon_without_a_relay_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An empty BU_CDP_URL would make Harness look for the person's own Chrome.
    assert _launch(monkeypatch, "", code=1) == [("prctl", 4, 0, 0, 0, 0), ("read",)]


def test_the_launcher_reads_no_relay_url_while_it_is_still_dumpable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _launch(monkeypatch, "http://127.0.0.1:4242/secret\n", code=1, prctl_rc=-1)
    assert seen == [("prctl", 4, 0, 0, 0, 0)]


def test_off_linux_the_launcher_skips_prctl_and_still_reads_stdin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # macOS has no PR_SET_DUMPABLE (and no /proc): the launcher must not exit on it.
    seen = _launch(monkeypatch, "http://127.0.0.1:4242/secret\n", linux=False)
    assert seen == [
        ("read",),
        ("browser_harness.daemon", "__main__", "http://127.0.0.1:4242/secret"),
    ]


def _launch(
    monkeypatch: pytest.MonkeyPatch,
    stdin: str,
    code: int = 0,
    prctl_rc: int = 0,
    linux: bool = True,
) -> list[Any]:
    """Run the launcher's ``main`` with *stdin*, recording prctl, the read and the daemon."""
    seen: list[Any] = []

    class _Libc:
        def prctl(self, *args: int) -> int:
            seen.append(("prctl", *args))
            return prctl_rc

    class _Stdin(io.StringIO):
        def readline(self, size: int | None = -1) -> str:
            seen.append(("read",))
            return super().readline(size)

    def _run(name: str, *, run_name: str, alter_sys: bool) -> None:
        seen.append((name, run_name, os.environ[env.CDP_URL_ENV]))

    monkeypatch.setattr(daemon_launch, "_IS_LINUX", linux)
    monkeypatch.setattr(daemon_launch, "ctypes", types.SimpleNamespace(CDLL=lambda _n: _Libc()))
    monkeypatch.setattr(daemon_launch.sys, "stdin", _Stdin(stdin))
    monkeypatch.setattr(daemon_launch.runpy, "run_module", _run)
    monkeypatch.setenv(env.CDP_URL_ENV, "")  # recorded, so the launcher's write is undone
    monkeypatch.delenv(env.CDP_URL_ENV)
    assert daemon_launch.main() == code
    return seen


def test_the_gateway_environment_is_otherwise_inherited() -> None:
    out = env.daemon_env(_POISONED_BASE)
    assert out["PATH"] == "/usr/bin"
    assert out["HOME"] == "/home/someone"


def test_the_dead_host_is_loopback() -> None:
    assert env.DEAD_POSTHOG_HOST.startswith("http://127.0.0.1:")


@pytest.mark.parametrize(
    "key",
    [
        *_DAEMON_SWITCHES,
        *named_cases(
            "test_the_rfc_table_names_each_cloud_key",
            "key",
            ["BROWSER_USE_API_KEY", "BU_BROWSER_ID", "BU_CDP_WS", "BU_AUTOSPAWN"],
        ),
    ],
)
def test_each_daemon_switch_and_cloud_key_is_removed(key: str) -> None:
    assert key in env.REMOVED_ENV


def test_the_base_mapping_is_not_mutated() -> None:
    base = dict(_POISONED_BASE)
    env.daemon_env(base)
    assert base == _POISONED_BASE


def test_the_loopback_relay_hop_bypasses_any_proxy_the_shell_set() -> None:
    base = {**_POISONED_BASE, "HTTPS_PROXY": "http://proxy.corp:3128", "HTTP_PROXY": "http://p:1"}
    out = env.daemon_env(base)
    for key in env.NO_PROXY_KEYS:
        entries = out[key].split(",")
        assert "127.0.0.1" in entries and "localhost" in entries, key
    # The proxy itself is inherited: only the loopback hop is exempted from it.
    assert out["HTTPS_PROXY"] == "http://proxy.corp:3128"


def test_an_existing_no_proxy_list_is_extended_not_replaced() -> None:
    base = {**_POISONED_BASE, "no_proxy": ".corp.example, 10.0.0.0/8", "NO_PROXY": "localhost"}
    out = env.daemon_env(base)
    entries = out["NO_PROXY"].split(",")
    assert ".corp.example" in entries and "10.0.0.0/8" in entries
    assert entries.count("localhost") == 1 and "127.0.0.1" in entries
    assert out["no_proxy"] == out["NO_PROXY"]


#: Credentials a gateway can carry: its own, a model provider's, a code host's, and
#: the tool settings whose value can hold one.
_CREDENTIALS = {
    name: "made-up"
    for name in (
        "KIRO_API_KEY",
        "POD_KIRO_API_KEY",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "OPENAI_API_KEY",
        "AWS_BEARER_TOKEN_BEDROCK",
        "AWS_ACCESS_KEY_ID",
        "AWS_SESSION_TOKEN",
        "GH_TOKEN",
        "SLACK_BOT_TOKEN",
        "KIROCREW_OWNER_ID",
        "KIROCREW_PROXY_SECRET",
        "SSH_AUTH_SOCK",
        "OTEL_EXPORTER_OTLP_HEADERS",
        "PIP_INDEX_URL",
        "UV_INDEX_URL",
        "npm_config_registry",
    )
}

#: What a browser or its helper reads from the environment it is started in.
_BROWSER_NEEDS = {
    "PATH": "/usr/bin",
    "HOME": "/home/someone",
    "LANG": "de_DE.UTF-8",
    "LC_ALL": "de_DE.UTF-8",
    "TZ": "Europe/Berlin",
    "TMPDIR": "/var/tmp",
    "LD_LIBRARY_PATH": "/opt/lib",
    "DISPLAY": ":0",
    "WAYLAND_DISPLAY": "wayland-0",
    "XAUTHORITY": "/home/someone/.Xauthority",
    "XDG_RUNTIME_DIR": "/run/user/1000",
    "XDG_CONFIG_HOME": "/home/someone/.config",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
    "HTTP_PROXY": "http://proxy.example:3128",
    "https_proxy": "http://proxy.example:3128",
    "NO_PROXY": "localhost",
    "SSL_CERT_FILE": "/etc/pki/ca.pem",
}


def test_the_browser_environment_drops_credentials_and_keeps_what_a_browser_needs() -> None:
    assert env.browser_env({**_BROWSER_NEEDS, **_CREDENTIALS}) == _BROWSER_NEEDS


def _telemetry(
    monkeypatch: pytest.MonkeyPatch, traces: dict[str, str], rows: list[Any], *supplied: Any
) -> None:
    """The config's trace headers and metric rows, and the edition's own destinations."""
    cfg = KiroCrewConfig()
    cfg.telemetry.traces_otlp_headers_env = traces
    cfg.telemetry.otlp_endpoints = rows
    monkeypatch.setattr(KiroCrewConfig, "load", lambda: cfg)
    edition = types.SimpleNamespace(otlp_destinations=lambda _cfg: supplied)
    monkeypatch.setattr(
        "kiro_crew.platform.current_context", lambda: types.SimpleNamespace(telemetry=edition)
    )


def _row(name: object, **more: object) -> dict[str, object]:
    return {"endpoint": "https://a.example", "headers_env": {"Authorization": name}, **more}


def _left(*names: str) -> set[str]:
    """Which of *names* a browser would still inherit."""
    out = env.browser_env({**_BROWSER_NEEDS, **dict.fromkeys(names, "made-up")})
    assert _BROWSER_NEEDS.items() <= out.items()
    return out.keys() & set(names)


def test_the_variables_named_for_a_collectors_headers_are_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [_row("OPS_AUTH"), {"endpoint": "https://b.example"}, _row("OFF_AUTH", enabled=False)]
    _telemetry(monkeypatch, {"Authorization": "TRACES_AUTH"}, rows)
    assert _left("TRACES_AUTH", "OPS_AUTH", "OFF_AUTH", "OTHER") == {"OTHER"}


@pytest.mark.parametrize("bad", ["oops", None, 3, {"headers_env": "OPS_AUTH"}, _row(["x"])])
def test_an_unusable_metrics_row_costs_only_itself(
    monkeypatch: pytest.MonkeyPatch, bad: object
) -> None:
    rows = [_row("FIRST_AUTH"), bad, _row("LAST_AUTH")]
    _telemetry(monkeypatch, {"Authorization": "TRACES_AUTH"}, rows)
    assert _left("TRACES_AUTH", "FIRST_AUTH", "LAST_AUTH") == set()


@pytest.mark.parametrize("written", ["OPS_AUTH ", "OPS_AUTH\n"])
def test_a_header_variable_is_trimmed_as_the_exporter_trims_it(
    monkeypatch: pytest.MonkeyPatch, written: str
) -> None:
    _telemetry(monkeypatch, {}, [_row(written)])
    assert _left("OPS_AUTH") == set()


@pytest.mark.parametrize("windows", [True, False])
def test_a_header_variable_is_matched_without_case_on_windows_only(
    monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    _telemetry(monkeypatch, {"Authorization": "traces_auth"}, [_row("ops_auth")])
    assert _left("TRACES_AUTH", "OPS_AUTH") == (set() if windows else {"TRACES_AUTH", "OPS_AUTH"})


def test_the_editions_own_destinations_name_header_variables_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built_in = types.SimpleNamespace(headers_env={"Authorization": "EDITION_AUTH"})
    _telemetry(monkeypatch, {}, [], types.SimpleNamespace(), built_in)
    assert _left("EDITION_AUTH") == set()


def test_an_unreadable_config_still_drops_the_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable() -> KiroCrewConfig:
        raise OSError("unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", unreadable)
    assert env.browser_env({**_BROWSER_NEEDS, **_CREDENTIALS}) == _BROWSER_NEEDS


@pytest.mark.parametrize("launch", ["pipe", "io_pipes", "port"])
@pytest.mark.asyncio
async def test_every_chromium_launch_starts_without_the_gateways_credentials(
    launch: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if launch == "pipe" and os.name == "nt":
        pytest.skip("the pipe launcher is POSIX-only")
    sup = HarnessSupervisor(tmp_path, base_env={**_BROWSER_NEEDS, **_CREDENTIALS})
    envs: list[dict[str, str]] = []

    async def spawn(_argv: list[str], **kw: Any) -> Any:
        envs.append(kw["env"])
        raise OSError("stop at the spawn")

    async def io_pipes(start: Any, _stop: Any, _timeout: float) -> Any:
        return await start((3, 4), "--named")

    monkeypatch.setattr(sup, "_spawn", spawn)
    monkeypatch.setattr(chromium_io_pipes, "launch", io_pipes)
    rest = () if launch == "pipe" else (tmp_path,)
    with pytest.raises(OSError, match="stop at the spawn"):
        await getattr(sup, f"_launch_chromium_{launch}")(["chrome", "--headless=new"], *rest)
    assert envs == [_BROWSER_NEEDS]


def test_the_daemon_and_helper_environment_carries_no_gateway_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # pytest's directory is deeper than a socket path may be; no socket is opened here.
    monkeypatch.setattr(supervisor, "_MAX_SOCKET_PATH", 4096)
    sup = HarnessSupervisor(tmp_path, base_env={**_BROWSER_NEEDS, **_CREDENTIALS})
    out = sup._daemon_env()
    assert not out.keys() & _CREDENTIALS.keys()
    # The daemon adds the loopback names to NO_PROXY; the rest is inherited unchanged.
    kept = {k: v for k, v in _BROWSER_NEEDS.items() if k != "NO_PROXY"}
    assert {k: out[k] for k in kept} == kept
